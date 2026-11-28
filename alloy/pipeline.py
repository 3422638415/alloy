"""持久化的条件 DAG 执行器。一次只领取一个节点，外部调用不占写事务。"""

import json
import re
import time
from concurrent.futures import CancelledError
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from threading import Timer

from .dispatcher import slot_lease, start_worker
from .models import SliceRequest, new_id, now
from .pipeline_models import template, validate
from .process import Cancellation, cancel_scope, git
from .runners.ollama_http import OllamaHttpRunner
from .slicer import build_slice
from .storage import Storage
from .worktree import Worktrees, _ensure_no_symlink_ancestors, _inspect_patch, safe_child_path

ACTIVE = ("queued", "running", "awaiting_handoff", "interrupted")
STEP_COLUMNS = ("seq,node_id,status,started_at,duration_ms,input_summary,exit_code,input_tokens,"
                "output_tokens,charged_tokens,cost_micros,diff_stat,length(diff_patch) AS diff_bytes,"
                "review_comments,output,outcome,artifact_path")


class Halt(ValueError):
    def __init__(self, status, reason):
        self.status = status
        super().__init__(reason)


def _cost(tokens, rate):
    return int((Decimal(tokens) * Decimal(str(rate))).to_integral_value(rounding=ROUND_CEILING))


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _verdict(value):
    if (not isinstance(value, dict) or set(value) != {"blocking", "comments"}
            or type(value["blocking"]) is not bool or not isinstance(value["comments"], str)):
        raise ValueError("审查结果需要 blocking 布尔值与 comments 文本")
    return "blocked" if value["blocking"] else "success", value["comments"][:4096]


class Pipeline:
    def __init__(self, db: Storage):
        self.db = db
        self.sql = db.conn

    def _row(self, rid):
        if not isinstance(rid, str) or not re.fullmatch("[0-9a-f]{32}", rid):
            raise ValueError("流水线标识无效")
        return self.db._one("SELECT * FROM pipeline_runs WHERE id=?", rid)

    def _lease(self, rid):
        folder = self.db.path.parent / "locks"
        path = folder / f"pipe_{rid}.run.lock"
        if path.resolve() != path:
            raise ValueError("流水线锁路径包含符号链接")
        folder.mkdir(exist_ok=True)
        return slot_lease(self.db.path, "pipe_" + rid, "run")

    def create(self, repo, targets, task, test_cmd, definition=None):
        spec = template() if definition is None else definition
        graph = validate(spec)
        if (not isinstance(task, str) or not task.strip() or
                any(not isinstance(v, list) or not v or not all(isinstance(x, str) and x and "\0" not in x for x in v)
                    for v in (targets, test_cmd))):
            raise ValueError("需要任务说明、切片目标列表与验收 argv")
        trees = Worktrees(repo)
        relative_targets = []
        for target in targets:
            filename, sep, symbol = target.partition(":")
            file = Path(filename)
            if file.is_absolute():
                resolved = file.resolve()
                if not resolved.is_relative_to(trees.root):
                    raise ValueError("切片目标超出仓库")
                file = resolved.relative_to(trees.root)
            if ".." in file.parts:
                raise ValueError("切片目标超出仓库")
            relative_targets.append(str(file) + sep + symbol)
        rid = new_id()
        key = "pipe_" + rid
        base = trees.head()
        with self._lease(rid):
            self.sql.execute("""INSERT INTO pipeline_runs
                (id,created_at,deadline,repo_path,base_commit,worktree_path,task,targets,test_cmd,
                 definition,current_node,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,'initializing')""",
                (rid, now(), time.time()+graph.budget.max_wall_seconds, str(trees.root), base,
                 str(trees.path(key, None)), task, _json(relative_targets), _json(test_cmd), _json(spec), graph.entry))
            created = False
            try:
                trees.create(key, None, base)
                created = True
                self.sql.execute("UPDATE pipeline_runs SET status='queued' WHERE id=? AND status='initializing'", (rid,))
                start_worker(self.db.path)
            except Exception:
                self._stop(rid, "failed", "创建或派发失败")
                if created:
                    trees.cleanup(key, None)
                    self.sql.execute("UPDATE pipeline_runs SET cleaned=1 WHERE id=?", (rid,))
                raise ValueError(f"流水线创建或派发失败，记录标识为 {rid}") from None
        return self.status(rid, wake=False)

    def _stop(self, rid, state, reason, *, expected=None):
        with self.db.transaction():
            if expected is not None:
                current = self._row(rid)
                if (current["status"], current["step_count"]) != expected:
                    return
            updated = self.sql.execute("""UPDATE pipeline_runs SET status=?,reason=? WHERE id=?
                AND status IN ('initializing','running','queued','awaiting_handoff','interrupted')""",
                (state, reason, rid)).rowcount
            if updated:
                self.sql.execute("""UPDATE pipeline_steps SET status=?,output=coalesce(output,?),
                    exit_code=coalesce(exit_code,?),duration_ms=cast(max(0,?-started_at)*1000 AS INTEGER)
                    WHERE run_id=? AND status IN ('running','awaiting_handoff')""",
                    (state, reason, 124 if state == "halted_timeout" else None, time.time(), rid))

    def _expire(self, row):
        if row["status"] in (*ACTIVE, "initializing") and time.time() >= row["deadline"]:
            self._stop(row["id"], "halted_timeout", "超过全局墙钟上限")
            return
        if row["status"] == "awaiting_handoff":
            step = self.db._one("SELECT started_at FROM pipeline_steps WHERE run_id=? AND seq=?",
                                row["id"], row["step_count"])
            node = validate(json.loads(row["definition"])).nodes[row["current_node"]]
            if time.time() >= step["started_at"] + node.timeout:
                self._stop(row["id"], "halted_timeout", "人工交接节点超时",
                           expected=("awaiting_handoff", row["step_count"]))

    def status(self, rid, *, wake=True, step=None):
        self._expire(self._row(rid))
        self.sql.execute("BEGIN")
        try:
            row = self._row(rid)
            for key in ("definition", "targets", "test_cmd", "retries"):
                row[key] = json.loads(row[key])
            row.pop("context")
            row["cleaned"] = bool(row["cleaned"])
            row["est_cost_usd"] = row["cost_micros"] / 1_000_000
            row["steps"] = [dict(s) for s in self.sql.execute(
                f"SELECT {STEP_COLUMNS} FROM pipeline_steps WHERE run_id=? ORDER BY seq", (rid,))]
            if step is not None:
                data = self.db._one("SELECT diff_patch FROM pipeline_steps WHERE run_id=? AND seq=?", rid, step)
                row["step_diff"] = (data["diff_patch"] or b"").decode(errors="replace")
        finally:
            self.sql.rollback()
        if wake and row["status"] in ("queued","running"):
            start_worker(self.db.path)
        return row

    def cancel(self, rid):
        self._row(rid)
        self._stop(rid, "cancelled", "用户取消")
        with self._lease(rid):
            return self.status(rid, wake=False)

    def cleanup(self, rid):
        self.cancel(rid)
        with self._lease(rid):
            row = self._row(rid)
            if not row["cleaned"]:
                Worktrees(row["repo_path"]).cleanup("pipe_"+rid, None)
                self.sql.execute("UPDATE pipeline_runs SET cleaned=1 WHERE id=?", (rid,))
        return self.status(rid, wake=False)

    def _advance(self, row, graph, outcome, feedback):
        rid, src = row["id"], row["current_node"]
        edge = graph.routes.get((src, outcome))
        state, reason, dst = "failed", "此节点没有对应结果的后续边", src
        retries = json.loads(row["retries"])
        if edge:
            dst = edge.to
            state, reason = ("completed" if dst == "completed" else "queued"), ""
            if edge.max_retries is not None:
                edge_key = f"{src}:{outcome}"
                stages = ("stage:" + src, "stage:" + dst)
                if (retries.get(edge_key, 0) >= edge.max_retries or
                        any(retries.get(key, 0) >= graph.budget.max_retries_per_stage for key in stages)):
                    state, reason = "halted_budget", "已达回退边或修复阶段重试上限"
                else:
                    for key in (edge_key, *stages):
                        retries[key] = retries.get(key, 0) + 1
        if state == "queued":
            exhausted = graph.budget.exhausted(row["step_count"], row["total_tokens"], row["cost_micros"])
            if exhausted:
                state, reason = "halted_budget", exhausted
        self.sql.execute("UPDATE pipeline_runs SET status=?,reason=?,current_node=?,feedback=?,retries=? WHERE id=?",
                         (state, reason, dst, feedback, _json(retries), rid))

    def _check(self, rid, state="running"):
        row = self._row(rid)
        if row["status"] != state:
            raise Halt("cancelled", "流水线状态已改变")
        if time.time() >= row["deadline"]:
            raise Halt("halted_timeout", "超过全局墙钟上限")
        return row

    def _reserve(self, row, node, graph, context_limit):
        count = context_limit + node.max_output_tokens
        charge = _cost(count, node.usd_per_million_tokens)
        rid = row["id"]
        with self.db.transaction():
            row = self._check(rid)
            if (row["total_tokens"] + count > graph.budget.max_total_tokens or
                    row["cost_micros"] + charge > graph.budget.cost_limit_micros):
                raise Halt("halted_budget", "剩余 Token 或估算费用不足以预留此次调用")
            self.sql.execute("UPDATE pipeline_runs SET total_tokens=total_tokens+?,cost_micros=cost_micros+? WHERE id=?",
                             (count, charge, rid))
            self.sql.execute("UPDATE pipeline_steps SET charged_tokens=?,cost_micros=? WHERE run_id=? AND seq=?",
                             (count, charge, rid, row["step_count"]))
        return count, charge

    def _generate(self, row, graph, node, prompt):
        if node.runner_type == "codex_cli":
            raise Halt("halted_budget", "当前 Codex CLI 无法强制限制单次总 Token 与费用")
        ctx = max(2048, len(prompt.encode()) + 512 + node.max_output_tokens)
        if ctx > 32768:
            raise Halt("halted_budget", "完整输入超过本机节点上下文上限")
        reserved, cost = self._reserve(row, node, graph, ctx)
        result = OllamaHttpRunner(timeout=node.timeout).generate_bounded(
            prompt, node.model_name, context_limit=ctx, output_limit=node.max_output_tokens,
            reasoning_effort=node.reasoning_effort)
        rid, seq = row["id"], row["step_count"]
        self.sql.execute("UPDATE pipeline_steps SET exit_code=? WHERE run_id=? AND seq=?", (result.exit_code,rid,seq))
        if result.timed_out or result.exit_code == 124:
            raise Halt("halted_timeout", "模型节点超时")
        if result.exit_code != 0:
            raise Halt("failed", "模型节点执行失败")
        counts = (result.input_tokens, result.output_tokens)
        if any(type(n) is not int or n < 0 for n in counts):
            raise Halt("halted_budget", "缺少实测用量，保留预留额度并停止")
        used = sum(counts)
        actual_cost = _cost(used, node.usd_per_million_tokens)
        with self.db.transaction():
            self.sql.execute("UPDATE pipeline_runs SET total_tokens=total_tokens+?,cost_micros=cost_micros+? WHERE id=?",
                             (used-reserved, actual_cost-cost, rid))
            self.sql.execute("""UPDATE pipeline_steps SET input_tokens=?,output_tokens=?,charged_tokens=?,
                cost_micros=? WHERE run_id=? AND seq=?""", (*counts, used, actual_cost, rid, seq))
        if result.input_tokens > ctx or result.output_tokens > node.max_output_tokens:
            raise Halt("halted_budget", "模型报告的用量突破预留边界")
        self._check(rid)
        if result.truncated:
            raise Halt("failed", "模型输出不完整")
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise Halt("failed", "模型未返回约定的 JSON") from None

    def _handoff(self, row, node, prompt):
        path = safe_child_path(
            self.db.path.parent, "pipelines", row["id"], f'{row["step_count"]}.json', label="流水线交接目录"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"run_id":row["id"], "seq":row["step_count"], "kind":node.kind, "model_name":node.model_name,
                   "reasoning_effort":node.reasoning_effort, "worktree_path":row["worktree_path"],
                   "test_cmd":json.loads(row["test_cmd"]), "prompt":prompt}
        with path.open("x", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return str(path)

    def _finish(self, row, graph, snapshot, outcome, output="", comments=None, code=0, artifact=None, context=None):
        rid, seq = row["id"], row["step_count"]
        with self.db.transaction():
            current = self._check(rid, row["status"])
            step = self.db._one("SELECT started_at FROM pipeline_steps WHERE run_id=? AND seq=?", rid, seq)
            if time.time() >= step["started_at"] + graph.nodes[row["current_node"]].timeout:
                raise Halt("halted_timeout", "超过节点时间上限")
            state = "awaiting_handoff" if artifact else "finished"
            self.sql.execute("""UPDATE pipeline_steps SET status=?,duration_ms=?,exit_code=?,diff_stat=?,diff_patch=?,
                review_comments=?,output=?,outcome=?,artifact_path=coalesce(?,artifact_path) WHERE run_id=? AND seq=?""",
                (state, round((time.time()-step["started_at"])*1000), code, *snapshot, comments,
                 output, outcome, artifact, rid, seq))
            if context is not None:
                self.sql.execute("UPDATE pipeline_runs SET context=? WHERE id=?", (context,rid))
            if artifact:
                self.sql.execute("UPDATE pipeline_runs SET status='awaiting_handoff' WHERE id=?", (rid,))
            else:
                feedback = comments or output
                if outcome == "failure" and "Traceback (most recent call last):" in feedback:
                    feedback = feedback[feedback.rfind("Traceback (most recent call last):"):]
                self._advance(current, graph, outcome, feedback[-2048:] if outcome in ("failure","blocked") else "")

    def _execute(self, row, graph, node):
        rid = row["id"]
        key = "pipe_"+rid
        trees = Worktrees(row["repo_path"])
        path = trees._owned(key, None, row["base_commit"])
        if not path or not path.is_dir() or path != Path(row["worktree_path"]):
            raise ValueError("流水线工作区归属不匹配")
        def snapshot():
            stat, patch = trees._snapshot(path, row["base_commit"])
            return stat.decode(errors="replace"), patch
        baseline = snapshot()
        self.sql.execute("UPDATE pipeline_steps SET diff_stat=?,diff_patch=? WHERE run_id=? AND seq=?",
                         (*baseline, rid, row["step_count"]))
        if node.kind == "slice":
            pack = build_slice(SliceRequest(str(path), json.loads(row["targets"]), max_chars=6000))
            self._finish(row, graph, baseline, "success", context=pack.to_markdown())
            return
        if node.kind == "test":
            result = trees.collect(key, None, row["base_commit"], json.loads(row["test_cmd"]),
                                   timeout=node.timeout, output_limit=8192, keep_tail=True)
            if result.test_exit_code == 124:
                raise Halt("halted_timeout", "验收超时")
            self._finish(row, graph, (result.diff_stat, result.patch), "failure" if result.test_exit_code else "success",
                         output=result.test_output, code=result.test_exit_code)
            return
        instructions = ('只读审查以下变更，返回 JSON 对象，字段为 blocking（布尔值）和 comments（文本）。'
                        if node.kind == "review" else '返回 JSON 对象，唯一字段 patch 是相对当前工作区的 Unified Diff。无需修改时返回空字符串。')
        prompt = "\n\n".join((instructions, row["task"], row["context"], "当前变更", baseline[1].decode(errors="replace"),
                             "上一步反馈", row["feedback"]))
        if node.runner_type == "handoff_pack":
            self._finish(row, graph, baseline, "handoff", code=None, artifact=self._handoff(row, node, prompt))
            return
        result = self._generate(row, graph, node, prompt)
        if node.kind == "review":
            outcome, comments = _verdict(result)
            self._finish(row, graph, baseline, outcome, comments=comments)
        else:
            if not isinstance(result, dict) or set(result) != {"patch"} or not isinstance(result["patch"], str):
                raise ValueError("模型补丁格式错误")
            if result["patch"]:
                if re.search(r"^(?:new (?:file )?mode|old mode|index [^ ]+) (?:120000|160000)$",
                             result["patch"], re.MULTILINE):
                    raise Halt("failed", "自动补丁不能创建符号链接或嵌套仓库")
                data = result["patch"].encode()
                try:
                    touched = _inspect_patch(data)
                    _ensure_no_symlink_ancestors(path, touched)
                except ValueError as exc:
                    raise Halt("failed", str(exc)) from None
                git(path, "apply", "--check", "--whitespace=nowarn", "-", input_data=data)
                self._check(rid)
                git(path, "apply", "--whitespace=nowarn", "-", input_data=data)
            self._finish(row, graph, snapshot(), "success")

    def tick(self, rid, cancel):
        with self._lease(rid):
            row = self._row(rid)
            graph = validate(json.loads(row["definition"]))
            node = graph.nodes.get(row["current_node"])
            if row["status"] != "queued":
                return
            try:
                with self.db.transaction():
                    row = self._check(rid, "queued")
                    seq = row["step_count"] + 1
                    exhausted = graph.budget.exhausted(row["step_count"], row["total_tokens"], row["cost_micros"])
                    if exhausted:
                        raise Halt("halted_budget", exhausted)
                    started = time.time()
                    self.sql.execute("UPDATE pipeline_runs SET step_count=?,status='running' WHERE id=?", (seq,rid))
                    self.sql.execute("""INSERT INTO pipeline_steps(run_id,seq,node_id,status,started_at,input_summary)
                        VALUES (?,?,?,'running',?,?)""", (rid, seq, node.id, started,
                        _json({"kind":node.kind,"task":row["task"][:240],"feedback":row["feedback"][:512],
                               "context_chars":len(row["context"]),"targets":json.loads(row["targets"])})))
                row.update(status="running", step_count=seq)
                remaining = min(node.timeout, row["deadline"] - started)
                timer = Timer(max(0, remaining), cancel.set)
                timer.daemon = True
                token = cancel_scope.set(cancel)
                timer.start()
                try:
                    self._execute(row, graph, node)
                finally:
                    timer.cancel()
                    cancel_scope.reset(token)
            except Halt as exc:
                self._stop(rid, exc.status, str(exc))
            except CancelledError:
                expired = time.time() >= min(row["deadline"], started + node.timeout) if row["status"] == "running" else False
                self._stop(rid, "halted_timeout" if expired else "cancelled", "时间上限已达" if expired else "执行已停止")
            except Exception:
                self._stop(rid, "failed", "节点执行失败，请检查工作区归属、模型响应或补丁格式")

    def resume(self, rid, review=None, *, expected_step=None):
        self._row(rid)
        with self._lease(rid):
            row = self._row(rid)
            self._expire(row)
            row = self._row(rid)
            graph = validate(json.loads(row["definition"]))
            state = row["status"]
            if expected_step is not None and row["step_count"] != expected_step:
                raise ValueError("节点序号已改变，请重新读取进度")
            if state == "awaiting_handoff":
                node = graph.nodes[row["current_node"]]
                trees = Worktrees(row["repo_path"])
                path = trees._owned("pipe_"+rid, None, row["base_commit"])
                if not path or not path.is_dir():
                    raise ValueError("交接工作区不存在")
                stat, patch = trees._snapshot(path, row["base_commit"])
                outcome, comments = "success", None
                if node.kind == "review":
                    before = self.db._one("SELECT diff_patch FROM pipeline_steps WHERE run_id=? AND seq=?", rid,row["step_count"])
                    if patch != before["diff_patch"]:
                        raise ValueError("只读审查期间工作区已改变")
                    outcome, comments = _verdict(review)
                elif review is not None:
                    raise ValueError("当前节点不是审查节点")
                try:
                    self._finish(row, graph, (stat.decode(errors="replace"),patch), outcome, comments=comments)
                except Halt as exc:
                    self._stop(rid, exc.status, str(exc))
            elif state == "initializing":
                trees = Worktrees(row["repo_path"])
                key = "pipe_" + rid
                owned = trees._owned(key, None, row["base_commit"])
                if owned is None:
                    trees.create(key, None, row["base_commit"])
                elif not owned.is_dir():
                    raise ValueError("工作区创建中断，请先清理")
                self.sql.execute("UPDATE pipeline_runs SET status='queued' WHERE id=? AND status='initializing'", (rid,))
            elif state == "interrupted":
                with self.db.transaction():
                    self._check(rid, "interrupted")
                    retries = json.loads(row["retries"])
                    key = "stage:" + row["current_node"]
                    count = retries.get(key, 0)
                    retries[key] = count + 1
                    allowed = count < graph.budget.max_retries_per_stage
                    self.sql.execute("UPDATE pipeline_runs SET status=?,reason=?,retries=? WHERE id=?",
                                     ("queued" if allowed else "halted_budget", "" if allowed else "中断重试上限",
                                      _json(retries), rid))
            else:
                raise ValueError("仅可恢复等待交接或已中断的流水线")
            if self._row(rid)["status"] == "queued":
                start_worker(self.db.path)
        return self.status(rid, wake=False)


def execute_step(db_path, rid, cancel: Cancellation):
    with Storage(db_path) as db:
        pipeline = Pipeline(db)
        try:
            pipeline.tick(rid, cancel)
        except Exception:
            # 领取前遇到锁路径损坏等错误，也要退出队列，避免空转重派。
            pipeline._stop(rid, "failed", "无法安全领取流水线节点")
