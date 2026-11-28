from contextlib import closing
import json
import os
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

from alloy.dispatcher import Dispatcher
from alloy.memory import MemoryStore, sanitize_fact_text
from alloy.models import SliceRequest
from alloy.pipeline import Pipeline
from alloy.pipeline_models import template
from alloy.runners.base import RunnerResult
from alloy.slicer import build_slice
from alloy.storage import Storage
from support import CLI, RepositoryTest


class MemoryTests(RepositoryTest):
    def cli(self, *args, check=True):
        code, out = self.command([sys.executable, str(CLI), "--data-dir", str(self.data), *args], check=check)
        return (code, json.loads(out)) if check else (code, out)

    def test_v01_four_table_upgrade_to_seven_tables_lossless(self):
        dbfile = self.root / "v01_upgrade.db"
        fixture = (Path(__file__).parent / "fixtures" / "v0_1_schema.sql").read_text(encoding="utf-8")
        with closing(sqlite3.connect(dbfile)) as old:
            old.executescript(fixture)
            old.execute(
                "INSERT INTO slices VALUES (?,?,?,?,?,?,?,?)",
                ("s1", "2026-11-27", str(self.repo), "{}", 100, 20, 0.8, '{"id":"s1","sliced_tokens":20}'),
            )
            old.execute(
                "INSERT INTO arena_runs VALUES ('r1','2026-11-27',?,'base','标题','说明','[\"true\"]','s1','修复','cleaned','slot_a',1)",
                (str(self.repo),),
            )
            old.execute(
                """INSERT INTO arena_candidates(id,run_id,slot_label,runner_type,model_name,branch_name,
                   worktree_path,status,duration_ms,test_output,diff_stat,diff_patch,notes,retries)
                   VALUES ('c1','r1','slot_a','handoff_pack','甲','b','w','cleaned',12,'','',?,'',0)""",
                (b"raw-patch",),
            )
            old.execute(
                "INSERT INTO ledger_entries VALUES ('e1','2026-11-27','r1','c1','修复','handoff_pack','甲',1,0,12,88,0.0,80,'win')"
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
                {"slices", "arena_runs", "arena_candidates", "ledger_entries",
                 "pipeline_runs", "pipeline_steps", "project_facts", "embedding_cache"},
            )
            store = MemoryStore(db)
            fact = store.save_fact(self.repo, "architecture", "arch:core", "核心表迁移保持无损。", "commit:init")
            self.assertTrue(fact["active"])
            self.assertEqual(db.ledger_summary()[0]["total_tokens"], 88)

    def test_commit_extract_dedup_overwrite_and_cli_lifecycle(self):
        self.write(
            "alloy/service.py",
            '"""订单与任务调度服务。"""\n\n'
            "SCHEMA = 'CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY)'\n\n"
            "def dispatch_job(job_id: str) -> bool:\n"
            "    # 避免并发死锁，先获取文件锁再提交事务\n"
            "    return bool(job_id)\n",
        )
        self.commit("采用独立任务表并修复并发死锁")

        _, res1 = self.cli("memory", "extract", "--repo", str(self.repo), "--commit", "HEAD")
        self.assertGreaterEqual(res1["extracted_count"], 3)
        categories = {f["category"] for f in res1["facts"]}
        self.assertTrue({"architecture", "contract", "pitfall"} <= categories)

        # 再次提取同一提交，按 repo_path + key 去重覆盖更新，不产生重复条目
        _, list1 = self.cli("memory", "list", "--repo", str(self.repo))
        ids1 = {f["key"]: f["id"] for f in list1}
        _, res2 = self.cli("memory", "extract", "--repo", str(self.repo), "--commit", "HEAD")
        _, list2 = self.cli("memory", "list", "--repo", str(self.repo))
        self.assertEqual(len(list1), len(list2))
        self.assertEqual({f["key"]: f["id"] for f in list2}, ids1)

        # 导出精简 Markdown 并验证包含分类标题
        md_out = self.root / "memory.md"
        _, exported = self.cli("memory", "export", "--repo", str(self.repo), "--output", str(md_out))
        self.assertEqual(exported["count"], len(list2))
        self.assertIn("项目记忆摘要", exported["markdown"])
        self.assertTrue(md_out.is_file())

        # prune 停用一条后默认列表隐藏，--all 可见
        target_id = list2[0]["id"]
        _, pruned = self.cli("memory", "prune", target_id)
        self.assertFalse(pruned["active"])
        _, after_prune = self.cli("memory", "list", "--repo", str(self.repo))
        self.assertEqual(len(after_prune), len(list2) - 1)
        _, all_items = self.cli("memory", "list", "--repo", str(self.repo), "--all")
        self.assertEqual(len(all_items), len(list2))

    def test_sensitive_redaction_and_privacy_path_blocking(self):
        fake_env_secret = "SuperSecretEnvValue_99887766"
        fake_proj_key = "sk-" + "proj-ABCDEF1234567890XYZ"
        fake_api_key = "sk-" + "1234567890abcdefghijklmnop"
        fake_gh_token = "ghp_" + "1234567890abcdefghijklmnopqrstuv"
        fake_commit_key = "sk-" + "test-secret99999999"
        fake_short_key = "sk-" + "1234567890abcdef"
        self.write(
            "config.py",
            f"# 修复加载配置时避免将 {fake_proj_key} 写入日志\n"
            f'API_KEY = "{fake_api_key}"\n'
            f'GITHUB_TOKEN = "{fake_gh_token}"\n'
            f'RUNTIME = "{fake_env_secret}"\n'
            'PRIVATE_NOTE = "/Users/alice/.gemini/USER_CONTEXT.md"\n'
            'SSH_FILE = "/Users/alice/.ssh/id_rsa"\n'
            "def load_config():\n"
            "    return True\n",
        )
        self.commit(f"修复配置模块避免泄漏 /Users/alice/.gemini/USER_CONTEXT.md 与 OPENAI_API_KEY={fake_commit_key}")

        with patch.dict(os.environ, {"ALLOY_TEST_API_SECRET": fake_env_secret}):
            with Storage(self.data / "alloy.db") as db:
                store = MemoryStore(db)
                result = store.extract(self.repo, commit="HEAD")
                self.assertGreater(result["redacted_count"], 0)
                exported = store.export(self.repo)["markdown"]
                dumped = json.dumps(result["facts"], ensure_ascii=False) + "\n" + exported
                for forbidden in (
                    fake_proj_key,
                    fake_api_key,
                    fake_gh_token,
                    fake_commit_key,
                    fake_env_secret,
                    "USER_CONTEXT.md",
                    "/Users/alice/.ssh/id_rsa",
                ):
                    self.assertNotIn(forbidden, dumped)

                # 显式写入含密钥键或纯密钥摘要必须直接拦截
                with self.assertRaises(ValueError):
                    store.save_fact(self.repo, "pitfall", f"key:{fake_short_key}", "普通摘要")
                with self.assertRaises(ValueError):
                    store.save_fact(self.repo, "pitfall", "pitfall:env", f"OPENAI_API_KEY={fake_short_key}")

                # 仓内绝对路径归一化为相对路径，仓外路径替换为脱敏占位符
                norm_in, hit_in = sanitize_fact_text(f"修改 {self.repo}/config.py 模块", self.repo)
                self.assertFalse(hit_in)
                self.assertIn("config.py", norm_in)
                self.assertNotIn(str(self.repo), norm_in)
                norm_out, hit_out = sanitize_fact_text("读取 ~/.gemini/USER_CONTEXT.md 与 /Users/bob/secret.txt", self.repo)
                self.assertTrue(hit_out)
                self.assertNotIn("USER_CONTEXT", norm_out)
                self.assertNotIn("/Users/bob/secret.txt", norm_out)

    def test_extract_from_arena_winner_pipeline_and_optional_ollama(self):
        # 1. 从已揭晓的盲评胜者提炼记忆（未揭晓前拒绝）
        _, run = self.cli(
            "arena", "create", "--repo", str(self.repo), "--target", "main.py:answer",
            "--title", "修复返回值并采用严格校验", "--prompt", "确保 answer 返回 2",
            "--model", "甲", "--model", "乙",
            "--test-cmd", 'python3 -c "from main import answer; assert answer()==2"',
        )
        rid = run["id"]
        code, err = self.cli("memory", "extract", "--repo", str(self.repo), "--from-run", rid, check=False)
        self.assertNotEqual(code, 0)
        self.assertIn("已揭晓", err)

        for cand in run["candidates"]:
            if cand["slot_label"] == "slot_a":
                (Path(cand["worktree_path"]) / "main.py").write_text("def answer():\n    return 2\n")
            self.cli("arena", "collect", rid, cand["slot_label"])
        self.cli("arena", "decide", rid, "slot_a")
        _, arena_mem = self.cli("memory", "extract", "--repo", str(self.repo), "--from-run", rid)
        self.assertGreaterEqual(arena_mem["extracted_count"], 1)
        self.assertEqual(arena_mem["source_ref"], f"arena:{rid}:slot_a")
        self.cli("arena", "cleanup", rid)

        # 2. 从已完成流水线提炼记忆（包含审查意见与失败测试回喂）
        patch_text = "--- a/main.py\n+++ b/main.py\n@@ -1,2 +1,2 @@\n def answer():\n-    return 1\n+    return 2\n"
        with Storage(self.data / "alloy.db") as db:
            pipe = Pipeline(db)
            spec = template()
            with patch("alloy.pipeline.start_worker"), patch(
                "alloy.pipeline.OllamaHttpRunner.generate_bounded",
                side_effect=[
                    RunnerResult("running", exit_code=0, input_tokens=10, output_tokens=8,
                                 stdout=json.dumps({"patch": ""})),
                    RunnerResult("running", exit_code=0, input_tokens=10, output_tokens=8,
                                 stdout=json.dumps({"patch": patch_text})),
                    RunnerResult("running", exit_code=0, input_tokens=10, output_tokens=8,
                                 stdout=json.dumps({"blocking": False, "comments": "避免硬编码魔法值，已审查通过"})),
                ],
            ):
                pid = pipe.create(
                    self.repo, ["main.py:answer"], "修正返回值",
                    [sys.executable, "-c", "from main import answer; assert answer()==2, '返回值不符'"],
                    spec,
                )["id"]
                Dispatcher(self.db.path if hasattr(self, "db") else db.path).drain()
                store = MemoryStore(db)
                pipe_mem = store.extract(self.repo, from_pipeline=pid)
                self.assertEqual(pipe_mem["source_ref"], f"pipeline:{pid}")
                joined = json.dumps(pipe_mem["facts"], ensure_ascii=False)
                self.assertIn("返回值不符", joined)
                self.assertIn("审查记录", joined)
                pipe.cleanup(pid)

            # 3. 可选本地 Ollama 增强（含二次密钥脱敏与故障回退）
            fake_ollama_key = "sk-" + "1234567890abcdef1234"
            with patch(
                "alloy.memory.OllamaHttpRunner.generate_bounded",
                return_value=RunnerResult(
                    "running", exit_code=0, input_tokens=20, output_tokens=15,
                    stdout=json.dumps({
                        "facts": [
                            {
                                "category": "decision",
                                "key": "decision:ollama-summary",
                                "summary": f"保留主模块返回整型契约，过滤 {fake_ollama_key}。",
                                "confidence": 0.91,
                            }
                        ]
                    }, ensure_ascii=False),
                ),
            ):
                enhanced = MemoryStore(db).extract(self.repo, commit="HEAD", use_ollama=True)
                self.assertTrue(enhanced["ollama_used"])
                found = [f for f in enhanced["facts"] if f["key"] == "decision:ollama-summary"]
                self.assertEqual(len(found), 1)
                self.assertNotIn(fake_ollama_key, found[0]["summary"])
                self.assertIn("[已脱敏密钥]", found[0]["summary"])

            # Ollama 不可用时优雅降级，保留规则提炼结果并记录 warnings
            with patch(
                "alloy.memory.OllamaHttpRunner.generate_bounded",
                side_effect=ValueError("模拟本机 Ollama 离线"),
            ):
                fallback = MemoryStore(db).extract(self.repo, commit="HEAD", use_ollama=True)
                self.assertFalse(fallback["ollama_used"])
                self.assertGreaterEqual(fallback["extracted_count"], 1)
                self.assertTrue(any("回退" in w for w in fallback["warnings"]))

    def test_slice_with_memory_matches_max_8_active_facts_within_budget(self):
        with Storage(self.data / "alloy.db") as db:
            store = MemoryStore(db)
            # 写入 10 条与 main.py / answer 相关的活跃记忆、1 条停用记忆、1 条无关记忆
            for idx in range(10):
                store.save_fact(
                    self.repo, "contract", f"contract:main:rule{idx}",
                    f"main.py 的 answer 函数必须遵守第 {idx} 条契约约定。", "commit:test",
                    confidence=0.9 - idx * 0.01,
                )
            pruned = store.save_fact(
                self.repo, "pitfall", "pitfall:main:retired",
                "main.py answer 已过期停用记录。", "commit:old",
            )
            store.prune(pruned["id"])
            store.save_fact(
                self.repo, "architecture", "arch:unrelated:billing",
                "billing 模块处理外部账单同步。", "commit:other",
            )

            # 默认 include_memory=False 不附入记忆
            plain = build_slice(SliceRequest(str(self.repo), ["main.py:answer"]), storage=db)
            self.assertEqual(plain.sections[0].kind, "target")

            # 开启 include_memory=True 附入切片头部且最多 8 条活跃匹配项，停用和无关项不入选
            enriched = build_slice(
                SliceRequest(str(self.repo), ["main.py:answer"], include_memory=True),
                storage=db,
            )
            self.assertEqual(enriched.sections[0].kind, "memory")
            mem_lines = enriched.sections[0].text.splitlines()
            self.assertEqual(len(mem_lines), 8)
            self.assertNotIn("retired", enriched.sections[0].text)
            self.assertNotIn("billing", enriched.sections[0].text)

            # 记忆计入同一 Token 预算
            tight = build_slice(
                SliceRequest(str(self.repo), ["main.py:answer"], max_chars=200, token_budget=40, include_memory=True),
                storage=db,
            )
            self.assertLessEqual(len(tight.to_markdown()), 160)
            self.assertLessEqual(tight.sliced_tokens, 40)
            self.assertTrue(tight.truncated)

        # CLI `slice --with-memory` 联动验证
        _, cli_pack = self.cli("slice", "--repo", str(self.repo), "--target", "main.py:answer", "--with-memory")
        self.assertEqual(cli_pack["sections"][0]["kind"], "memory")
