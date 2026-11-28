import json
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import quote
import urllib.request

from alloy.server import WEB_DIR, create_server, validate_loopback_host
from support import CLI, RepositoryTest


class ServerIntegrationTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.write(
            "calc.py",
            'def add(a: int, b: int) -> int:\n    """加法函数"""\n    return a - b\n',
        )
        self.write(
            "caller.py",
            "from calc import add\n\ndef compute() -> int:\n    return add(2, 3)\n",
        )
        self.write(
            "tests/test_calc.py",
            "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        )
        self.commit("初始化计算模块")

        self.httpd = create_server(
            host="127.0.0.1",
            port=0,
            data_dir=self.data,
            web_dir=WEB_DIR,
        )
        host, port = self.httpd.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def request(self, method: str, path: str, body: dict | bytes | None = None, headers: dict | None = None):
        req_headers = dict(headers or {})
        raw_body = None
        if isinstance(body, dict):
            raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
        elif isinstance(body, bytes):
            raw_body = body
        req = urllib.request.Request(f"{self.base_url}{path}", data=raw_body, headers=req_headers, method=method)
        try:
            with self.opener.open(req, timeout=15) as resp:
                ctype = resp.headers.get("Content-Type", "")
                payload = resp.read()
                parsed = json.loads(payload.decode("utf-8")) if "application/json" in ctype else payload.decode("utf-8")
                return resp.status, parsed, dict(resp.headers)
        except HTTPError as err:
            with err:
                ctype = err.headers.get("Content-Type", "")
                payload = err.read()
                parsed = json.loads(payload.decode("utf-8")) if "application/json" in ctype else payload.decode("utf-8")
                return err.code, parsed, dict(err.headers)

    def test_loopback_host_security_enforcement(self):
        self.assertEqual(validate_loopback_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(validate_loopback_host("localhost"), "127.0.0.1")
        for forbidden in ("0.0.0.0", "::", "192.168.1.10", "10.0.0.1", "example.com", ""):
            with self.subTest(host=forbidden), self.assertRaises(ValueError):
                create_server(host=forbidden, port=0, data_dir=self.data)

        code, out = self.command(
            [sys.executable, str(CLI), "--data-dir", str(self.data), "serve", "--host", "0.0.0.0", "--port", "0"],
            check=False,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("安全限制", out)

    def test_health_static_offline_purity_and_traversal_defense(self):
        codex = {
            "available": True, "executable": "/mock/codex", "version": "codex-cli 0.171.0",
            "models": ["gpt-6.2-sol", "gpt-6.2-astra"], "detail": "codex-cli 0.171.0",
        }
        ollama = {
            "available": True, "endpoint": "http://127.0.0.1:11434",
            "models": ["qwen3.5:9b", "bge-m3:latest"], "model_details": [],
            "has_qwen": True, "has_bge": True, "detail": "在线（2 个本地模型）",
        }
        handoff = {
            "available": True, "mode": "zero_key_worktree",
            "handoff_dir": str((self.data / "handoffs").resolve()),
            "models": ["Gemini 4 Carbon"], "detail": "零 Key 桌面交接就绪",
        }
        with patch("alloy.runners.probe_local_runners", return_value={
            "codex_cli": codex, "ollama_http": ollama,
        }) as probe:
            status, health, _ = self.request("GET", "/api/health")
            self.assertEqual(status, 200)
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["host"], "127.0.0.1")
            self.assertEqual(health["runners"], {
                "codex_cli": codex, "ollama_http": ollama, "handoff_pack": handoff,
            })
            probe.assert_called_once_with()

            offline = {
                **ollama, "available": False, "models": [], "has_qwen": False,
                "has_bge": False, "detail": "未连接到本机 Ollama，请确认服务已启动",
            }
            probe.return_value = {"codex_cli": codex, "ollama_http": offline}
            probe.reset_mock()
            status, health, _ = self.request("GET", "/api/health?refresh=1")
            self.assertEqual(status, 200)
            self.assertEqual(health["runners"], {
                "codex_cli": codex, "ollama_http": offline, "handoff_pack": handoff,
            })
            probe.assert_called_once_with()

        for asset, expected_mime in (
            ("/", "text/html"),
            ("/styles.css", "text/css"),
            ("/app.js", "application/javascript"),
            ("/modules/diff.js", "application/javascript"),
        ):
            code, content, hdrs = self.request("GET", asset)
            self.assertEqual(code, 200, asset)
            self.assertIn(expected_mime, hdrs.get("Content-Type", ""))
            if asset in ("/", "/styles.css"):
                # 确保零外网 CDN 阻塞依赖（仅允许 w3.org 的内联 SVG namespace 常量）
                cleaned = content.replace("http://www.w3.org/2000/svg", "")
                self.assertNotIn("https://", cleaned)
                self.assertNotIn("http://", cleaned)

        for attack in ("/../alloy_cli.py", "/%2e%2e/README.md", "/.gitignore", "/nonexistent.js"):
            code, body, _ = self.request("GET", attack)
            self.assertEqual(code, 404, attack)
            self.assertEqual(body["error"]["code"], "not_found")

    def test_validation_and_error_json_contract(self):
        code, body, _ = self.request("POST", "/api/health", {})
        self.assertEqual(code, 405)
        self.assertEqual(body["error"]["code"], "method_not_allowed")

        code, body, _ = self.request("GET", "/api/does_not_exist")
        self.assertEqual(code, 404)
        self.assertEqual(body["error"]["code"], "not_found")

        code, body, _ = self.request("POST", "/api/slice", b"{bad json", {"Content-Type": "application/json"})
        self.assertEqual(code, 400)
        self.assertEqual(body["error"]["code"], "bad_request")

        code, body, _ = self.request("POST", "/api/slice", {"repo_path": str(self.repo), "targets": []})
        self.assertEqual(code, 400)

        oversized = b"x" * (1024 * 1024 + 16)
        code, body, _ = self.request("POST", "/api/slice", oversized, {"Content-Type": "application/json"})
        self.assertEqual(code, 413)
        self.assertEqual(body["error"]["code"], "payload_too_large")

    def test_repo_inspect_and_slice_lifecycle(self):
        code, inspected, _ = self.request("GET", f"/api/repo/inspect?repo={self.repo}")
        self.assertEqual(code, 200)
        self.assertEqual(inspected["repo_path"], str(self.repo))
        file_paths = [f["path"] for f in inspected["files"]]
        self.assertIn("calc.py", file_paths)

        code, created, _ = self.request(
            "POST",
            "/api/slice",
            {
                "repo_path": str(self.repo),
                "targets": ["calc.py:add"],
                "token_budget": 4000,
                "max_chars": 16000,
            },
        )
        self.assertEqual(code, 201)
        self.assertIn("def add", created["markdown"])
        self.assertTrue(any(f["path"] == "calc.py" for f in created["files"]))

        code, listed, _ = self.request("GET", "/api/slices")
        self.assertEqual(code, 200)
        self.assertEqual(len(listed["slices"]), 1)
        self.assertEqual(listed["slices"][0]["id"], created["id"])

        code, loaded, _ = self.request("GET", f"/api/slices/{created['id']}")
        self.assertEqual(code, 200)
        self.assertEqual(loaded["markdown"], created["markdown"])

    def test_blind_arena_redaction_reveal_patch_ledger_and_cleanup(self):
        secret_models = ["SecretModel-Carbon", "SecretModel-Sol"]
        code, run, _ = self.request(
            "POST",
            "/api/arena/runs",
            {
                "repo_path": str(self.repo),
                "targets": ["calc.py:add"],
                "title": "修复加法逻辑",
                "prompt": "使 add(2, 3) 返回 5",
                "category": "修复",
                "test_cmd": 'python3 -c "from calc import add; assert add(2, 3) == 5"',
                "models": secret_models,
            },
        )
        self.assertEqual(code, 201)
        run_id = run["id"]
        self.assertFalse(run["revealed"])

        # 未揭晓阶段：创建返回、列表、详情均不得泄漏真实模型名或 runner_type
        _, runs_list, _ = self.request("GET", "/api/arena/runs")
        _, run_detail, _ = self.request("GET", f"/api/arena/runs/{run_id}")
        for snapshot in (run, runs_list, run_detail):
            serialized = json.dumps(snapshot, ensure_ascii=False)
            for forbidden in (*secret_models, "handoff_pack", "model_name", "runner_type"):
                self.assertNotIn(forbidden, serialized)

        # 未回收完成前禁止提前裁决或导出补丁
        code, _, _ = self.request("POST", f"/api/arena/runs/{run_id}/decide", {"winner": "slot_a"})
        self.assertEqual(code, 409)
        code, _, _ = self.request("GET", f"/api/arena/runs/{run_id}/patch")
        self.assertEqual(code, 409)

        # 修改两个隔离 Worktree（故意在代码中混入真实模型名以验证测试输出与 Diff 脱敏）
        candidates = {c["slot_label"]: c for c in run_detail["candidates"]}
        self.assertTrue(Path(candidates["slot_a"]["pack_path"]).is_file())
        wt_a = Path(candidates["slot_a"]["worktree_path"])
        wt_b = Path(candidates["slot_b"]["worktree_path"])
        (wt_a / "calc.py").write_text(
            "def add(a: int, b: int) -> int:\n    # SecretModel-Carbon handoff_pack\n    return a + b\n",
            encoding="utf-8",
        )
        (wt_b / "calc.py").write_text(
            "def add(a: int, b: int) -> int:\n    print('SecretModel-Sol')\n    return a * b\n",
            encoding="utf-8",
        )

        code_a, col_a, _ = self.request("POST", f"/api/arena/runs/{run_id}/candidates/slot_a/collect")
        code_b, col_b, _ = self.request("POST", f"/api/arena/runs/{run_id}/candidates/slot_b/collect")
        self.assertEqual(code_a, 200)
        self.assertEqual(code_b, 200)
        self.assertEqual(col_a["test_exit_code"], 0)
        self.assertNotEqual(col_b["test_exit_code"], 0)
        self.assertEqual(col_b["run_status"], "evaluated")

        for col in (col_a, col_b):
            dumped = json.dumps(col, ensure_ascii=False)
            for forbidden in (*secret_models, "handoff_pack", "model_name"):
                self.assertNotIn(forbidden, dumped)

        # 提交盲选胜者 -> 揭晓真实模型、写入账本、导出补丁
        code, decided, _ = self.request("POST", f"/api/arena/runs/{run_id}/decide", {"winner": "slot_a"})
        self.assertEqual(code, 200)
        self.assertTrue(decided["revealed"])
        self.assertEqual(decided["winner_slot"], "slot_a")
        self.assertEqual({c["model_name"] for c in decided["candidates"]}, set(secret_models))
        self.assertTrue(Path(decided["patch_path"]).is_file())

        # 下载胜者补丁并校验可无损 git apply --check
        code, patch_text, patch_hdrs = self.request("GET", f"/api/arena/runs/{run_id}/patch")
        self.assertEqual(code, 200)
        self.assertIn("text/x-diff", patch_hdrs.get("Content-Type", ""))
        self.assertIn("+    return a + b", patch_text)
        self.git("apply", "--check", decided["patch_path"])

        # 验证效能账本聚合与按类别筛选
        code, ledger_all, _ = self.request("GET", "/api/ledger/summary")
        self.assertEqual(code, 200)
        self.assertEqual(ledger_all["totals"]["entries"], 2)
        self.assertEqual(ledger_all["totals"]["models"], 2)
        self.assertEqual(ledger_all["categories"], ["修复"])
        self.assertEqual(len(ledger_all["by_model"]), 2)

        code, ledger_empty, _ = self.request("GET", f"/api/ledger/summary?category={quote('不存在的类别')}")
        self.assertEqual(code, 200)
        self.assertEqual(ledger_empty["summary"], [])
        self.assertEqual(ledger_empty["categories"], ["修复"])

        # 安全清理临时 Worktree 与分支
        code, cleaned, _ = self.request("POST", f"/api/arena/runs/{run_id}/cleanup")
        self.assertEqual(code, 200)
        self.assertEqual(cleaned["status"], "cleaned")
        self.assertFalse(wt_a.exists())
        self.assertFalse(wt_b.exists())
        self.assertEqual(self.git("branch", "--list", "alloy/*"), "")

    def test_cli_serve_graceful_sigint_shutdown(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            free_port = sock.getsockname()[1]

        proc = subprocess.Popen(
            [sys.executable, str(CLI), "--data-dir", str(self.data), "serve", "--port", str(free_port)],
            cwd=self.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.monotonic() + 8.0
            ready = False
            while time.monotonic() < deadline:
                try:
                    req = urllib.request.Request(f"http://127.0.0.1:{free_port}/api/health")
                    with self.opener.open(req, timeout=1.0) as resp:
                        if resp.status == 200:
                            ready = True
                            break
                except Exception:
                    time.sleep(0.1)
            self.assertTrue(ready, "CLI serve 未在预期时间内就绪")
            proc.send_signal(signal.SIGINT)
            out, _ = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, out)
            self.assertIn("已安全关闭", out)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)

    def test_slot_specs_poll_and_server_shutdown_cancels_its_run(self):
        from alloy.dispatcher import Dispatcher
        from alloy.runners.base import RunnerResult
        from alloy.storage import Storage

        started = threading.Event()
        def slow(_, task):
            started.set()
            task.cancel_event.wait(8)
            return RunnerResult("running", exit_code=0)
        payload = {"repo_path": str(self.repo), "targets": ["calc.py"], "title": "模型甲对比",
                   "prompt": "Codex CLI medium", "test_cmd": ["true"],
                   "slot_specs": [{"runner_type":"codex_cli", "model_name":"模型甲", "reasoning_effort":"medium"},
                                  {"runner_type":"handoff_pack", "model_name":"模型乙"}]}
        with patch("alloy.arena.start_worker"), patch("alloy.runners.CodexCliRunner.dispatch", slow):
            code, result, _ = self.request("POST", "/api/arena/runs", payload)
            self.assertEqual(code, 201)
            rid = result["id"]
            dispatcher = Dispatcher(self.data/"alloy.db")
            worker = threading.Thread(target=dispatcher.drain)
            worker.start()
            try:
                self.assertTrue(started.wait(4))
                code, result, _ = self.request("GET", f"/api/arena/runs/{rid}")
                self.assertEqual(code, 200)
                text = json.dumps(result, ensure_ascii=False).lower()
                for identity in ("runner_type","model_name","reasoning_effort","模型甲","模型乙","codex","medium"):
                    self.assertNotIn(identity, text)
                self.httpd.shutdown()
                self.httpd.server_close()
                worker.join(2)
                self.assertFalse(worker.is_alive())
                with Storage(self.data/"alloy.db") as db:
                    self.assertEqual({c["status"] for c in db.get_run(rid)["candidates"]},
                                     {"failed","awaiting_handoff"})
            finally:
                dispatcher.stop()
                worker.join(4)

    def test_dns_rebinding_csrf_and_input_hardening(self):
        # DNS Rebinding 防御：伪造非回环 Host 头在读/写接口均被拦截
        code, body, _ = self.request("GET", "/api/health", headers={"Host": "evil.attacker.tld:8788"})
        self.assertEqual(code, 403)
        self.assertEqual(body["error"]["code"], "invalid_host")

        # 跨站 CSRF 防御：即使使用传统 models 参数或空体 collect，跨站 Origin / Sec-Fetch-Site 均被拒绝
        for bad_hdr in (
            {"Origin": "https://evil.example"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            code, body, _ = self.request(
                "POST",
                "/api/arena/runs",
                {
                    "repo_path": str(self.repo),
                    "targets": ["calc.py"],
                    "title": "跨站伪造",
                    "prompt": "测试",
                    "test_cmd": ["true"],
                    "models": ["甲", "乙"],
                },
                headers=bad_hdr,
            )
            self.assertEqual(code, 403, bad_hdr)
            self.assertEqual(body["error"]["code"], "invalid_origin")

        # 控制字符模型名、未知字段与越界绝对路径均被安全拦截且不泄漏内部敏感细节
        for bad_specs in (
            [{"runner_type": "codex_cli", "model_name": "gpt-6.2-sol\ninjected"},
             {"runner_type": "handoff_pack", "model_name": "Carbon"}],
            [{"runner_type": "codex_cli", "model_name": "gpt-6.2-sol", "extra": 1},
             {"runner_type": "handoff_pack", "model_name": "Carbon"}],
            [{"runner_type": "codex_cli", "model_name": "gpt-6.2-sol", "reasoning_effort": "ultra"},
             {"runner_type": "handoff_pack", "model_name": "Carbon"}],
        ):
            code, body, _ = self.request(
                "POST",
                "/api/arena/runs",
                {
                    "repo_path": str(self.repo),
                    "targets": ["calc.py"],
                    "title": "参数硬化",
                    "prompt": "校验",
                    "test_cmd": ["true"],
                    "slot_specs": bad_specs,
                },
            )
            self.assertEqual(code, 400)
            self.assertNotIn("injected", json.dumps(body))

        code, body, _ = self.request(
            "POST",
            "/api/arena/runs",
            {
                "repo_path": str(self.repo),
                "targets": ["/etc/passwd"],
                "title": "越界目标",
                "prompt": "校验",
                "test_cmd": ["true"],
                "models": ["甲", "乙"],
            },
        )
        self.assertEqual(code, 400)
        self.assertIn("目标超出仓库", body["error"]["message"])

    def test_artifact_endpoint_redacts_before_reveal_and_cancel_endpoint(self):
        from alloy.dispatcher import Dispatcher
        from alloy.runners.base import RunnerResult

        def fake_codex(_, task):
            (Path(task.candidate.worktree_path) / "calc.py").write_text(
                "def add(a: int, b: int) -> int:\n    return a + b\n",
                encoding="utf-8",
            )
            return RunnerResult("running", exit_code=0, duration_ms=42, stdout="Codex gpt-6.2-sol internal log")

        def fake_ollama(_, task):
            return RunnerResult(
                "running",
                exit_code=0,
                duration_ms=85,
                input_tokens=24,
                output_tokens=16,
                stdout="我是 Qwen (qwen3.5:9b)，通过 Ollama 建议将 a - b 改为 a + b。",
            )

        payload = {
            "repo_path": str(self.repo),
            "targets": ["calc.py:add"],
            "title": "混合自动与本地建议盲评",
            "prompt": "修复 add 返回值",
            "test_cmd": 'python3 -c "from calc import add; assert add(2, 3) == 5"',
            "slot_specs": [
                {"runner_type": "codex_cli", "model_name": "gpt-6.2-sol", "reasoning_effort": "high"},
                {"runner_type": "ollama_http", "model_name": "qwen3.5:9b"},
            ],
        }
        with patch("alloy.arena.start_worker"), \
             patch("alloy.runners.CodexCliRunner.dispatch", fake_codex), \
             patch("alloy.runners.OllamaHttpRunner.dispatch", fake_ollama):
            code, created, _ = self.request("POST", "/api/arena/runs", payload)
            self.assertEqual(code, 201)
            rid = created["id"]
            Dispatcher(self.data / "alloy.db").drain()

        code, status_view, _ = self.request("GET", f"/api/arena/runs/{rid}/status")
        self.assertEqual(code, 200)
        self.assertEqual(status_view["status"], "awaiting_handoff")

        ollama_cand = next(c for c in status_view["candidates"] if c["has_artifact"])
        codex_cand = next(c for c in status_view["candidates"] if not c["has_artifact"])

        # 未揭晓前读取 Ollama 建议产物：保留修改建议正文，但强制遮盖 Qwen / qwen3.5:9b / Ollama 身份词
        code, art_blind, _ = self.request("GET", f"/api/arena/runs/{rid}/candidates/{ollama_cand['slot_label']}/artifact")
        self.assertEqual(code, 200)
        self.assertTrue(art_blind["has_artifact"])
        self.assertIn("a + b", art_blind["artifact_markdown"])
        for secret in ("qwen", "ollama", "gpt-6.2-sol", "codex", "model_name", "runner_type", "runner_stdout"):
            self.assertNotIn(secret, json.dumps(art_blind, ensure_ascii=False).lower())

        # 未揭晓前读取 Codex 槽位产物接口：绝不暴露内部 runner_stdout
        code, codex_blind, _ = self.request("GET", f"/api/arena/runs/{rid}/candidates/{codex_cand['slot_label']}/artifact")
        self.assertEqual(code, 200)
        self.assertNotIn("internal log", json.dumps(codex_blind, ensure_ascii=False))

        # 回收待人工确认的 Ollama 槽位后裁决揭晓，再验证揭晓后完整日志可读
        self.request("POST", f"/api/arena/runs/{rid}/candidates/{ollama_cand['slot_label']}/collect")
        code, decided, _ = self.request("POST", f"/api/arena/runs/{rid}/decide", {"winner": codex_cand["slot_label"]})
        self.assertEqual(code, 200)
        self.assertTrue(decided["revealed"])

        code, codex_rev, _ = self.request("GET", f"/api/arena/runs/{rid}/candidates/{codex_cand['slot_label']}/artifact")
        self.assertEqual(code, 200)
        self.assertEqual(codex_rev["model_name"], "gpt-6.2-sol")
        self.assertEqual(codex_rev["reasoning_effort"], "high")
        self.assertIn("internal log", codex_rev["runner_stdout"])

        # 验证 /cancel 接口与符号链接重定向拦截
        with patch("alloy.arena.start_worker"):
            _, run2, _ = self.request("POST", "/api/arena/runs", payload)
        code, cancelled, _ = self.request("POST", f"/api/arena/runs/{run2['id']}/cancel")
        self.assertEqual(code, 200)
        self.assertEqual(cancelled["status"], "failed")

        self.request("POST", f"/api/arena/runs/{rid}/cleanup")
        self.request("POST", f"/api/arena/runs/{run2['id']}/cleanup")

