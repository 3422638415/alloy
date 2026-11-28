"""路由只用已揭晓观测，冷启动与在线探测分别测试。"""

import io
import json
import sqlite3
from contextlib import redirect_stdout
from unittest.mock import patch

import alloy_cli
from alloy.models import ArenaRun, CandidateSlot, LedgerEntry
from alloy.router import ModelRouter
from alloy.storage import Storage
from support import RepositoryTest


def observe(db, model, *, runner="handoff_pack", category="开发", effort=None,
            verdict="win", passed=True, ms=10000, tokens=2000, cost=None, revealed=True):
    run = ArenaRun(".", "base", "任务", "", ["true"], task_category=category, revealed=revealed)
    slot = CandidateSlot(run.id, "slot_a", runner, model, "", "", reasoning_effort=effort)
    entry = LedgerEntry(run.id, slot.id, category, runner, model, passed, 0, ms, tokens, cost, verdict)
    with db.transaction():
        db.save_run(run)
        db.save_candidate(slot)
        db.save_entry(entry)


class RouterTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.db = self.enterContext(Storage(self.data / "alloy.db"))
        self.router = ModelRouter(self.db)
        self.probe = {"handoff_pack": {"available": True}}

    def report(self, category="开发", bias="balanced"):
        return self.router.recommend(category, bias=bias, available_runners=self.probe)

    def test_cold_start_and_empty_availability(self):
        inv = {"ollama_http": {"available": True, "models": ["local", "bge-m3:latest"]}}
        out = self.router.recommend(available_runners=inv)
        self.assertTrue(out["exploration_recommended"])
        self.assertEqual([r["model_name"] for r in out["candidates"]], ["local"])
        self.assertEqual(out["recommended"]["sample_count"], 0)
        self.assertIsNone(out["challenger"])
        none = self.router.recommend(available_runners={})
        self.assertIsNone(none["recommended"])
        self.assertTrue(none["rationale"])
        with self.assertRaises(ValueError):
            self.report(bias="wrong")

    def test_blind_round_has_no_influence_and_probe_filters(self):
        observe(self.db, "可见")
        before = self.report()
        observe(self.db, "私有", revealed=False, effort="xhigh")
        self.assertEqual(self.report(), before)
        observe(self.db, "卸载", runner="ollama_http")
        self.assertEqual([r["model_name"] for r in self.report()["candidates"]], ["可见"])

    def test_hierarchy_and_fractional_results(self):
        for verdict in ["tie", "discard"]:
            observe(self.db, "甲", effort="low", verdict=verdict)
        small = self.report()["recommended"]
        self.assertEqual(small["win_rate"], .45)
        self.assertLess(small["wilson_win_low"], .25)
        for _ in range(20):
            observe(self.db, "甲", effort="high", category="评审")
        low = next(c for c in self.report()["candidates"] if c["reasoning_effort"] == "low")
        self.assertGreater(low["win_rate"], small["win_rate"])
        self.assertEqual(low["sample_count"], 2)
        self.assertTrue(self.report()["exploration_recommended"])

    def test_explicit_backend_allowlist_uses_only_revealed_models(self):
        observe(self.db, "本地模型", runner="ollama_http")
        for availability in ({"ollama_http"}, {"ollama_http":True, "codex_cli":False}):
            out = self.router.recommend(available_runners=availability)
            self.assertEqual([r["model_name"] for r in out["candidates"]], ["本地模型"])
        out = self.router.recommend(available_runners={"ollama_http":{"available":True, "models":[]}})
        self.assertIsNone(out["recommended"])

    def test_new_category_borrows_effort_history_without_counting_it_locally(self):
        for effort in ("high", "low"):
            for _ in range(8):
                observe(self.db, "同模型", effort=effort, category="历史",
                        verdict="win" if effort == "low" else "loss")
        out = self.report(category="新类别")
        self.assertEqual(out["recommended"]["reasoning_effort"], "low")
        self.assertEqual(out["recommended"]["sample_count"], 0)
        self.assertTrue(out["exploration_recommended"])

    def test_missing_telemetry_and_local_generation_catalog(self):
        observe(self.db, "本机", runner="ollama_http", ms=0, tokens=None, cost=None)
        observe(self.db, "旧名", runner="ollama_http")
        inventory = {"ollama_http":{"available":True, "models":["本机", "编码器"],
                                    "model_details":[{"name":"编码器","capabilities":["embedding"]}]}}
        result = self.router.recommend(available_runners=inventory)
        self.assertEqual(len(result["candidates"]), 1)
        row = result["recommended"]
        self.assertEqual((row["avg_duration_ms"], row["avg_tokens"], row["avg_est_cost_usd"]),
                         (None, None, None))
        self.assertEqual(row["duration_samples"], 0)
        self.assertEqual(row["token_samples"], 0)
        self.assertEqual(row["cost_samples"], 0)
        json.dumps(result, allow_nan=False)
        with self.assertRaises(sqlite3.OperationalError) as denied:
            with Storage(self.db.path, readonly=True) as view:
                view.conn.execute("DELETE FROM ledger_entries")
        self.assertIn("readonly", str(denied.exception))

    def test_one_win_and_ucb_challenger(self):
        for model, wins in [("主力", 19), ("熟手", 17), ("新人", 1)]:
            for i in range(20 if model != "新人" else 1):
                observe(self.db, model, verdict="win" if i < wins else "loss")
        out = self.report()
        self.assertEqual(out["recommended"]["model_name"], "主力")
        self.assertEqual(out["challenger"]["model_name"], "新人")
        self.assertNotEqual(out["candidates"][1], out["challenger"])
        self.assertLess(out["challenger"]["win_rate"], .8)

    def test_bias_changes_leader(self):
        for name, wins, ms, tokens, cost in [
                ("质量", 30, 600000, 90000, 4), ("均衡", 26, 5000, 600, .005),
                ("速度", 12, 5, 90000, 4), ("节省", 12, 600000, 1, 0)]:
            for i in range(30):
                observe(self.db, name, verdict="win" if i < wins else "loss",
                        passed=i < wins, ms=ms, tokens=tokens, cost=cost)
        for bias, expected in zip(("balanced","quality","speed","low_cost"), ("均衡","质量","速度","节省")):
            with self.subTest(bias=bias):
                self.assertEqual(self.report(bias=bias)["recommended"]["model_name"], expected)

    def test_probe_failure_and_cli_readonly(self):
        with patch("alloy.runners.probe_local_runners", side_effect=OSError("离线")):
            observe(self.db, "桌面")
            self.assertEqual(self.router.recommend()["recommended"]["model_name"], "桌面")
            for path in (self.root / "不存在", self.data):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(alloy_cli.main(["--data-dir", str(path), "ledger", "recommend",
                                                     "--category", "开发", "--bias", "quality"]), 0)
                self.assertEqual(json.loads(output.getvalue())["bias"], "quality")
            self.assertFalse((self.root / "不存在").exists())
