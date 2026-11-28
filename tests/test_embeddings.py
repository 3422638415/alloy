from contextlib import closing
import io
import json
import math
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from alloy.embeddings import (
    content_hash,
    cosine_similarity,
    decode_vector,
    embed_texts,
    encode_vector,
    hybrid_rank,
    l2_normalize,
)
from alloy.memory import MemoryStore
from alloy.models import ArenaRun, CandidateSlot, LedgerEntry, SliceRequest
from alloy.runners.ollama_http import EMBED_BATCH_SIZE, EMBED_MAX_TEXT_CHARS, OllamaHttpRunner
from alloy.slicer import build_slice
from alloy.storage import Storage
from support import CLI, RepositoryTest


def _json_response(payload: dict) -> io.BytesIO:
    return io.BytesIO(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


class _FakeSemanticRunner:
    """确定性本地 Mock 嵌入器：按主题关键词映射到正交基向量，不发起任何网络请求。"""

    def __init__(self, *, offline: bool = False):
        self.offline = offline
        self.calls: list[list[str]] = []
        self.last_embed_error: str | None = None

    @staticmethod
    def _vec(text: str) -> list[float]:
        low = text.lower()
        # 4 维正交主题空间：[认证/令牌, 支付/账单, 缓存/数据库, 渲染/界面]
        auth = 1.0 if any(k in low for k in ("oauth", "jwt", "auth", "token", "登录", "鉴权", "会话")) else 0.05
        billing = 1.0 if any(k in low for k in ("invoice", "payment", "refund", "账单", "退款", "结算")) else 0.05
        cache = 1.0 if any(k in low for k in ("sqlite", "wal", "cache", "缓存", "事务", "索引")) else 0.05
        ui = 1.0 if any(k in low for k in ("render", "svg", "css", "界面", "高亮")) else 0.05
        return [auth, billing, cache, ui]

    def embed(self, texts: list[str], model: str = "bge-m3:latest", *, timeout: float = 15.0):
        self.calls.append(list(texts))
        if self.offline:
            self.last_embed_error = "未连接到本机 Ollama，请确认服务已启动"
            return None
        self.last_embed_error = None
        return [self._vec(t) for t in texts]


class EmbeddingAndHybridTests(RepositoryTest):
    def cli(self, *args, check=True):
        code, out = self.command([sys.executable, str(CLI), "--data-dir", str(self.data), *args], check=check)
        return (code, json.loads(out)) if check else (code, out)

    def test_ollama_embed_batching_truncation_404_fallback_and_offline_safety(self):
        runner = OllamaHttpRunner()
        # 1. 超过单批 16 条（共 20 条）自动拆批，且单条文本超长时截断至 EMBED_MAX_TEXT_CHARS
        sent_batches: list[list[str]] = []

        def fake_open_batch(req, timeout=None):
            self.assertEqual(req.full_url, "http://127.0.0.1:11434/api/embed")
            body = json.loads(req.data.decode("utf-8"))
            batch = body["input"]
            self.assertLessEqual(len(batch), EMBED_BATCH_SIZE)
            for text in batch:
                self.assertLessEqual(len(text), EMBED_MAX_TEXT_CHARS)
            sent_batches.append(batch)
            return _json_response({"embeddings": [[1.0, 2.0, 3.0] for _ in batch]})

        texts = [f"item-{i}-" + ("x" * (EMBED_MAX_TEXT_CHARS + 500)) for i in range(20)]
        with patch.object(runner.opener, "open", side_effect=fake_open_batch):
            vecs = runner.embed(texts)
        self.assertIsNotNone(vecs)
        self.assertEqual(len(vecs), 20)
        self.assertEqual([len(b) for b in sent_batches], [16, 4])

        # 2. /api/embed 返回 404 时兼容回退至 /api/embeddings
        called_urls: list[str] = []

        def fake_open_fallback(req, timeout=None):
            called_urls.append(req.full_url)
            if req.full_url.endswith("/api/embed"):
                raise HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"not found"))
            self.assertTrue(req.full_url.endswith("/api/embeddings"))
            body = json.loads(req.data.decode("utf-8"))
            return _json_response({"embedding": [float(len(body["prompt"])), 1.0]})

        with patch.object(runner.opener, "open", side_effect=fake_open_fallback):
            vecs_legacy = runner.embed(["alpha", "beta"])
        self.assertEqual(vecs_legacy, [[5.0, 1.0], [4.0, 1.0]])
        self.assertEqual(
            called_urls,
            [
                "http://127.0.0.1:11434/api/embed",
                "http://127.0.0.1:11434/api/embeddings",
                "http://127.0.0.1:11434/api/embeddings",
            ],
        )

        # 3. 离线、超时、无效 JSON、维度不一致均绝不抛异常，返回 None 并记录可读降级原因
        for effect in (
            URLError("Connection refused"),
            TimeoutError("timed out"),
            _json_response({"error": "model 'bge-m3:latest' not found"}),
            _json_response({"embeddings": [[1.0, 2.0], [1.0, 2.0, 3.0]]}),
        ):
            with self.subTest(effect=type(effect).__name__):
                with patch.object(runner.opener, "open", side_effect=[effect]):
                    res = runner.embed(["a", "b"], timeout=2.0)
                self.assertIsNone(res)
                self.assertTrue(runner.last_embed_error)

    def test_vector_l2_normalization_blob_codec_and_cosine_precision(self):
        raw = [3.0, 4.0, 0.0]
        normed = l2_normalize(raw)
        self.assertAlmostEqual(normed[0], 0.6, places=6)
        self.assertAlmostEqual(normed[1], 0.8, places=6)
        self.assertAlmostEqual(math.sqrt(sum(x * x for x in normed)), 1.0, places=6)

        dim, blob = encode_vector(raw)
        self.assertEqual(dim, 3)
        self.assertEqual(len(blob), 12)
        decoded = decode_vector(dim, blob)
        self.assertAlmostEqual(cosine_similarity(decoded, decoded), 1.0, places=5)

        _, blob_ortho = encode_vector([-4.0, 3.0, 0.0])
        ortho = decode_vector(3, blob_ortho)
        self.assertAlmostEqual(cosine_similarity(decoded, ortho), 0.0, places=5)

        _, blob_opp = encode_vector([-3.0, -4.0, 0.0])
        opp = decode_vector(3, blob_opp)
        self.assertAlmostEqual(cosine_similarity(decoded, opp), -1.0, places=5)

        with self.assertRaises(ValueError):
            l2_normalize([0.0, 0.0, 0.0])

    def test_sha256_incremental_cache_zero_repeat_http_and_sensitive_scrubbing(self):
        runner = _FakeSemanticRunner()
        fake_embed_key = "sk-" + "1234567890abcdefghijklmnop"
        with Storage(self.data / "alloy.db") as db:
            texts = [
                f"校验 oauth 登录会话，禁止输出 {fake_embed_key}",
                "读取 ~/.gemini/USER_CONTEXT.md 路径测试缓存安全",
            ]
            first = embed_texts(db, texts, runner=runner, repo_path=self.repo)
            self.assertTrue(first.available)
            self.assertEqual(first.cache_hits, 0)
            self.assertEqual(first.cache_misses, 2)
            self.assertEqual(len(runner.calls), 1)
            # 确认发给嵌入器的文本已脱敏密钥与隐私路径
            sent_joined = "\n".join(runner.calls[0])
            self.assertNotIn(fake_embed_key, sent_joined)
            self.assertNotIn("USER_CONTEXT.md", sent_joined)

            # 二次请求相同文本：100% 命中 SQLite 缓存，零 HTTP 请求
            second = embed_texts(db, texts, runner=runner, repo_path=self.repo)
            self.assertTrue(second.available)
            self.assertEqual(second.cache_hits, 2)
            self.assertEqual(second.cache_misses, 0)
            self.assertEqual(len(runner.calls), 1)
            self.assertEqual(db.embedding_cache_stats("bge-m3:latest")["entries"], 2)

            # 增量新增 1 条文本：2 条命中缓存，仅对 1 条新文本发起请求
            third = embed_texts(db, [*texts, "新增 sqlite 事务索引缓存说明"], runner=runner, repo_path=self.repo)
            self.assertEqual(third.cache_hits, 2)
            self.assertEqual(third.cache_misses, 1)
            self.assertEqual(len(runner.calls), 2)
            self.assertEqual(len(runner.calls[1]), 1)

            # 验证哈希确定性
            self.assertEqual(len(content_hash("abc")), 64)

    def test_rrf_hybrid_ranking_and_offline_fallback(self):
        runner = _FakeSemanticRunner()
        candidates = [
            {"id": "both", "text": "oauth token 校验登录会话", "lexical_score": 6.0},
            {"id": "semantic_only", "text": "jwt 鉴权中间件刷新凭证", "lexical_score": 0.0},
            {"id": "lexical_only", "text": "invoice 账单导出模板", "lexical_score": 4.0},
        ]
        with Storage(self.data / "alloy.db") as db:
            res = hybrid_rank(
                "用户登录鉴权 token 失效排查",
                candidates,
                db=db,
                use_semantic=True,
                runner=runner,
                repo_path=self.repo,
            )
            self.assertEqual(res.match_mode, "hybrid")
            self.assertEqual(res.hits[0].id, "both")
            hit_ids = [h.id for h in res.hits]
            # 纯语义相关（词法得分为 0）的 jwt 鉴权条目被成功召回
            self.assertIn("semantic_only", hit_ids)
            self.assertGreater(res.hits[0].rrf_score, res.hits[1].rrf_score)
            self.assertIsNotNone(res.hits[0].semantic_score)

            # 离线状态无损降级为 lexical_fallback，且只保留有词法得分的条目
            offline_runner = _FakeSemanticRunner(offline=True)
            fallback = hybrid_rank(
                "全新离线查询语句",
                candidates,
                db=db,
                use_semantic=True,
                runner=offline_runner,
                repo_path=self.repo,
            )
            self.assertEqual(fallback.match_mode, "lexical_fallback")
            self.assertEqual([h.id for h in fallback.hits], ["both", "lexical_only"])
            self.assertIsNone(fallback.hits[0].semantic_score)
            self.assertTrue(fallback.fallback_reason)

    def test_memory_semantic_recall_and_slice_semantic_assist_with_budget_and_cache(self):
        # 构造不含直接 import/调用关系的跨文件语义相关模块
        self.write(
            "auth/session.py",
            "def verify_login_session(user_id: str) -> bool:\n"
            "    return bool(user_id)\n",
        )
        self.write(
            "security/jwt_guard.py",
            "def refresh_oauth_jwt_token(subject: str) -> str:\n"
            '    """刷新登录鉴权 OAuth JWT 凭证。"""\n'
            "    return f'tok:{subject}'\n",
        )
        self.write(
            "billing/invoice.py",
            "def generate_monthly_invoice(account_id: str) -> dict:\n"
            '    """生成月度账单与退款结算明细。"""\n'
            "    return {'account': account_id}\n",
        )
        self.write(
            "storage/wal_pool.py",
            "def compact_sqlite_wal_cache(path: str) -> int:\n"
            '    """整理 SQLite WAL 事务索引缓存。"""\n'
            "    return len(path)\n",
        )
        self.commit("新增跨模块语义测试代码")

        runner = _FakeSemanticRunner()
        with Storage(self.data / "alloy.db") as db:
            store = MemoryStore(db)
            store.save_fact(
                self.repo, "pitfall", "pitfall:jwt-refresh",
                "刷新 OAuth JWT 凭证时必须校验过期时间，避免鉴权绕过。", "commit:a1",
            )
            store.save_fact(
                self.repo, "architecture", "arch:billing-flow",
                "月度账单与退款结算统一在 billing 模块落库。", "commit:a2",
            )

            # 1. 记忆语义召回：中文自然语言查询命中无字面重叠的 JWT 记忆
            mem_hits = store.list(
                self.repo, query="用户登录会话异常排查", use_semantic=True, runner=runner
            )
            self.assertTrue(mem_hits)
            self.assertEqual(mem_hits[0]["key"], "pitfall:jwt-refresh")
            self.assertEqual(mem_hits[0]["match_mode"], "hybrid")

            # 2. 跨文件语义切片：目标 auth/session.py 无直接 import jwt_guard，通过语义检索补充签名
            pack1 = build_slice(
                SliceRequest(
                    str(self.repo),
                    ["auth/session.py:verify_login_session"],
                    include_memory=True,
                    semantic_assist=True,
                    query_hint="登录鉴权令牌刷新",
                ),
                storage=db,
                embed_runner=runner,
            )
            sem_sections = [s for s in pack1.sections if s.kind == "semantic"]
            self.assertTrue(sem_sections)
            self.assertLessEqual(len(sem_sections), 5)
            self.assertTrue(any("refresh_oauth_jwt_token" in s.text for s in sem_sections))
            self.assertEqual(pack1.retrieval_meta["mode"], "hybrid")
            self.assertEqual(pack1.retrieval_meta["semantic_added"], len(sem_sections))
            self.assertGreater(pack1.retrieval_meta["cache_misses"], 0)
            calls_after_first = len(runner.calls)

            # 3. 相同语义切片二次执行：100% 命中 SQLite 向量缓存，零重复嵌入请求
            pack2 = build_slice(
                SliceRequest(
                    str(self.repo),
                    ["auth/session.py:verify_login_session"],
                    include_memory=True,
                    semantic_assist=True,
                    query_hint="登录鉴权令牌刷新",
                ),
                storage=db,
                embed_runner=runner,
            )
            self.assertEqual(len(runner.calls), calls_after_first)
            self.assertEqual(pack2.retrieval_meta["cache_misses"], 0)
            self.assertGreater(pack2.retrieval_meta["cache_hits"], 0)

            # 4. 严格 Token 预算边界：极小预算下不超预算且保留核心目标
            tight = build_slice(
                SliceRequest(
                    str(self.repo),
                    ["auth/session.py:verify_login_session"],
                    max_chars=180,
                    token_budget=40,
                    semantic_assist=True,
                    query_hint="登录鉴权令牌刷新",
                ),
                storage=db,
                embed_runner=runner,
            )
            self.assertTrue(tight.truncated)
            self.assertLessEqual(len(tight.to_markdown()), 160)
            self.assertLessEqual(tight.sliced_tokens, 40)

            # 5. Ollama 离线时切片无缝降级不报错
            offline_runner = _FakeSemanticRunner(offline=True)
            degraded = build_slice(
                SliceRequest(
                    str(self.repo),
                    ["auth/session.py:verify_login_session"],
                    semantic_assist=True,
                    query_hint="全新未缓存离线问题",
                ),
                storage=db,
                embed_runner=offline_runner,
            )
            self.assertEqual(degraded.retrieval_meta["mode"], "lexical_fallback")
            self.assertTrue(any("降级" in w for w in degraded.warnings))

    def test_v01_four_table_upgrade_to_eight_tables_lossless(self):
        dbfile = self.root / "v01_to_v03.db"
        fixture = (Path(__file__).parent / "fixtures" / "v0_1_schema.sql").read_text(encoding="utf-8")
        with closing(sqlite3.connect(dbfile)) as old:
            old.executescript(fixture)
            old.execute(
                "INSERT INTO slices VALUES (?,?,?,?,?,?,?,?)",
                ("s0", "2026-11-27", str(self.repo), "{}", 80, 16, 0.8, '{"id":"s0","sliced_tokens":16}'),
            )
            old.execute(
                "INSERT INTO arena_runs VALUES ('r0','2026-11-27',?,'base','旧轮','说明','[\"true\"]','s0','修复','cleaned','slot_a',1)",
                (str(self.repo),),
            )
            old.execute(
                """INSERT INTO arena_candidates(id,run_id,slot_label,runner_type,model_name,branch_name,
                   worktree_path,status,duration_ms,test_output,diff_stat,diff_patch,notes,retries)
                   VALUES ('c0','r0','slot_a','codex_cli','gpt-6.2-sol','b','w','cleaned',50,'','',?,'',0)""",
                (b"patch-bytes",),
            )
            old.execute(
                "INSERT INTO ledger_entries VALUES ('e0','2026-11-27','r0','c0','修复','codex_cli','gpt-6.2-sol',1,0,50,120,0.01,64,'win')"
            )
            old.commit()
            before = list(old.iterdump())

        with Storage(dbfile) as db:
            after = list(db.conn.iterdump())
            self.assertTrue(set(before) <= set(after))
            self.assertEqual(db.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            tables = {r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertEqual(
                tables,
                {
                    "slices", "arena_runs", "arena_candidates", "ledger_entries",
                    "pipeline_runs", "pipeline_steps", "project_facts", "embedding_cache",
                },
            )
            # 确认升级后可直接写入与查询第 8 张表以及路由统计
            runner = _FakeSemanticRunner()
            batch = embed_texts(db, ["升级后缓存验证"], runner=runner)
            self.assertTrue(batch.available)
            self.assertEqual(db.embedding_cache_stats()["entries"], 1)
            stats = db.route_stats()
            self.assertEqual(len(stats), 1)
            self.assertEqual(stats[0]["confidence_tier"], "insufficient")

    def test_route_stats_confidence_tiers_and_cli_entries(self):
        base = self.git("rev-parse", "HEAD")
        with Storage(self.data / "alloy.db") as db:
            # 构造三档置信样本：
            # - codex_cli / gpt-6.2-sol（修复）：10 条 -> reliable
            # - ollama_http / qwen3.5:9b（修复）：4 条 -> preliminary
            # - handoff_pack / gemini-4-carbon（重构）：2 条 -> insufficient
            # - 未揭晓轮次：不计入统计
            def add_records(category, runner_type, model_name, count, wins, tokens, revealed=True):
                for idx in range(count):
                    run = ArenaRun(str(self.repo), base, f"任务{idx}", "说明", ["true"],
                                   task_category=category, status="decided", winner_slot="slot_a", revealed=revealed)
                    slot = CandidateSlot(run.id, "slot_a", runner_type, model_name, f"b{idx}", f"w{idx}")
                    verdict = "win" if idx < wins else "loss"
                    entry = LedgerEntry(
                        run.id, slot.id, category, runner_type, model_name,
                        first_pass_ok=(idx < wins), retries=0, duration_ms=100 + idx * 10,
                        total_tokens=tokens, est_cost_usd=0.0, verdict=verdict, saved_tokens=50,
                    )
                    with db.transaction():
                        db.save_run(run)
                        db.save_candidate(slot)
                        db.save_entry(entry)

            add_records("修复", "codex_cli", "gpt-6.2-sol", 10, 8, 500, revealed=True)
            add_records("修复", "ollama_http", "qwen3.5:9b", 4, 2, 300, revealed=True)
            add_records("重构", "handoff_pack", "gemini-4-carbon", 2, 1, None, revealed=True)
            add_records("修复", "codex_cli", "hidden-model", 5, 5, 100, revealed=False)

        # CLI `ledger stats` 全部与按类别过滤
        _, all_stats = self.cli("ledger", "stats")
        by_key = {(r["task_category"], r["runner_type"], r["model_name"]): r for r in all_stats}
        self.assertEqual(len(by_key), 3)
        self.assertNotIn(("修复", "codex_cli", "hidden-model"), by_key)

        sol = by_key[("修复", "codex_cli", "gpt-6.2-sol")]
        self.assertEqual(sol["sample_count"], 10)
        self.assertEqual(sol["confidence_tier"], "reliable")
        self.assertAlmostEqual(sol["win_rate"], 0.8)
        self.assertAlmostEqual(sol["first_pass_rate"], 0.8)
        self.assertEqual(sol["avg_tokens"], 500.0)

        qwen = by_key[("修复", "ollama_http", "qwen3.5:9b")]
        self.assertEqual(qwen["sample_count"], 4)
        self.assertEqual(qwen["confidence_tier"], "preliminary")

        carbon = by_key[("重构", "handoff_pack", "gemini-4-carbon")]
        self.assertEqual(carbon["sample_count"], 2)
        self.assertEqual(carbon["confidence_tier"], "insufficient")
        self.assertIsNone(carbon["avg_tokens"])

        _, filtered = self.cli("ledger", "stats", "--category", "修复")
        self.assertEqual(len(filtered), 2)
        self.assertEqual(filtered[0]["model_name"], "gpt-6.2-sol")

        # CLI `slice --semantic --query-hint` 与 `memory list --query --semantic`（离线也可降级正常退出 0）
        with Storage(self.data / "alloy.db") as db:
            MemoryStore(db).save_fact(self.repo, "contract", "contract:main:answer", "main.py answer 返回基线值。", "commit:1")
        _, mem_out = self.cli("memory", "list", "--repo", str(self.repo), "--query", "answer")
        self.assertEqual(len(mem_out), 1)
        self.assertEqual(mem_out[0]["match_mode"], "lexical")

        _, slice_out = self.cli(
            "slice", "--repo", str(self.repo), "--target", "main.py:answer",
            "--with-memory", "--query-hint", "answer 基线",
        )
        self.assertIn("retrieval_meta", slice_out)
        self.assertEqual(slice_out["retrieval_meta"]["memory_hits"], 1)
