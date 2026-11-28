"""离线边界与故障注入回归，所有数据库、仓库和子进程均为测试临时资源。"""

import io
import json
import math
import struct
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from alloy.dispatcher import Dispatcher
from alloy.embeddings import decode_vector, embed_texts, l2_normalize
from alloy.lang_slicers import MultiLangSource
from alloy.memory import MemoryStore, has_prompt_injection
from alloy.models import SliceRequest
from alloy.pipeline import Pipeline
from alloy.pipeline_models import template
from alloy.process import Cancellation
from alloy.router import ModelRouter
from alloy.runners.ollama_http import OllamaHttpRunner
from alloy.slicer import build_slice
from alloy.storage import Storage
from alloy.worktree import _inspect_patch
from support import CLI, RepositoryTest
from test_router import observe


class ChaosAuditTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.db = self.enterContext(Storage(self.data / "alloy.db"))
        self.pipe = Pipeline(self.db)
        self.enterContext(patch("alloy.pipeline.start_worker"))
        self.model = self.enterContext(patch("alloy.pipeline.OllamaHttpRunner.generate_bounded",
                                             side_effect=AssertionError("测试禁止真实模型调用")))

    def create(self, *, manual=False):
        spec = template()
        if manual:
            spec["nodes"][1]["runner_type"] = "handoff_pack"
        return self.pipe.create(self.repo, ["main.py"], "测试", ["true"], spec)["id"]

    def test_transport_vectors_and_float32_cache(self):
        client = OllamaHttpRunner()
        for vec in ([math.nan], [math.inf], [0., 0.], [1.] * 16385):
            with self.subTest(dim=len(vec), first=vec[0]), patch.object(
                    client.opener, "open", return_value=io.BytesIO(json.dumps({"embeddings":[vec]}).encode())):
                self.assertIsNone(client.embed(["测试"]))
        for value in (math.nan, math.inf, 0., 4.):
            with self.assertRaises(ValueError):
                decode_vector(1, struct.pack("<f", value))
        self.assertAlmostEqual(math.hypot(*l2_normalize([1e308, 1e308])), 1.)

    def test_cache_dimension_change_falls_back_atomically(self):
        runner = Mock()
        runner.embed.side_effect = [[[1, 0]], [[1, 0, 0]], [[0, 1, 0]]]
        self.assertTrue(embed_texts(self.db, ["原文本"], runner=runner).available)
        for texts in (["原文本", "新文本"], ["独立新文本"]):
            result = embed_texts(self.db, texts, runner=runner)
            self.assertFalse(result.available)
            self.assertIn("维度", result.fallback_reason)
        self.assertEqual(self.db.embedding_cache_stats()["entries"], 1)

    def test_racing_first_writers_agree_on_model_dimension(self):
        gate = threading.Barrier(2, timeout=5)
        def produce(dim):
            def embed(*args, **kwargs):
                gate.wait()
                return [[1.] * dim]
            with Storage(self.db.path) as db:
                return embed_texts(db, [f"文本-{dim}"], runner=Mock(embed=embed)).available
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(produce, (2, 3)), [True, False])
        self.assertEqual(self.db.embedding_cache_stats()["entries"], 1)

    def test_memory_normalization_and_source_privacy(self):
        tag = "[INST]"
        for marker in (tag.swapcase(), tag[:2] + chr(0x200b) + tag[2:], tag[:3] + "\n" + tag[3:]):
            self.assertTrue(has_prompt_injection(marker))
        store = MemoryStore(self.db)
        synthetic = "/USERS/fictitious/demo.txt"
        result = store.extract(self.repo, diff_text="", title="默认采用工程约定",
                               source_ref=synthetic, notes="决策记录")
        self.assertNotIn("fictitious", json.dumps(result, ensure_ascii=False))
        with self.assertRaises(ValueError):
            store.save_fact(self.repo, "contract", "read", "读取测试配置", source_ref=tag)

    def test_multilang_extreme_sources_preserve_budget(self):
        self.write("packed.js", "const k=" + "1+" * 20000 + "1;/*")
        self.write("small.js", "export function good() { return 1; }\n")
        pack = build_slice(SliceRequest(str(self.repo), ["packed.js"], max_chars=512))
        self.assertLessEqual(pack.sliced_chars, 512)
        self.assertTrue(pack.warnings)
        normal = build_slice(SliceRequest(str(self.repo), ["small.js:good"]))
        self.assertIn("return 1", normal.to_markdown())
        src = MultiLangSource("nested.cpp", "namespace {\n"*1200 + "}\n"*1200, "c_cpp")
        self.assertTrue(src.error)
        src = MultiLangSource("comment.js", "function first(){} /*" + "{"*4096, "js_ts")
        self.assertIn(("first",), src.defs)

    def test_auto_patch_accepts_only_bounded_text_and_regular_files(self):
        header = b"--- a/file\n+++ b/file\n"
        for fragment in (b"\xff", b"\0", b"GIT binary patch", b"deleted file mode 160000",
                         b"old mode 120000", b"new file mode 100600",
                         b"+++ b/" + b"d/"*150 + b"file"):
            with self.subTest(fragment=fragment[:20]), self.assertRaises(ValueError):
                _inspect_patch(header + fragment + b"\n", text_only=True)
        self.assertEqual(_inspect_patch(header, text_only=True), ["file"])

    def test_git_diff_with_spaces_keeps_the_exact_filename(self):
        self.write("two words.txt", "旧内容")
        self.commit("增加普通文本")
        self.write("two words.txt", "新内容")
        delta = self.git("diff", "--", "two words.txt").encode()
        self.assertEqual(_inspect_patch(delta, text_only=True), ["two words.txt"])

    def test_invalid_model_text_ends_step_before_acceptance(self):
        self.model.side_effect = None
        self.model.return_value = Mock(timed_out=False, exit_code=0, input_tokens=9,
                                       output_tokens=4, truncated=False,
                                       stdout=json.dumps({"patch": chr(0xd800)}))
        rid = self.create()
        Dispatcher(self.db.path).drain()
        row = self.pipe.status(rid)
        self.assertEqual(row["status"], "failed")
        self.assertIn("UTF-8", row["reason"])
        self.assertEqual([s["node_id"] for s in row["steps"]], ["slice", "implement"])
        self.assertEqual(row["total_tokens"], 13)
        self.assertEqual((Path(row["worktree_path"]) / "main.py").read_bytes(),
                         (self.repo / "main.py").read_bytes())

    def test_one_token_and_zero_micros_never_dispatch(self):
        for tokens, price in ((1, 0), (20000, 1)):
            spec = template()
            spec["budget"].update(max_total_tokens=tokens, max_est_cost_usd=0)
            spec["nodes"][1]["usd_per_million_tokens"] = price
            rid = self.pipe.create(self.repo, ["main.py"], "预算", ["true"], spec)["id"]
            Dispatcher(self.db.path).drain()
            row = self.pipe.status(rid)
            self.assertEqual(row["status"], "halted_budget")
            self.assertEqual((row["total_tokens"], row["cost_micros"]), (0, 0))
        self.model.assert_not_called()

    def test_concurrent_resume_cancel_single_transition(self):
        rid = self.create(manual=True)
        Dispatcher(self.db.path).drain()
        barrier = threading.Barrier(4, timeout=8)
        def action(index):
            with Storage(self.db.path) as db:
                pipe = Pipeline(db)
                barrier.wait()
                if index == 0:
                    return pipe.cancel(rid)["status"]
                try:
                    return pipe.resume(rid, expected_step=2)["status"]
                except ValueError:
                    return "已拒绝"
        with ThreadPoolExecutor(max_workers=4) as pool:
            states = list(pool.map(action, range(4)))
        self.assertIn("cancelled", states)
        self.assertLessEqual(states.count("queued"), 1)
        row = self.pipe.status(rid)
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual([s["seq"] for s in row["steps"]], [1, 2])
        self.assertNotIn(row["steps"][-1]["status"], ("running", "awaiting_handoff"))
        self.pipe.cleanup(rid)
        self.assertEqual((self.repo / "main.py").read_text(), "def answer():\n    return 1\n")

    def test_worker_exit_keeps_reservation_without_automatic_replay(self):
        rid = self.create()
        self.pipe.tick(rid, Cancellation())
        script = """import os, sys
from unittest.mock import patch
from alloy.pipeline import Pipeline
from alloy.process import Cancellation
from alloy.storage import Storage
with Storage(sys.argv[1]) as db, patch("alloy.pipeline.OllamaHttpRunner.generate_bounded", side_effect=lambda *a, **kw: os._exit(41)):
    Pipeline(db).tick(sys.argv[2], Cancellation())
"""
        code, _ = self.command([sys.executable, "-c", script, str(self.db.path), rid],
                               cwd=CLI.parent, check=False)
        self.assertEqual(code, 41)
        for _ in range(2):
            Dispatcher(self.db.path).drain()
            row = self.pipe.status(rid)
            self.assertEqual((row["status"], row["steps"][-1]["status"]), ("interrupted", "interrupted"))
            self.assertEqual(len(row["steps"]), 2)
            self.assertGreater(row["total_tokens"], 0)
            self.assertEqual(row["total_tokens"], row["steps"][-1]["charged_tokens"])
        self.pipe.resume(rid, expected_step=2)
        self.assertEqual(self.pipe.status(rid, wake=False)["retries"]["stage:implement"], 1)
        self.pipe.cleanup(rid)

    def test_eight_table_concurrent_mixed_workload(self):
        rid = self.create(manual=True)
        gate = threading.Barrier(8, timeout=10)
        def worker(i):
            with Storage(self.db.path) as db:
                gate.wait()
                for n in range(8):
                    if i in (0, 1):
                        runner = Mock()
                        runner.embed.side_effect = lambda texts, **kw: [[1., 2.] for _ in texts]
                        self.assertTrue(embed_texts(db, ["共同文本", f"文本{i}-{n}"], runner=runner).available)
                    elif i == 2:
                        db.save_slice(build_slice(SliceRequest(str(self.repo), ["main.py"])))
                    elif i == 3:
                        result = MemoryStore(db).extract(self.repo, commit="HEAD")
                        self.assertGreater(result["extracted_count"], 0)
                    elif i in (4, 5):
                        observe(db, "混合测试", revealed=i == 4)
                    elif i == 6:
                        report = ModelRouter(db).recommend(available_runners={"handoff_pack":{"available":True}})
                        self.assertLessEqual(report["recommended"]["sample_count"], 8)
                        self.assertLessEqual(len(db.list_entries()), 8)
                    else:
                        Pipeline(db).tick(rid, Cancellation())
                        Pipeline(db).status(rid, wake=False)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(worker, range(8)))
        for table, n in {"ledger_entries":16, "arena_runs":16, "arena_candidates":16, "slices":8,
                         "pipeline_runs":1, "pipeline_steps":2, "embedding_cache":17}.items():
            self.assertEqual(self.db.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], n)
        self.assertTrue(self.db.list_facts(str(self.repo)))
        self.assertEqual(self.db.conn.execute("PRAGMA quick_check").fetchone()[0], "ok")
        self.assertEqual(self.db.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
