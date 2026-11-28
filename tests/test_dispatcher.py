import json
import sys
import threading
from pathlib import Path
from unittest.mock import patch

from support import CLI, RepositoryTest
from alloy.arena import Arena
from alloy.dispatcher import Dispatcher
from alloy.models import SlotSpec
from alloy.runners.base import RunnerResult
from alloy.storage import Storage


class DispatchTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.db = self.enterContext(Storage(self.data / "alloy.db"))
        self.arena = Arena(self.db)
        self.enterContext(patch("alloy.arena.start_worker"))
        self.worker = Dispatcher(self.db.path)

    def create(self, *specs):
        return self.arena.create(self.repo, ["main.py"], "修复", "执行验收", ["true"], slot_specs=list(specs))

    def start(self):
        thread = threading.Thread(target=self.worker.drain)
        thread.start()
        self.addCleanup(thread.join, 10)
        return thread

    def test_two_codex_slots_overlap_and_collect_once(self):
        barrier = threading.Barrier(2)
        seen = {}
        def dispatch(_, task):
            seen[task.candidate.model_name] = task.candidate.reasoning_effort
            barrier.wait(5)
            (Path(task.candidate.worktree_path) / "main.py").write_text("# codex CLI 结果\n")
            return RunnerResult("running", exit_code=0, duration_ms=29, stdout="OpenAI GPT-Secret")
        with patch("alloy.runners.CodexCliRunner.dispatch", dispatch):
            run = self.create(SlotSpec("codex_cli", "模型一", "medium"), SlotSpec("codex_cli", "模型二", "high"))
            self.assertEqual({c["status"] for c in run["candidates"]}, {"queued"})
            self.worker.drain()
        detail = self.db.get_run(run["id"])
        self.assertEqual(seen, {"模型一":"medium","模型二":"high"})
        self.assertEqual(detail["status"], "evaluated")
        for c in detail["candidates"]:
            self.assertEqual((c["test_exit_code"], c["retries"], c["runner_duration_ms"]), (0,0,29))
        self.assertNotIn("codex", json.dumps(detail).lower())
        decided = self.arena.decide(run["id"], "slot_b")
        self.assertEqual(decided["candidates"][0]["runner_stdout"], "OpenAI GPT-Secret")

    def test_mixed_manual_collect_during_execution_and_cleanup(self):
        started = threading.Event()
        def dispatch(_, task):
            started.set()
            task.cancel_event.wait(8)
            return RunnerResult("running", exit_code=0)
        with patch("alloy.runners.CodexCliRunner.dispatch", dispatch):
            run = self.create(SlotSpec("codex_cli","模型一"), SlotSpec("handoff_pack","模型二"))
            rid = run["id"]
            manual, auto = sorted(run["candidates"], key=lambda c:c["status"])
            worker = self.start()
            self.assertTrue(started.wait(5))
            self.assertEqual(self.db.get_candidate(rid,auto["slot_label"])["status"],"executing")
            with self.assertRaises(ValueError):
                self.arena.collect(rid,auto["slot_label"])
            self.assertEqual(self.arena.collect(rid,manual["slot_label"])["test_exit_code"],0)
            self.assertEqual(self.arena.cleanup(rid)["status"],"cleaned")
            worker.join(4)
            self.assertFalse(worker.is_alive())
            self.assertEqual(self.git("branch", "--list", "alloy/*"), "")

    def test_ollama_artifact_and_metrics_survive_manual_collection(self):
        response = RunnerResult("running", exit_code=0, stdout="建议内容", input_tokens=8, output_tokens=4, duration_ms=69)
        run = self.create(SlotSpec("ollama_http","qwen3.5:9b"), SlotSpec("handoff_pack","手工"))
        with patch("alloy.runners.OllamaHttpRunner.dispatch",return_value=response):
            self.worker.drain()
        cand = next(c for c in self.db.get_run(run["id"])["candidates"] if c["artifact_path"])
        self.assertEqual(Path(cand["artifact_path"]).read_text(),"建议内容")
        self.assertEqual(cand["status"],"awaiting_handoff")
        self.assertEqual((Path(cand["worktree_path"])/"main.py").read_text(),(self.repo/"main.py").read_text())
        final = self.arena.collect(run["id"],cand["slot_label"])
        self.assertEqual((final["input_tokens"],final["output_tokens"],final["duration_ms"]),(8,4,69))

    def test_failure_and_timeout_do_not_leak_or_block_reveal(self):
        def dispatch(_, task):
            if task.candidate.reasoning_effort == "low":
                raise RuntimeError("OpenAI codex CLI 模型一 secret")
            return RunnerResult("created", exit_code=124, timed_out=True, stderr="GPT 模型二 仅诊断可见", notes="codex CLI 退出")
        run = self.create(SlotSpec("codex_cli","模型一","low"), SlotSpec("codex_cli","模型二","high"))
        with patch("alloy.runners.CodexCliRunner.dispatch", dispatch):
            self.worker.drain()
        detail = self.db.get_run(run["id"])
        self.assertEqual(detail["status"],"failed")
        raw = json.dumps(detail,ensure_ascii=False).lower()
        for forbidden in ("model_name","runner_type","reasoning_effort","runner_stderr","notes","codex","仅诊断可见","模型一","模型二"):
            self.assertNotIn(forbidden, raw)
        self.assertTrue(all(c["error_message"] for c in detail["candidates"]))
        with self.assertRaises(ValueError):
            self.arena.decide(run["id"], "slot_a")
        detail = self.arena.decide(run["id"], "discard")
        self.assertIn("GPT 模型二 仅诊断可见", [c["runner_stderr"] for c in detail["candidates"]])

    def test_legacy_database_migrates_without_losing_patch(self):
        run = self.arena.create(self.repo, ["main.py"], "标题","提示", ["true"], ["甲","乙"])
        slot = run["candidates"][0]["slot_label"]
        self.db.conn.execute("UPDATE arena_candidates SET diff_patch=?", (b"\xffpatch",))
        for name in ("reasoning_effort", "artifact_path", "runner_stdout", "runner_stderr",
                     "runner_duration_ms", "test_duration_ms", "runner_exit_code", "runner_truncated", "error_message"):
            self.db.conn.execute(f"ALTER TABLE arena_candidates DROP COLUMN {name}")
        with Storage(self.db.path) as migrated:
            row = migrated._one("SELECT * FROM arena_candidates WHERE run_id=? AND slot_label=?",run["id"],slot)
            self.assertEqual(row["diff_patch"],b"\xffpatch")
            self.assertIsNone(row["reasoning_effort"])
            self.assertEqual(migrated.get_run(run["id"])["status"],"awaiting_handoff")

    def test_cli_models_alias_and_status(self):
        cli = [sys.executable,str(CLI),"--data-dir",str(self.data),"arena"]
        _, out = self.command(cli+["create","--repo",str(self.repo),"--target","main.py","--title","标题",
                              "--prompt","提示","--test-cmd","true","--models","甲","乙"])
        rid = json.loads(out)["id"]
        self.assertEqual(json.loads(self.command(cli+["status",rid])[1])["status"],"awaiting_handoff")

    def test_cancel_blocking_local_http_request(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        received = threading.Event()
        release = threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                received.set()
                release.wait(12)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(release.set)
        with patch("alloy.runners.ollama_http.BASE_URL", "http://127.0.0.1:%d" % server.server_port):
            run = self.create(SlotSpec("ollama_http", "本地模型"), SlotSpec("handoff_pack", "手工"))
            worker = self.start()
            self.assertTrue(received.wait(4))
            detail = self.arena.cancel(run["id"])
            self.assertEqual({c["status"] for c in detail["candidates"]}, {"failed", "awaiting_handoff"})
            self.assertTrue(all(Path(c["worktree_path"]).is_dir() for c in detail["candidates"]))
            worker.join(2)
            self.assertFalse(worker.is_alive())

    def test_detached_cli_pool_is_shared_across_rounds(self):
        import os
        import time

        fake = self.root / "codex"
        gate = self.root / "release"
        fake.write_text(f"#!{sys.executable}\n" + """
from pathlib import Path
import sys, time
here = Path.cwd()
(here / '.started').touch()
end = time.monotonic() + 12
while not Path(sys.argv[0]).with_name('release').exists():
    if time.monotonic() >= end:
        sys.exit(2)
    time.sleep(0.04)
(here / '.started').unlink()
(here / 'main.py').write_text('def answer(): return 2\\n')
print('mock codex CLI')
""")
        fake.chmod(0o755)
        command = [sys.executable, str(CLI), "--data-dir", str(self.data), "arena"]
        def cli(*args):
            return json.loads(self.command(command + list(args))[1])
        def until(check):
            deadline = time.monotonic() + 7
            while not check():
                if time.monotonic() > deadline:
                    self.fail("等待后台状态超时")
                time.sleep(0.05)
        args = ["create", "--repo", str(self.repo), "--target", "main.py", "--title", "修改",
                "--prompt", "修改源码", "--test-cmd", "true", "--slot-spec", "codex_cli:模型甲:high",
                "--slot-spec", "codex_cli:模型乙:low"]
        with patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"]}):
            first = cli(*args)["id"]
            try:
                until(lambda: len(list(self.repo.rglob(".started"))) == 2)
                second = cli(*args)["id"]
                status = cli("status", second)
                self.assertEqual({c["status"] for c in status["candidates"]}, {"queued"})
                self.assertEqual(len(list(self.repo.rglob(".started"))), 2)
            finally:
                gate.touch()
            for rid in (first, second):
                until(lambda: self.db.get_run(rid)["status"] == "evaluated")
                status = cli("status", rid)
                self.assertNotIn("mock codex", json.dumps(status))
                self.assertTrue(all(c["test_exit_code"] == 0 for c in status["candidates"]))
                self.assertEqual(cli("decide", rid, "slot_a")["candidates"][0]["runner_stdout"].strip(), "mock codex CLI")
                cli("cleanup", rid)

    def test_stop_worker_cancels_inflight_tasks(self):
        started = threading.Barrier(3)
        def dispatch(_, task):
            started.wait(3)
            task.cancel_event.wait(6)
            return RunnerResult("running", exit_code=0)
        with patch("alloy.runners.CodexCliRunner.dispatch", dispatch):
            specs = [SlotSpec("codex_cli", m) for m in ("甲","乙")]
            rid = self.create(*specs)["id"]
            worker = self.start()
            started.wait(4)
            self.worker.stop()
            worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual({c["status"] for c in self.db.get_run(rid)["candidates"]}, {"failed"})

    def test_recovery_never_redispatches_previously_claimed_slot(self):
        run = self.create(SlotSpec("codex_cli", "模型一"), SlotSpec("handoff_pack", "人工"))
        self.db.conn.execute("UPDATE arena_candidates SET status='executing' WHERE status='queued'")
        with patch("alloy.runners.CodexCliRunner.dispatch") as dispatch:
            self.worker.drain()
            dispatch.assert_not_called()
        status = self.db.get_run(run["id"])
        failed = next(c for c in status["candidates"] if c["status"] == "failed")
        self.assertEqual(failed["error_message"], "上次执行已中断")

    def test_rejected_specs_and_tagged_model(self):
        from alloy_cli import parse_slot
        self.assertEqual(parse_slot("ollama_http:qwen3.5:9b").model_name, "qwen3.5:9b")
        self.assertEqual(parse_slot("ollama_http:qwen3.5:9b:medium").reasoning_effort, "medium")
        for specs in ([], [{"runner_type": "未知", "model_name": "A"}]*2,
                      [{"runner_type": "codex_cli", "model_name": "  "}]*2,
                      [{"runner_type": "codex_cli", "model_name": "A", "reasoning_effort": "无效"}]*2):
            with self.subTest(specs=specs), self.assertRaises(ValueError):
                self.create(*specs)
        self.assertEqual(self.db.list_runs(), [])

    def test_suggestion_rejects_redirected_output_directory(self):
        run = self.create(SlotSpec("ollama_http", "本地模型"), SlotSpec("handoff_pack", "人工"))
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.data / "outputs").symlink_to(elsewhere, target_is_directory=True)
        with patch("alloy.runners.OllamaHttpRunner.dispatch",
                   return_value=RunnerResult("running", exit_code=0, stdout="建议")):
            self.worker.drain()
        self.assertFalse(list(elsewhere.iterdir()))
        self.assertIn("failed", [c["status"] for c in self.db.get_run(run["id"])["candidates"]])

    def test_second_executor_cannot_recover_a_live_claim(self):
        started = threading.Event()
        release = threading.Event()
        def dispatch(_, task):
            started.set()
            release.wait(5)
            return RunnerResult("running", exit_code=0)
        with patch("alloy.runners.CodexCliRunner.dispatch", dispatch):
            run = self.create(SlotSpec("codex_cli", "自动模型"), SlotSpec("handoff_pack", "人工"))
            thread = self.start()
            try:
                self.assertTrue(started.wait(3))
                Dispatcher(self.db.path).drain()
                states = {c["status"] for c in self.db.get_run(run["id"])["candidates"]}
                self.assertEqual(states, {"executing", "awaiting_handoff"})
            finally:
                release.set()
                thread.join(4)

    def test_concurrent_first_open_migrates_in_wal(self):
        from concurrent.futures import ThreadPoolExecutor

        for n in range(3):
            path = self.root / f"fresh-{n}.db"
            ready = threading.Barrier(6)
            def open_database(_):
                ready.wait(3)
                with Storage(path) as db:
                    return db.conn.execute("PRAGMA journal_mode").fetchone()[0]
            with ThreadPoolExecutor(max_workers=6) as pool:
                self.assertEqual(list(pool.map(open_database, range(6))), ["wal"] * 6)
