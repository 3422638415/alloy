import io
import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import alloy_cli
from alloy import process, runners
from alloy.models import ArenaRun, CandidateSlot, Section, SlicePack, SliceRequest
from alloy.runners.base import RunnerTask

ROOT = Path(__file__).resolve().parents[1]


def reply(*objects):
    return io.BytesIO(b"".join(json.dumps(obj).encode() + b"\n" for obj in objects))


def task(runner_type, model):
    run = ArenaRun("/repo", "012345", "加法", "修复加法", ["python3", "-m", "unittest"])
    slot = CandidateSlot(run.id, "slot_a", runner_type, model, "alloy/test", "/worktree")
    pack = SlicePack(
        query=SliceRequest("/repo", []), sections=[Section("target", "calc.py", "return a - b")],
        full_repo_chars=400, sliced_chars=80, full_repo_tokens=100, sliced_tokens=20,
        saving_ratio=0.8, truncated=False, warnings=[],
    )
    return RunnerTask(run, slot, pack, Path("/data"), [])


class ProcessInputTests(unittest.TestCase):
    def test_stdin_and_each_output_limit(self):
        with patch.dict(os.environ, {"ALLOY_TEST_TOKEN": "fixture-secret"}):
            result = process.run(
                [sys.executable, "-c",
                 "import os,sys; print(sys.stdin.read()); print('x'*32,file=sys.stderr); "
                 "assert os.getenv('ALLOY_TEST_TOKEN') is None"],
                ROOT, timeout=2, limit=8, separate_stderr=True, input_data=b"abcdefghi",
            )
        self.assertEqual((result.code, result.data, result.stderr), (0, b"abcdefgh", b"x" * 8))
        self.assertTrue(result.truncated)

    def test_timeout_kills_group_and_keeps_partial_output(self):
        with patch("alloy.process.os.killpg", wraps=os.killpg) as kill_group:
            result = process.run(
                [sys.executable, "-c", "import time; print('started', flush=True); time.sleep(20)"],
                ROOT, timeout=0.5, limit=64, input_data=b"prompt",
            )
        kill_group.assert_called_once()
        self.assertEqual(kill_group.call_args.args[1], signal.SIGKILL)
        self.assertEqual(result.code, 124)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.data, b"started\n")


class CodexTests(unittest.TestCase):
    def runner(self, **options):
        return runners.RUNNERS["codex_cli"](**options)

    def test_exec_dispatch_uses_worktree_model_and_stdin(self):
        runner = self.runner(timeout=7, output_limit=32, reasoning_effort="high")
        with patch("alloy.runners.codex_cli.find_codex_executable", return_value=Path("/bin/codex")), \
             patch("alloy.runners.codex_cli.run",
                   return_value=process.Output(0, b"updated", 123, True, False, b"info")) as launch:
            result = runner.dispatch(task("codex_cli", "gpt-6.2-sol"))

        argv, cwd = launch.call_args.args
        options = launch.call_args.kwargs
        self.assertEqual(cwd, Path("/worktree"))
        self.assertEqual(argv[:4], ["/bin/codex", "-a", "never", "exec"])
        self.assertIn('model="gpt-6.2-sol"', argv)
        self.assertIn('model_reasoning_effort="high"', argv)
        self.assertIn("workspace-write", argv)
        self.assertEqual(argv[-1], "-")
        self.assertNotIn("修复加法", argv)
        self.assertEqual((options["timeout"], options["limit"], options["separate_stderr"]), (7, 32, True))
        self.assertIn("修复加法", options["input_data"].decode())
        self.assertIn("return a - b", options["input_data"].decode())
        self.assertEqual((result.status, result.exit_code, result.duration_ms), ("running", 0, 123))
        self.assertEqual((result.stdout, result.stderr, result.truncated), ("updated", "info", True))
        self.assertIsNone(result.input_tokens)

    def test_review_defaults_to_uncommitted_and_supports_custom_stdin(self):
        with patch("alloy.runners.codex_cli.find_codex_executable", return_value=Path("/bin/codex")), \
             patch("alloy.runners.codex_cli.run",
                   return_value=process.Output(0, b"reviewed", 25, False, False, b"")) as launch:
            runner = self.runner()
            default = runner.review(ROOT)
            custom = runner.review(ROOT, prompt="检查边界", model="gpt-6.2-astra", reasoning_effort="medium")
        first, second = launch.call_args_list
        self.assertEqual(first.args[0][-1], "--uncommitted")
        self.assertIsNone(first.kwargs["input_data"])
        self.assertEqual(first.kwargs["timeout"], 300)
        self.assertIn('sandbox_mode="read-only"', first.args[0])
        self.assertEqual(second.args[0][:4], ["/bin/codex", "-a", "never", "review"])
        self.assertEqual(second.args[0][-1], "-")
        self.assertIn('model="gpt-6.2-astra"', second.args[0])
        self.assertIn('model_reasoning_effort="medium"', second.args[0])
        self.assertEqual(second.kwargs["input_data"], "检查边界".encode())
        self.assertEqual(default.exit_code, 0)
        self.assertEqual(custom.stdout, "reviewed")

    def test_exec_reports_timeout_and_nonzero_exit(self):
        for output in (
            process.Output(124, b"partial", 200, False, True, b""),
            process.Output(17, b"", 100, False, False, b"failure"),
        ):
            with self.subTest(code=output.code), \
                 patch("alloy.runners.codex_cli.find_codex_executable", return_value=Path("/bin/codex")), \
                 patch("alloy.runners.codex_cli.run", return_value=output):
                result = self.runner().exec("work", ROOT)
                self.assertEqual(result.status, "created")
                self.assertEqual(result.exit_code, output.code)
                self.assertEqual(result.timed_out, output.timed_out)
                self.assertEqual(result.stdout, output.data.decode())
                self.assertEqual(result.stderr, output.stderr.decode())
                self.assertTrue(result.notes)

    def test_missing_codex_skips_process(self):
        with patch("alloy.runners.codex_cli.shutil.which", return_value=None), \
             patch("alloy.runners.codex_cli.CODEX_APP_BIN", Path("/missing/codex")), \
             patch("alloy.runners.codex_cli.run") as launch:
            runner = self.runner()
            result = runner.exec("work", ROOT)
            health = runner.probe()
        launch.assert_not_called()
        self.assertEqual(result.exit_code, 127)
        self.assertIn("codex", result.notes)
        self.assertFalse(health["available"])

    def test_spawn_error_uses_fixed_diagnostic(self):
        with patch("alloy.runners.codex_cli.find_codex_executable", return_value=Path("/bin/codex")), \
             patch("alloy.runners.codex_cli.run", side_effect=OSError("fixture-secret")):
            result = self.runner().exec("work", ROOT)
        self.assertEqual(result.exit_code, 127)
        self.assertNotIn("fixture-secret", repr(result))

    def test_probe_mac_app_fallback_runs_version_with_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory) / "codex"
            exe.touch(mode=0o700)
            with patch("alloy.runners.codex_cli.shutil.which", return_value=None), \
                 patch("alloy.runners.codex_cli.CODEX_APP_BIN", exe), \
                 patch("alloy.runners.codex_cli.run",
                       return_value=process.Output(0, b"codex-cli 1.2.3\n", 7, False, False, b"")) as launch:
                health = self.runner().probe()
        self.assertTrue(health["available"])
        self.assertEqual(health["executable"], str(exe))
        self.assertEqual(health["version"], "codex-cli 1.2.3")
        self.assertEqual(launch.call_args.args[0], [str(exe), "--version"])
        self.assertLessEqual(launch.call_args.kwargs["timeout"], 5)
        self.assertLessEqual(launch.call_args.kwargs["limit"], 4096)

    def test_unusable_executable_is_reported_as_unavailable(self):
        with patch("alloy.runners.codex_cli.find_codex_executable", return_value=Path("/bin/codex")), \
             patch("alloy.runners.codex_cli.run",
                   return_value=process.Output(124, b"", 2500, False, True, b"fixture-secret")):
            health = self.runner().probe()
        self.assertFalse(health["available"])
        self.assertNotIn("fixture-secret", repr(health))


class OllamaTests(unittest.TestCase):
    def setUp(self):
        build = patch("alloy.runners.ollama_http.urllib.request.build_opener")
        self.opener = self.enterContext(build).return_value

    def runner(self, **options):
        return runners.RUNNERS["ollama_http"](**options)

    def test_generate_dispatch_uses_model_prompt_and_reports_usage(self):
        self.opener.open.return_value = reply({
            "response": "return a + b", "done": True, "prompt_eval_count": 18,
            "eval_count": 7, "total_duration": 125_600_000,
        })
        result = self.runner(timeout=9).dispatch(task("ollama_http", "qwen3.5:9b"))
        request = self.opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/generate")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(self.opener.open.call_args.kwargs["timeout"], 9)
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "qwen3.5:9b")
        self.assertFalse(payload["stream"])
        self.assertIn("修复加法", payload["prompt"])
        self.assertIn("return a - b", payload["prompt"])
        self.assertEqual((result.status, result.exit_code, result.stdout), ("running", 0, "return a + b"))
        self.assertEqual((result.input_tokens, result.output_tokens, result.duration_ms), (18, 7, 126))
        self.assertIsNone(result.est_cost_usd)
        self.assertIs(payload["think"], False)
        self.assertEqual(payload["options"], {"num_predict": 1536, "num_ctx": 8192})

    def test_dispatch_bounds_thinking_and_output_by_reasoning_effort(self):
        cases = (
            (None, False, 1536, 8192),
            ("low", False, 1536, 8192),
            ("medium", True, 2560, 12288),
            ("high", True, 4096, 16384),
        )
        for effort, expected_think, expected_predict, expected_ctx in cases:
            with self.subTest(effort=effort):
                self.opener.open.return_value = reply({
                    "response": "ok", "done": True, "prompt_eval_count": 5,
                    "eval_count": 2, "total_duration": 10_000_000,
                })
                sample = task("ollama_http", "qwen3.5:9b")
                sample.candidate.reasoning_effort = effort
                result = self.runner().dispatch(sample)
                self.assertEqual(result.exit_code, 0)
                payload = json.loads(self.opener.open.call_args.args[0].data)
                self.assertIs(payload["think"], expected_think)
                self.assertEqual(payload["options"], {"num_predict": expected_predict, "num_ctx": expected_ctx})

    def test_stream_reads_chunks_and_final_metrics(self):
        response = reply({"response": "修", "done": False}, {"response": "复！", "done": False},
                         {"response": "", "done": True, "prompt_eval_count": 0, "eval_count": 2,
                          "total_duration": 9_000_000})
        self.opener.open.return_value = response
        chunks = []
        result = self.runner(output_limit=6).generate("fix", "test", stream=True, on_chunk=chunks.append)
        self.assertTrue(json.loads(self.opener.open.call_args.args[0].data)["stream"])
        self.assertEqual(chunks, ["修", "复"])
        self.assertEqual(result.stdout, "修复")
        self.assertTrue(result.truncated)
        self.assertTrue(response.closed)
        self.assertEqual((result.input_tokens, result.output_tokens, result.duration_ms), (0, 2, 9))

    def test_offline_probe_and_generate_return_sanitized_diagnostics(self):
        self.opener.open.side_effect = URLError(ConnectionRefusedError("fixture-secret"))
        runner = self.runner()
        health = runner.probe()
        result = runner.generate("fix", "test")
        self.assertFalse(health["available"])
        self.assertEqual(health["models"], [])
        self.assertEqual((result.status, result.exit_code), ("created", 1))
        self.assertIn("未连接", result.notes)
        self.assertNotIn("fixture-secret", repr((health, result)))

    def test_ollama_timeout_is_reported(self):
        for failure in (TimeoutError("fixture-secret"), URLError(TimeoutError("fixture-secret"))):
            with self.subTest(failure=type(failure)):
                self.opener.open.side_effect = failure
                result = self.runner().generate("fix", "test", stream=True)
                self.assertEqual(result.exit_code, 124)
                self.assertTrue(result.timed_out)
                self.assertNotIn("fixture-secret", repr(result))

    def test_probe_lists_models_and_preserves_health_fields(self):
        self.opener.open.return_value = reply({"models": [
            {"name": "qwen3.5:9b", "details": {"parameter_size": "9B"}},
            {"model": "bge-m3:latest"}, {}, None,
        ]})
        result = self.runner().probe()
        request = self.opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/tags")
        self.assertEqual(self.opener.open.call_args.kwargs["timeout"], 1.5)
        self.assertTrue(result["available"])
        self.assertEqual(result["models"], ["qwen3.5:9b", "bge-m3:latest"])
        self.assertTrue(result["has_bge"] and result["has_qwen"])
        self.assertEqual(result["model_details"][0]["parameter_size"], "9B")

    def test_truncated_stream_or_protocol_error_is_a_failure(self):
        for response in (reply({"response": "partial", "done": False}),
                         reply({"error": "fixture-secret"}), io.BytesIO(b"{broken\n")):
            with self.subTest(response=response.getvalue()):
                self.opener.open.return_value = response
                result = self.runner().generate("fix", "test", stream=True)
                self.assertEqual(result.exit_code, 1)
                self.assertEqual(result.stderr, "")
                self.assertNotIn("fixture-secret", result.notes)

    def test_http_error_closes_body_and_keeps_raw_error_private(self):
        body = io.BytesIO(b"fixture-secret")
        self.opener.open.side_effect = HTTPError("http://local", 404, "fixture-secret", {}, body)
        result = self.runner().generate("fix", "test")
        self.assertIn("HTTP 404", result.notes)
        self.assertNotIn("fixture-secret", result.notes)
        self.assertTrue(body.closed)


class RegistryTests(unittest.TestCase):
    def test_registry_exposes_all_runner_types_and_probes_automated_backends(self):
        self.assertEqual(set(runners.RUNNERS), {"codex_cli", "ollama_http", "handoff_pack"})
        with patch("alloy.runners.CodexCliRunner.probe", return_value={"available": True}), \
             patch("alloy.runners.OllamaHttpRunner.probe", return_value={"available": False}):
            self.assertEqual(runners.probe_local_runners(), {
                "codex_cli": {"available": True}, "ollama_http": {"available": False},
            })

    def test_cli_health_is_read_only(self):
        probe = {"codex_cli": {"available": True}, "ollama_http": {"available": False}}
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "new-data"
            with patch("alloy_cli.runners.probe_local_runners", return_value=probe), \
                 patch("sys.stdout", new_callable=io.StringIO) as stdout:
                code = alloy_cli.main(["--data-dir", str(data_dir), "health"])
            self.assertFalse(data_dir.exists())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue()), probe)


if __name__ == "__main__":
    unittest.main()
