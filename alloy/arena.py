"""CLI 与本地 HTTP 层共享的竞技场业务入口。"""

import fcntl
import os
import random
import re
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .dispatcher import slot_lease, start_worker
from .models import ArenaRun, CandidateSlot, LedgerEntry, SliceRequest, SlotSpec
from .runners.base import RunnerTask
from .runners import RUNNERS
from .slicer import build_slice
from .storage import Storage
from .worktree import Worktrees, apply_patch_3way, preview_apply_patch, safe_child_path

SLOTS = ("slot_a", "slot_b")


class Arena:
    def __init__(self, storage: Storage):
        self.db = storage
        self.data = storage.path.parent

    @contextmanager
    def _lock(self, run_id):
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("轮次标识无效")
        folder = self.data / "locks"
        folder.mkdir(exist_ok=True)
        with (folder / f"{run_id}.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("此轮正在执行其他操作，请稍后重试") from exc
            yield

    def create(self, repo_path, targets, title, prompt, test_cmd, models=None, *, slot_specs=None,
               category="通用", max_chars=32000, token_budget=8000):
        if (models is None) == (slot_specs is None):
            raise ValueError("请选择模型列表或槽位配置中的一种")
        values = models if models is not None else slot_specs
        if not isinstance(values, (tuple, list)) or len(values) != 2:
            raise ValueError("必须提供恰好两个候选")
        try:
            specs = ([SlotSpec("handoff_pack", m) for m in values] if models is not None else
                     [v if isinstance(v, SlotSpec) else SlotSpec(**v) for v in values])
        except TypeError:
            raise ValueError("槽位配置字段无效") from None
        if isinstance(test_cmd, str) or not test_cmd or not all(isinstance(a, str) for a in test_cmd):
            raise ValueError("验收命令必须是非空 argv 数组")
        trees = Worktrees(repo_path)
        run = ArenaRun(str(trees.root), trees.head(), title, prompt, list(test_cmd), task_category=category)
        random.SystemRandom().shuffle(specs)
        candidates = [CandidateSlot(run.id, slot, spec.runner_type, spec.model_name, trees.branch(run.id, slot),
                                    str(trees.path(run.id, slot)), reasoning_effort=spec.reasoning_effort)
                      for slot, spec in zip(SLOTS, specs)]
        # 先取得锁再公布轮次，使其他进程无法清理正在创建的工作区。
        with self._lock(run.id):
            with self.db.transaction():
                self.db.save_run(run)
                for candidate in candidates:
                    self.db.save_candidate(candidate)
            try:
                self.db.conn.execute("UPDATE arena_runs SET status='running' WHERE id=?", (run.id,))
                for candidate in candidates:
                    trees.create(run.id, candidate.slot_label, run.base_commit)
                # 同一份 HEAD 快照，避免主工作区草稿进入任一候选输入。
                rel_targets = []
                for target in targets:
                    file, sep, symbol = target.partition(":")
                    path = Path(file)
                    if path.is_absolute():
                        resolved = path.resolve()
                        if not resolved.is_relative_to(trees.root):
                            raise ValueError(f"目标超出仓库：{file}")
                        path = resolved.relative_to(trees.root)
                    rel_targets.append(str(path) + sep + symbol)
                query = SliceRequest(candidates[0].worktree_path, rel_targets, max_chars=max_chars,
                                     token_budget=token_budget)
                pack = build_slice(query)
                pack.query.repo_path = run.repo_path
                run.slice_id = pack.id
                cli = Path(__file__).resolve().parents[1] / "alloy_cli.py"
                for candidate in candidates:
                    if candidate.runner_type != "handoff_pack":
                        candidate.status = "queued"
                        continue
                    argv = [sys.executable, str(cli), "--data-dir", str(self.data),
                            "arena", "collect", run.id, candidate.slot_label]
                    result = RUNNERS[candidate.runner_type]().dispatch(RunnerTask(run, candidate, pack, self.data, argv))
                    candidate.status = result.status
                    candidate.input_tokens = result.input_tokens
                    candidate.output_tokens = result.output_tokens
                    candidate.est_cost_usd = result.est_cost_usd
                    candidate.notes = result.notes
                auto = any(c.status == "queued" for c in candidates)
                run.status = "running" if auto else "awaiting_handoff"
                with self.db.transaction():
                    self.db.save_slice(pack)
                    self.db.save_run(run)
                    for candidate in candidates:
                        self.db.save_candidate(candidate)
                if auto:
                    start_worker(self.db.path)
            except Exception:
                self._cleanup(run.id)
                raise
        return self.db.get_run(run.id)

    def collect(self, run_id, slot, *, timeout=60, output_limit=65536):
        with self._lock(run_id):
            run = self.db._run(run_id)
            state = self.db._one("SELECT status FROM arena_candidates WHERE run_id=? AND slot_label=?",
                                 run_id, slot)["status"]
            if run["status"] in ("decided", "cleaned", "cancelling") or state not in ("awaiting_handoff", "evaluated"):
                raise ValueError("当前轮次状态不允许回收")
            trees = Worktrees(run["repo_path"])
            result = trees.collect(run_id, slot, run["base_commit"], run["test_cmd"],
                                   timeout=timeout, output_limit=output_limit)
            with self.db.transaction():
                self.db.record_collection(run_id, slot, result)
            return self.db.get_candidate(run_id, slot)

    def _export_patch(self, run_id, slot):
        row = self.db._one("SELECT diff_patch FROM arena_candidates WHERE run_id=? AND slot_label=?",
                           run_id, slot)
        path = safe_child_path(self.data, "patches", run_id, f"{slot}.patch", label="补丁导出目录")
        folder = path.parent
        folder.mkdir(parents=True, exist_ok=True)
        # 再次校验目标文件本身不是符号链接
        if path.is_symlink():
            raise ValueError("补丁导出路径包含符号链接")
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(row["diff_patch"])
                stream.flush()
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        return str(path)

    def apply_winner_patch(self, run_id: str, *, dry_run: bool = True) -> dict:
        """安全预检或三方应用已揭晓轮次的胜者补丁；默认仅预检（dry_run=True）。"""
        with self._lock(run_id):
            run = self.db._run(run_id)
            if not run["revealed"]:
                raise ValueError("本轮尚未揭晓，禁止预检或应用补丁")
            winner = run["winner_slot"]
            if winner not in SLOTS:
                raise ValueError("本轮不存在胜者槽位，无法应用补丁")
            row = self.db._one(
                "SELECT diff_patch FROM arena_candidates WHERE run_id=? AND slot_label=?",
                run_id, winner,
            )
            patch_bytes = bytes(row["diff_patch"])
            patch_path = safe_child_path(self.data, "patches", run_id, f"{winner}.patch", label="补丁导出目录")
            if dry_run:
                result = preview_apply_patch(run["repo_path"], patch_bytes)
                result.update({
                    "run_id": run_id,
                    "winner_slot": winner,
                    "dry_run": True,
                    "applied": False,
                    "patch_path": str(patch_path) if patch_path.is_file() else None,
                })
                return result
            result = apply_patch_3way(run["repo_path"], patch_bytes)
            result.update({
                "run_id": run_id,
                "winner_slot": winner,
                "dry_run": False,
                "applied": True,
                "patch_path": str(patch_path) if patch_path.is_file() else None,
            })
            return result

    def decide(self, run_id, winner):
        if winner not in (*SLOTS, "tie", "discard"):
            raise ValueError("胜者必须是槽位、tie 或 discard")
        with self._lock(run_id):
            run = self.db._run(run_id)
            if run["revealed"]:
                if run["winner_slot"] != winner:
                    raise ValueError("本轮已经揭晓，不能更改胜者")
            elif run["status"] not in ("evaluated", "failed"):
                raise ValueError("请先回收并验收全部候选")
            if not run["revealed"] and winner in SLOTS and self.db.get_candidate(run_id, winner)["status"] != "evaluated":
                raise ValueError("执行失败的槽位不能作为胜者")
            with self.db.transaction():
                if not run["revealed"]:
                    self._write_verdict(run, winner)
                patch = self._export_patch(run_id, winner) if winner in SLOTS else None
            result = self.db.get_run(run_id)
            result["patch_path"] = patch
            return result

    def _write_verdict(self, run, winner):
        run_id = run["id"]
        pack = self.db.get_slice(run["slice_id"])
        saved = max(0, pack["full_repo_tokens"] - pack["sliced_tokens"])
        for row in self.db.conn.execute("SELECT * FROM arena_candidates WHERE run_id=?", (run_id,)):
            verdict = winner
            if winner in SLOTS:
                verdict = "win" if row["slot_label"] == winner else "loss"
            total = None
            if row["input_tokens"] is not None and row["output_tokens"] is not None:
                total = row["input_tokens"] + row["output_tokens"]
            entry = LedgerEntry(run_id, row["id"], run["task_category"], row["runner_type"],
                                row["model_name"], bool(row["first_pass_ok"]), row["retries"],
                                row["duration_ms"], total, row["est_cost_usd"], verdict, saved)
            self.db.save_entry(entry)
        self.db.conn.execute("UPDATE arena_runs SET status='decided',revealed=1,winner_slot=? WHERE id=?",
                             (winner, run_id))
        self.db.conn.execute("UPDATE arena_candidates SET status='decided' WHERE run_id=?", (run_id,))

    def _cleanup(self, run_id):
        run = self.db._run(run_id)
        if run["status"] == "cleaned":
            return
        trees = Worktrees(run["repo_path"])
        self.db.conn.execute("UPDATE arena_runs SET status='cancelling' WHERE id=?", (run_id,))
        for slot in SLOTS:
            with slot_lease(self.db.path, run_id, slot):
                trees.cleanup(run_id, slot)
            (self.data / "handoffs" / run_id / f"{slot}.json").unlink(missing_ok=True)
        with self.db.transaction():
            self.db.conn.execute("UPDATE arena_runs SET status='cleaned' WHERE id=?", (run_id,))
            self.db.conn.execute("UPDATE arena_candidates SET status='cleaned' WHERE run_id=?", (run_id,))

    def status(self, run_id):
        detail = self.db.get_run(run_id)
        if detail["status"] == "running" and any(c["status"] in ("queued", "executing") for c in detail["candidates"]):
            start_worker(self.db.path)
        return detail

    def cancel(self, run_id):
        """停止单轮自动任务，保留工作区及已经生成的结果。"""
        with self.db.transaction():
            run = self.db._run(run_id)
            if run["status"] == "running":
                self.db.conn.execute("UPDATE arena_candidates SET status='failed',error_message='执行已取消' "
                                     "WHERE run_id=? AND status IN ('queued','executing')", (run_id,))
                self.db.refresh_status(run_id)
        for slot in SLOTS:
            with slot_lease(self.db.path, run_id, slot):
                pass
        return self.db.get_run(run_id)

    def cleanup(self, run_id):
        with self._lock(run_id):
            self._cleanup(run_id)
            return self.db.get_run(run_id)
