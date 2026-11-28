import copy
import json
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

from alloy.dispatcher import Dispatcher
from alloy.pipeline import Pipeline
from alloy.pipeline_models import template, validate
from alloy.runners.base import RunnerResult
from alloy.storage import Storage
from support import RepositoryTest

PATCH = "--- a/main.py\n+++ b/main.py\n@@ -1,2 +1,2 @@\n def answer():\n-    return 1\n+    return 2\n"
CHECK = [sys.executable, "-c", "from main import answer; assert answer()==2, '期望为二'"]


class PipelineTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.db = self.enterContext(Storage(self.data / "alloy.db"))
        self.pipe = Pipeline(self.db)
        self.spec = template()
        self.enterContext(patch("alloy.pipeline.start_worker"))
        self.model = self.enterContext(patch("alloy.pipeline.OllamaHttpRunner.generate_bounded"))

    def create(self, cmd=None):
        return self.pipe.create(self.repo, ["main.py:answer"], "修正返回值", cmd or CHECK, self.spec)["id"]

    def drain(self, rid):
        Dispatcher(self.db.path).drain()
        return self.pipe.status(rid)

    def replies(self, *values):
        self.model.side_effect = [RunnerResult("running", exit_code=0, input_tokens=12, output_tokens=9,
                                               stdout=json.dumps(v, ensure_ascii=False)) for v in values]

    def test_first_pass_and_owned_cleanup(self):
        self.write("main.py", "# 草稿\n")
        self.replies({"patch":PATCH}, {"blocking":False,"comments":"通过"})
        rid = self.create()
        run = self.drain(rid)
        self.assertEqual(run["status"], "completed", run["reason"])
        self.assertEqual([s["node_id"] for s in run["steps"]], ["slice","implement","test","review"])
        self.assertEqual(run["total_tokens"], 42)
        self.assertIn("+    return 2", self.pipe.status(rid, step=4)["step_diff"])
        self.assertEqual(run["steps"][-1]["review_comments"], "通过")
        self.assertEqual(Path(run["worktree_path"]), self.repo/".alloy_worktrees"/("pipe_"+rid))
        self.pipe.cleanup(rid)
        self.pipe.cleanup(rid)
        self.assertFalse(Path(run["worktree_path"]).exists())
        self.assertEqual((self.repo/"main.py").read_text(), "# 草稿\n")

    def test_failed_test_feedback_and_fix(self):
        self.replies({"patch":""}, {"patch":PATCH}, {"blocking":False,"comments":"通过"})
        run = self.drain(self.create())
        self.assertEqual(run["status"], "completed", run["reason"])
        self.assertEqual([s["node_id"] for s in run["steps"]], ["slice","implement","test","fix","test","review"])
        self.assertIn("期望为二", self.model.call_args_list[1].args[0])

    def test_review_backedge_once(self):
        self.replies({"patch":PATCH}, {"blocking":True,"comments":"阻断问题"},
                     {"patch":""}, {"blocking":True,"comments":"仍有问题"})
        run = self.drain(self.create())
        self.assertEqual(run["status"], "halted_budget")
        self.assertIn("阻断问题", self.model.call_args_list[2].args[0])

    def test_preflight_token_cost_steps_and_retry_guards(self):
        for key, value in (("max_total_steps",1), ("max_total_tokens",8), ("max_est_cost_usd",0)):
            with self.subTest(key=key):
                self.spec = template()
                self.spec["budget"][key] = value
                self.spec["nodes"][1]["usd_per_million_tokens"] = 4
                self.assertEqual(self.drain(self.create())["status"], "halted_budget")
                self.model.assert_not_called()
        self.spec = template()
        self.spec["budget"]["max_retries_per_stage"] = 0
        self.replies({"patch":""})
        self.assertEqual(self.drain(self.create())["status"], "halted_budget")
        self.assertEqual(self.model.call_count,1)

    def test_handoff_resume_after_reopen(self):
        self.spec["nodes"][1]["runner_type"] = "handoff_pack"
        rid = self.create()
        run = self.drain(rid)
        self.assertEqual(run["status"], "awaiting_handoff")
        handoff = json.loads(Path(run["steps"][-1]["artifact_path"]).read_text())
        self.assertIn("def answer", handoff["prompt"])
        (Path(run["worktree_path"])/"main.py").write_text("def answer(): return 2\n")
        self.replies({"blocking":False,"comments":"通过"})
        with Storage(self.db.path) as db:
            Pipeline(db).resume(rid)
            with self.assertRaises(ValueError):
                Pipeline(db).resume(rid)
        self.assertEqual(self.drain(rid)["status"], "completed")

    def test_cancel_running_test_and_wall_timeout(self):
        self.spec["nodes"][1]["runner_type"] = "handoff_pack"
        for cancel in (True, False):
            self.spec["budget"]["max_wall_seconds"] = 20 if cancel else 1.3
            rid = self.create([sys.executable, "-c", "import pathlib,time;pathlib.Path('started').touch();time.sleep(30)"])
            run = self.drain(rid)
            self.pipe.resume(rid)
            worker = threading.Thread(target=Dispatcher(self.db.path).drain)
            worker.start()
            deadline = time.monotonic()+4
            while not (Path(run["worktree_path"])/"started").exists() and time.monotonic()<deadline:
                time.sleep(0.02)
            if cancel:
                self.pipe.cancel(rid)
            worker.join(4)
            self.assertFalse(worker.is_alive())
            self.assertEqual(self.pipe.status(rid)["status"], "cancelled" if cancel else "halted_timeout")
            self.pipe.cleanup(rid)

    def test_declaration_rejects_cycles_and_unknown_parameters(self):
        for mutation in ("cycle","unbounded","unknown","unreachable","nan","duplicate"):
            spec = copy.deepcopy(self.spec)
            if mutation == "cycle":
                spec["edges"][0]["to"] = "slice"
            elif mutation == "unbounded":
                next(e for e in spec["edges"] if e["on"]=="failure").pop("max_retries")
            elif mutation == "unknown":
                spec["nodes"][1]["command"] = "无效"
            elif mutation == "unreachable":
                spec["nodes"].append({"id":"orphan","kind":"test"})
            elif mutation == "nan":
                spec["budget"]["max_wall_seconds"] = float("nan")
            else:
                spec["edges"].append(spec["edges"][0])
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                validate(spec)

    def test_v01_migration_preserves_history_and_foreign_keys(self):
        from contextlib import closing
        import sqlite3
        dbfile = self.root/"legacy.db"
        with closing(sqlite3.connect(dbfile)) as old:
            old.executescript((Path(__file__).parent/"fixtures"/"v0_1_schema.sql").read_text())
            old.execute("INSERT INTO slices VALUES (?,?,?,?,?,?,?,?)",
                        ("old","2026",str(self.repo),"{}",60,15,0.75,'{"id":"old","sliced_tokens":15}'))
            old.execute("""INSERT INTO arena_runs VALUES
                ('round','2026',?,'base','任务','说明','["true"]','old','一般','cleaned','slot_a',1)""",
                        (str(self.repo),))
            old.execute("""INSERT INTO arena_candidates(id,run_id,slot_label,runner_type,model_name,branch_name,
                worktree_path,status,duration_ms,test_output,diff_stat,diff_patch,notes,retries)
                VALUES ('candidate','round','slot_a','handoff_pack','甲','branch','dir','cleaned',9,'','',?,'',0)""",
                        (b"\xffpatch",))
            old.execute("INSERT INTO ledger_entries VALUES ('entry','2026','round','candidate','一般','handoff_pack','甲',1,0,9,42,0,45,'win')")
            old.commit()
            before = list(old.iterdump())
        with Storage(dbfile) as upgraded:
            after = list(upgraded.conn.iterdump())
            self.assertTrue(set(before) <= set(after))
            self.assertEqual(upgraded.ledger_summary()[0]["total_tokens"], 42)
            self.assertEqual(upgraded.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            tables = {r[0] for r in upgraded.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"pipeline_runs", "pipeline_steps", "project_facts", "embedding_cache"} <= tables)
        with Storage(dbfile) as reopened:
            self.assertEqual(reopened.get_slice("old")["sliced_tokens"], 15)

    def test_unmetered_provider_and_missing_usage_fail_closed(self):
        self.spec["nodes"][1]["runner_type"] = "codex_cli"
        rid = self.create()
        self.assertEqual(self.drain(rid)["status"], "halted_budget")
        self.model.assert_not_called()
        self.spec = template()
        self.model.return_value = RunnerResult("running", exit_code=0, stdout='{"patch":""}')
        run = self.drain(self.create())
        self.assertEqual(run["status"], "halted_budget")
        self.assertGreater(run["total_tokens"], 0)
        self.assertIsNone(run["steps"][-1]["input_tokens"])

    def test_only_explicit_resume_replays_interrupted_work(self):
        from alloy.process import Cancellation
        rid = self.create()
        self.pipe.tick(rid, Cancellation())
        self.db.conn.execute("UPDATE pipeline_runs SET status='running',step_count=2,total_tokens=200 WHERE id=?", (rid,))
        self.db.conn.execute("""INSERT INTO pipeline_steps(run_id,seq,node_id,status,started_at,input_summary,charged_tokens)
            VALUES (?,2,'implement','running',?,'已领取',200)""", (rid,time.time()))
        self.assertEqual(self.drain(rid)["status"], "interrupted")
        self.model.assert_not_called()
        self.pipe.resume(rid)
        self.replies({"patch":PATCH},{"blocking":False,"comments":"通过"})
        run = self.drain(rid)
        self.assertEqual(run["status"],"completed")
        self.assertEqual(run["total_tokens"],242)
        self.assertEqual(run["steps"][1]["status"], "interrupted")
        self.assertEqual(run["retries"]["stage:implement"], 1)

    def test_cost_metering_and_exact_exhaustion_skips_next_node(self):
        self.spec["budget"]["max_est_cost_usd"] = 0.003072
        self.spec["nodes"][1]["usd_per_million_tokens"] = 1
        self.model.return_value = RunnerResult("running", exit_code=0, input_tokens=2048,output_tokens=1024,
                                               stdout=json.dumps({"patch":PATCH}))
        run = self.drain(self.create())
        self.assertEqual(run["status"], "halted_budget")
        self.assertEqual([s["node_id"] for s in run["steps"]], ["slice","implement"])
        self.assertEqual(run["cost_micros"],3072)

    def test_long_failure_log_keeps_final_error_for_fix(self):
        cmd = [sys.executable, "-c", "from main import answer;print('x'*15000);assert answer()==2, '最终断言'"]
        self.replies({"patch":""}, {"patch":PATCH}, {"blocking":False,"comments":"正常"})
        run = self.drain(self.create(cmd))
        self.assertEqual(run["status"],"completed")
        prompt = self.model.call_args_list[1].args[0]
        self.assertIn("最终断言", prompt)
        self.assertNotIn("x"*2100, prompt)

    def test_cli_handoff_review_and_cleanup(self):
        from support import CLI
        for node in self.spec["nodes"]:
            if "runner_type" in node:
                node["runner_type"] = "handoff_pack"
        definition = self.root/"pipeline.json"
        definition.write_text(json.dumps(self.spec))
        cmd = [sys.executable,str(CLI),"--data-dir",str(self.data),"run"]
        def cli(*args):
            return json.loads(self.command(cmd+list(args))[1])
        def wait_state(state):
            deadline = time.monotonic()+6
            while time.monotonic()<deadline:
                current = cli("status", rid)
                if current["status"] == state:
                    return current
                time.sleep(0.04)
            self.fail(str(current))
        rid = cli("create","--repo",str(self.repo),"--target","main.py","--prompt","任务","--test-cmd","true",
                  "--definition",str(definition))["id"]
        first = wait_state("awaiting_handoff")
        (Path(first["worktree_path"])/"main.py").write_text("def answer(): return 2\n")
        cli("resume", rid)
        review = wait_state("awaiting_handoff")
        self.assertEqual(review["current_node"], "review")
        cli("resume",rid,"--review-result",'{"blocking":false,"comments":"人工审查通过"}')
        self.assertEqual(cli("status",rid,"--step","4")["status"], "completed")
        self.assertTrue(cli("cleanup",rid)["cleaned"])
        self.assertEqual(cli("cancel",rid)["status"],"completed")


    def test_read_only_review_blocks_invalid_or_changed_handoff(self):
        self.spec["nodes"][-1]["runner_type"] = "handoff_pack"
        self.replies({"patch": PATCH})
        rid = self.create()
        run = self.drain(rid)
        self.assertEqual(run["current_node"], "review")
        with self.assertRaises(ValueError):
            self.pipe.resume(rid, {"blocking": "false", "comments": "不合法"})
        with self.assertRaises(ValueError):
            self.pipe.resume(rid, {"blocking": False, "comments": ""}, expected_step=1)
        path = Path(run["worktree_path"]) / "main.py"
        path.write_text("# 审查阶段的意外修改")
        with self.assertRaisesRegex(ValueError, "只读"):
            self.pipe.resume(rid, {"blocking": False, "comments": ""})
        self.assertEqual(self.pipe.status(rid)["status"], "awaiting_handoff")

    def test_node_timeout_halts_without_retry(self):
        self.spec["nodes"][2]["timeout"] = 0.4
        self.replies({"patch": PATCH})
        run = self.drain(self.create([sys.executable, "-c", "import time; time.sleep(10)"]))
        self.assertEqual(run["status"], "halted_timeout")
        self.assertEqual(run["steps"][-1]["exit_code"], 124)
        self.assertEqual(self.model.call_count, 1)

    def test_manual_wait_counts_toward_wall_deadline(self):
        self.spec["nodes"][1]["runner_type"] = "handoff_pack"
        rid = self.create()
        self.assertEqual(self.drain(rid)["status"], "awaiting_handoff")
        self.db.conn.execute("UPDATE pipeline_runs SET deadline=? WHERE id=?", (time.time()-1, rid))
        self.assertEqual(self.pipe.status(rid)["status"], "halted_timeout")
        with self.assertRaises(ValueError):
            self.pipe.resume(rid)
        self.model.assert_not_called()

    def test_handoff_default_timeout_follows_wall_budget_unless_overridden(self):
        self.spec["nodes"][1]["runner_type"] = "handoff_pack"
        self.spec["budget"]["max_wall_seconds"] = 900
        rid = self.create()
        self.assertEqual(self.drain(rid)["status"], "awaiting_handoff")
        # 模拟人工交接等待 150 秒（大于自动节点默认 60s，但仍在 900s 墙钟内）：不得误熔断
        self.db.conn.execute(
            "UPDATE pipeline_steps SET started_at=? WHERE run_id=? AND seq=2",
            (time.time() - 150, rid),
        )
        self.assertEqual(self.pipe.status(rid)["status"], "awaiting_handoff")
        self.pipe.cleanup(rid)

        # 若节点显式指定 timeout，仍严格按显式超时熔断
        self.spec["nodes"][1]["timeout"] = 30
        rid2 = self.create()
        self.assertEqual(self.drain(rid2)["status"], "awaiting_handoff")
        self.db.conn.execute(
            "UPDATE pipeline_steps SET started_at=? WHERE run_id=? AND seq=2",
            (time.time() - 45, rid2),
        )
        halted = self.pipe.status(rid2)
        self.assertEqual(halted["status"], "halted_timeout")
        self.assertIn("人工交接节点超时", halted["reason"])
        self.pipe.cleanup(rid2)


class BoundedRunnerTests(RepositoryTest):
    def test_provider_limits_and_local_weight_check(self):
        import io
        from alloy.runners.ollama_http import OllamaHttpRunner
        runner = OllamaHttpRunner()
        def reply(payload):
            return io.BytesIO(json.dumps(payload).encode())
        with patch.object(runner.opener,"open", side_effect=[
            reply({"model_info":{"architecture":"test"}}),
            reply({"done":True,"response":"{}","eval_count":2,"prompt_eval_count":7})
        ]) as op:
            result = runner.generate_bounded("审查","本地",context_limit=2048,output_limit=32)
            sent = json.loads(op.call_args.args[0].data)
            self.assertEqual(sent["options"], {"num_ctx":2048,"num_predict":32})
            self.assertEqual(result.input_tokens,7)
        with patch.object(runner.opener,"open",return_value=reply({"remote_host":"远程"})) as op:
            with self.assertRaises(ValueError):
                runner.generate_bounded("审查","模型",context_limit=2048,output_limit=32)
            self.assertEqual(op.call_count, 1)
