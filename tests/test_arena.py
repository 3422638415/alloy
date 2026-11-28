from contextlib import closing
import json
import sqlite3
import sys
from pathlib import Path

from support import CLI, RepositoryTest
from alloy.storage import Storage


class ArenaTests(RepositoryTest):
    def call(self, *args):
        return json.loads(self.command([sys.executable, str(CLI), "--data-dir", str(self.data), *args])[1])

    def create(self):
        return self.call("arena", "create", "--repo", str(self.repo), "--target", "main.py:answer",
                         "--title", "修改返回值", "--prompt", "返回 2", "--model", "甲", "--model", "乙",
                         "--category", "修复", "--test-cmd", 'python3 -c "from main import answer; assert answer()==2"')

    def test_cli_slice_markdown_and_storage(self):
        md = self.root / "pack.md"
        pack = self.call("slice", "--repo", str(self.repo), "--target", "main.py", "--markdown", str(md))
        self.assertIn("return 1", md.read_text())
        with Storage(self.data / "alloy.db") as db:
            self.assertEqual(db.get_slice(pack["id"])["sliced_tokens"], pack["sliced_tokens"])
            self.assertEqual(db.list_slices()[0]["id"], pack["id"])
            db.delete_slice(pack["id"])
            self.assertEqual(db.list_slices(), [])
        with closing(sqlite3.connect(self.data / "alloy.db")) as conn:
            self.assertEqual(conn.execute("pragma journal_mode").fetchone()[0], "wal")
            self.assertEqual(
                {r[0] for r in conn.execute("select name from sqlite_master where type='table'")},
                {"slices", "arena_runs", "arena_candidates", "ledger_entries",
                 "pipeline_runs", "pipeline_steps", "project_facts", "embedding_cache"},
            )

    def test_blind_collect_retry_decide_patch_cleanup_and_ledger(self):
        self.write("main.py", "# 主工作区草稿\n")
        run = self.create()
        run_id = run["id"]
        self.assertFalse(run["revealed"])
        self.assertEqual(len(run["candidates"]), 2)
        self.assertNotIn("model_name", json.dumps(run))
        self.assertNotIn("runner_type", json.dumps(run))
        with Storage(self.data / "alloy.db") as db:
            self.assertEqual(db.get_run(run_id), run)
            self.assertEqual(db.list_runs()[0]["id"], run_id)
            self.assertEqual(db.ledger_summary(), [])
        packs = list((self.data / "handoffs").rglob("*.json"))
        self.assertEqual(len(packs), 2)
        for file in packs:
            pack = json.loads(file.read_text())
            self.assertIn("return 1", json.dumps(pack["slice"]))
            wt = Path(pack["worktree_path"])
            slot = pack["slot_label"]
            if slot == "slot_a":
                failed = self.call("arena", "collect", run_id, slot)
                self.assertNotEqual(failed["test_exit_code"], 0)
                (wt / "main.py").write_text("def answer(): return 2\n")
            result = json.loads(self.command(pack["collect_argv"], cwd=self.root)[1])
            self.assertEqual(result["test_exit_code"] == 0, slot == "slot_a")
            self.assertNotIn("model_name", result)
        decision = self.call("arena", "decide", run_id, "slot_a")
        self.assertTrue(decision["revealed"])
        self.assertEqual({c["model_name"] for c in decision["candidates"]}, {"甲", "乙"})
        patch = Path(decision["patch_path"])
        self.assertIn("+def answer(): return 2", patch.read_text())
        self.git("apply", "--cached", "--check", str(patch))
        self.call("arena", "decide", run_id, "slot_a")
        summary = self.call("ledger", "summary")
        self.assertEqual(sum(row["entries"] for row in summary), 2)
        self.assertEqual(sum(row["win_rate"] for row in summary), 1)
        self.assertTrue(all(row["first_pass_rate"] == 0 for row in summary))
        self.assertTrue(all(row["task_category"] == "修复" for row in summary))
        for _ in range(2):
            self.assertEqual(self.call("arena", "cleanup", run_id)["status"], "cleaned")
        self.assertEqual(self.git("branch", "--list", "alloy/*"), "")
        self.assertEqual((self.repo / "main.py").read_text(), "# 主工作区草稿\n")
        self.assertTrue(patch.is_file())

    def test_early_decision_fails_cleanup_does_not_reveal(self):
        rid = self.create()["id"]
        code, _ = self.command([sys.executable, str(CLI), "--data-dir", str(self.data),
                                "arena", "decide", rid, "tie"], check=False)
        self.assertNotEqual(code, 0)
        cleaned = self.call("arena", "cleanup", rid)
        self.assertFalse(cleaned["revealed"])
        self.assertEqual(self.call("ledger", "summary"), [])

    def test_tie_and_discard_and_freeform_identity_redaction(self):
        for verdict in ("tie", "discard"):
            with self.subTest(verdict=verdict):
                run = self.create()
                for cand in run["candidates"]:
                    wt = Path(cand["worktree_path"])
                    (wt / "main.py").write_text("def answer():\n    print('甲 handoff_pack')\n    return 2\n")
                    review = self.call("arena", "collect", run["id"], cand["slot_label"])
                    self.assertNotIn("甲", review["test_output"])
                    self.assertNotIn("handoff_pack", review["diff_patch"])
                decided = self.call("arena", "decide", run["id"], verdict)
                self.assertIsNone(decided["patch_path"])
                self.assertIn("甲", decided["candidates"][0]["test_output"])
                self.call("arena", "cleanup", run["id"])
        with Storage(self.data / "alloy.db") as db:
            self.assertEqual(sorted(e["verdict"] for e in db.list_entries()), ["discard"]*2 + ["tie"]*2)
            for row in db.ledger_summary():
                self.assertEqual(row["first_pass_rate"], 1)
                self.assertEqual(row["win_rate"], 0)
                self.assertIsNone(row["total_tokens"])
                self.assertIsNone(row["est_cost_usd"])

    def test_setup_failure_rolls_back_worktrees(self):
        self.command([sys.executable, str(CLI), "--data-dir", str(self.data), "arena", "create",
                      "--repo", str(self.repo), "--target", "absent.py", "--title", "失败",
                      "--prompt", "检查", "--model", "甲", "--model", "乙", "--test-cmd", "true"], check=False)
        self.assertEqual(self.git("branch", "--list", "alloy/*"), "")
        with Storage(self.data / "alloy.db") as db:
            self.assertEqual(db.list_runs()[0]["status"], "cleaned")
            self.assertFalse(db.list_slices())

    def test_run_lock_keeps_concurrent_cleanup_out(self):
        import fcntl
        run = self.create()
        rid = run["id"]
        with (self.data / "locks" / f"{rid}.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            code, output = self.command([sys.executable, str(CLI), "--data-dir", str(self.data),
                                         "arena", "cleanup", rid], check=False)
            self.assertNotEqual(code, 0)
            self.assertIn("稍后重试", output)
            self.assertTrue(Path(run["candidates"][0]["worktree_path"]).is_dir())
        self.assertEqual(self.call("arena", "cleanup", rid)["status"], "cleaned")

    def test_blind_run_metadata_matching_candidate_names(self):
        run = self.call("arena", "create", "--repo", str(self.repo), "--target", "main.py",
                        "--title", "甲方案", "--prompt", "请比较乙方案", "--model", "甲", "--model", "乙",
                        "--test-cmd", 'python3 -c "print(\'handoff_pack\')"')
        with Storage(self.data / "alloy.db") as db:
            for view in (run, db.get_run(run["id"]), db.list_runs()[0]):
                for word in ("甲", "乙", "handoff_pack"):
                    self.assertNotIn(word, json.dumps(view, ensure_ascii=False))

    def test_arena_apply_winner_patch_dirty_guard_dry_run_and_confirm(self):
        run = self.create()
        rid = run["id"]
        # 未揭晓前禁止预检或应用
        code, err = self.command([sys.executable, str(CLI), "--data-dir", str(self.data),
                                  "arena", "apply", rid], check=False)
        self.assertNotEqual(code, 0)
        self.assertIn("尚未揭晓", err)

        for cand in run["candidates"]:
            wt = Path(cand["worktree_path"])
            if cand["slot_label"] == "slot_a":
                (wt / "main.py").write_text("def answer():\n    return 2\n")
            self.call("arena", "collect", rid, cand["slot_label"])
        self.call("arena", "decide", rid, "slot_a")

        # 脏工作区：默认 dry-run 报告不可应用，--confirm 强制拒绝且不改动草稿
        self.write("main.py", "# 本地未提交草稿\n")
        dirty_preview = self.call("arena", "apply", rid)
        self.assertFalse(dirty_preview["clean_worktree"])
        self.assertFalse(dirty_preview["applicable"])
        self.assertFalse(dirty_preview["applied"])
        self.assertIn("未提交修改", dirty_preview["message"])
        code, err = self.command([sys.executable, str(CLI), "--data-dir", str(self.data),
                                  "arena", "apply", rid, "--confirm"], check=False)
        self.assertNotEqual(code, 0)
        self.assertIn("未提交修改", err)
        self.assertEqual((self.repo / "main.py").read_text(), "# 本地未提交草稿\n")

        # 恢复干净工作区：先 --dry-run 预检不修改主工作区，再 --confirm 真正生效
        self.git("checkout", "--", "main.py")
        preview = self.call("arena", "apply", rid, "--dry-run")
        self.assertTrue(preview["clean_worktree"])
        self.assertTrue(preview["applicable"])
        self.assertFalse(preview["applied"])
        self.assertEqual(preview["files"], ["main.py"])
        self.assertIn("return 1", (self.repo / "main.py").read_text())

        applied = self.call("arena", "apply", rid, "--confirm")
        self.assertTrue(applied["applied"])
        self.assertFalse(applied["dry_run"])
        self.assertIn("return 2", (self.repo / "main.py").read_text())
        self.call("arena", "cleanup", rid)

    def test_arena_apply_blocks_symlinked_patch_file_and_tie_runs(self):
        run = self.create()
        rid = run["id"]
        for cand in run["candidates"]:
            self.call("arena", "collect", rid, cand["slot_label"])
        self.call("arena", "decide", rid, "tie")
        code, err = self.command([sys.executable, str(CLI), "--data-dir", str(self.data),
                                  "arena", "apply", rid], check=False)
        self.assertNotEqual(code, 0)
        self.assertIn("不存在胜者", err)
        self.call("arena", "cleanup", rid)

        # 补丁目标文件本身被替换为符号链接时，导出与应用均必须拦截
        run2 = self.create()
        rid2 = run2["id"]
        for cand in run2["candidates"]:
            wt = Path(cand["worktree_path"])
            (wt / "main.py").write_text("def answer():\n    return 2\n")
            self.call("arena", "collect", rid2, cand["slot_label"])
        patch_dir = self.data / "patches" / rid2
        patch_dir.mkdir(parents=True, exist_ok=True)
        victim = self.root / "victim.patch"
        victim.write_text("原内容")
        (patch_dir / "slot_a.patch").symlink_to(victim)
        code, err = self.command([sys.executable, str(CLI), "--data-dir", str(self.data),
                                  "arena", "decide", rid2, "slot_a"], check=False)
        self.assertNotEqual(code, 0)
        self.assertIn("符号链接", err)
        self.assertEqual(victim.read_text(), "原内容")
        self.call("arena", "cleanup", rid2)
