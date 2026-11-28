import sys
import time

from support import RepositoryTest
from alloy.worktree import Worktrees


class TreeTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.engine = Worktrees(self.repo)
        self.base = self.git("rev-parse", "HEAD")

    def test_diff_includes_committed_staged_untracked_and_preserves_index(self):
        self.write("main.py", "# 主工作区草稿")
        wt = self.engine.create("round1", "slot_a", self.base)
        self.assertIn("return 1", (wt / "main.py").read_text())
        (wt / "a.txt").write_text("新增\n")
        self.command(["git", "add", "a.txt"], cwd=wt)
        self.command(["git", "commit", "-qm", "候选提交"], cwd=wt)
        (wt / "main.py").write_text("def answer(): return 2\n")
        self.command(["git", "add", "main.py"], cwd=wt)
        (wt / "binary.bin").write_bytes(bytes(range(256)))
        before = self.command(["git", "status", "--porcelain"], cwd=wt)
        result = self.engine.collect("round1", "slot_a", self.base, [sys.executable, "-c", "print('通过')"])
        self.assertEqual(result.test_exit_code, 0)
        self.assertIn("通过", result.test_output)
        for name in ("a.txt", "main.py", "binary.bin"):
            self.assertIn(name, result.diff_stat)
        self.assertIn(b"GIT binary patch", result.patch)
        self.assertEqual(before, self.command(["git", "status", "--porcelain"], cwd=wt))
        self.engine.cleanup("round1", "slot_a")
        self.engine.cleanup("round1", "slot_a")
        self.assertEqual((self.repo / "main.py").read_text(), "# 主工作区草稿")
        self.assertEqual(self.git("branch", "--list", "alloy/*"), "")

    def test_timeout_and_output_cap(self):
        self.engine.create("r", "slot_b", self.base)
        start = time.monotonic()
        result = self.engine.collect("r", "slot_b", self.base, [sys.executable, "-c",
            "import time;print('x'*200000,flush=True);time.sleep(5)"], timeout=0.4, output_limit=300)
        self.assertEqual(result.test_exit_code, 124)
        self.assertIn("超时", result.test_output)
        self.assertIn("截断", result.test_output)
        self.assertLessEqual(len(result.test_output.encode()), 300)
        self.assertLess(time.monotonic()-start, 4)

    def test_path_guards_and_foreign_worktree(self):
        for run, slot in (("../escape", "slot_a"), ("r", "../x")):
            with self.assertRaises(ValueError):
                self.engine.create(run, slot, self.base)
        with self.assertRaises(ValueError):
            Worktrees(self.root)
        other = self.root / "outside"
        other.mkdir()
        link = self.repo / ".alloy_worktrees"
        link.symlink_to(other, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.engine.create("r", "slot_a", self.base)
        link.unlink()
        path = link / "r" / "slot_a"
        path.mkdir(parents=True)
        (path / "keep").touch()
        with self.assertRaises(ValueError):
            self.engine.cleanup("r", "slot_a")
        self.assertTrue((path / "keep").exists())

    def test_patch_uses_pretest_files_and_no_lossy_decoding(self):
        wt = self.engine.create("r", "slot_a", self.base)
        (wt / "raw.txt").write_bytes(b'\xffcontent\n')
        result = self.engine.collect("r", "slot_a", self.base, [sys.executable, "-c",
            "from pathlib import Path; Path('generated.tmp').touch()"])
        self.assertNotIn("generated.tmp", result.diff_stat)
        self.assertIn(b'+\xffcontent', result.patch)

    def test_patch_over_limit_rejects_partial_result(self):
        from unittest.mock import patch
        wt = self.engine.create("r", "slot_a", self.base)
        (wt / "large.txt").write_text("z" * 1000)
        with patch("alloy.worktree.PATCH_LIMIT", 100), self.assertRaisesRegex(ValueError, "上限"):
            self.engine.collect("r", "slot_a", self.base, ["true"])

    def test_child_environment_and_separate_git_diagnostics(self):
        import os
        from unittest.mock import patch
        from alloy.process import run
        with patch.dict(os.environ, {"ALLOY_TEST_PRIVATE": "虚构的测试值"}):
            result = run([sys.executable, "-c",
                "import os,sys;print(os.getenv('ALLOY_TEST_PRIVATE','空'));print('诊断',file=sys.stderr)"],
                self.repo, timeout=5, limit=1000, separate_stderr=True)
        self.assertEqual(result.data.decode().strip(), "空")
        self.assertEqual(result.stderr.decode().strip(), "诊断")

    def test_changed_checkout_is_never_force_removed(self):
        wt = self.engine.create("r", "slot_a", self.base)
        self.command(["git", "switch", "-c", "user-branch"], cwd=wt)
        (wt / "keep.txt").touch()
        with self.assertRaises(ValueError):
            self.engine.cleanup("r", "slot_a")
        self.assertTrue((wt / "keep.txt").exists())

    def test_preview_and_3way_apply_handles_merge_conflict_rollback_and_security(self):
        from alloy.worktree import apply_patch_3way, preview_apply_patch
        self.write("doc.txt", "line1\nline2\nline3\nline4\n")
        self.commit("新增 doc")
        base = self.git("rev-parse", "HEAD")

        # 构造基于旧提交修改 line1 的完整补丁
        wt = self.engine.create("r3way", "slot_a", base)
        (wt / "doc.txt").write_text("LINE1\nline2\nline3\nline4\n")
        patch_bytes = self.engine.collect("r3way", "slot_a", base, ["true"]).patch
        self.engine.cleanup("r3way", "slot_a")

        # 主分支推进修改不重叠的 line4，验证 --3way 预检与实际应用都能干净合并
        self.write("doc.txt", "line1\nline2\nline3\nLINE4\n")
        self.commit("主线修改尾部")
        preview = preview_apply_patch(self.repo, patch_bytes)
        self.assertTrue(preview["clean_worktree"])
        self.assertTrue(preview["applicable"])
        self.assertEqual(preview["files"], ["doc.txt"])
        self.assertEqual(preview["conflicts"], [])
        self.assertEqual(self.git("status", "--porcelain"), "")

        applied = apply_patch_3way(self.repo, patch_bytes)
        self.assertTrue(applied["applied"])
        self.assertEqual((self.repo / "doc.txt").read_text(), "LINE1\nline2\nline3\nLINE4\n")

        # 恢复并制造同一行冲突，验证预检检出冲突且工作区仍完全干净
        self.git("checkout", "HEAD", "--", "doc.txt")
        self.git("reset", "-q", "HEAD")
        self.write("doc.txt", "CONFLICT1\nline2\nline3\nLINE4\n")
        self.commit("制造首行冲突")
        conflict_preview = preview_apply_patch(self.repo, patch_bytes)
        self.assertTrue(conflict_preview["clean_worktree"])
        self.assertFalse(conflict_preview["applicable"])
        self.assertTrue(conflict_preview["conflicts"])
        self.assertEqual(self.git("status", "--porcelain"), "")
        with self.assertRaisesRegex(ValueError, "冲突|无法干净应用"):
            apply_patch_3way(self.repo, patch_bytes)
        self.assertEqual(self.git("status", "--porcelain"), "")

        # 符号链接补丁与越界路径补丁必须直接拦截
        symlink_patch = (
            b"diff --git a/evil b/evil\nnew file mode 120000\n--- /dev/null\n+++ b/evil\n"
            b"@@ -0,0 +1 @@\n+/etc/passwd\n"
        )
        with self.assertRaisesRegex(ValueError, "符号链接"):
            preview_apply_patch(self.repo, symlink_patch)
        escape_patch = (
            b"diff --git a/../escape.txt b/../escape.txt\nnew file mode 100644\n"
            b"--- /dev/null\n+++ b/../escape.txt\n@@ -0,0 +1 @@\n+bad\n"
        )
        with self.assertRaisesRegex(ValueError, "越界"):
            preview_apply_patch(self.repo, escape_patch)

        # 模拟运行期 apply 阶段突发失败时，确认精准回滚不留新增文件或脏索引
        from unittest.mock import patch as mock_patch
        from alloy.process import Output
        wt2 = self.engine.create("rrollback", "slot_a", self.git("rev-parse", "HEAD"))
        (wt2 / "newdir").mkdir()
        (wt2 / "newdir" / "added.txt").write_text("hello\n")
        (wt2 / "doc.txt").write_text("CONFLICT1\nCHANGED\nline3\nLINE4\n")
        new_patch = self.engine.collect("rrollback", "slot_a", self.git("rev-parse", "HEAD"), ["true"]).patch
        self.engine.cleanup("rrollback", "slot_a")

        real_run = __import__("alloy.worktree", fromlist=["run"]).run
        def fake_run(argv, cwd, **kwargs):
            if "apply" in argv and "--check" not in argv:
                # 模拟已写入部分文件后发生冲突返回非零
                (cwd / "newdir").mkdir(exist_ok=True)
                (cwd / "newdir" / "added.txt").write_text("dirty\n")
                (cwd / "doc.txt").write_text("BROKEN\n")
                return Output(1, b"", 5, False, False, b"Applied patch to 'doc.txt' with conflicts.\n")
            return real_run(argv, cwd, **kwargs)

        with mock_patch("alloy.worktree.run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "自动回滚"):
                apply_patch_3way(self.repo, new_patch)
        self.assertFalse((self.repo / "newdir" / "added.txt").exists())
        self.assertEqual((self.repo / "doc.txt").read_text(), "CONFLICT1\nline2\nline3\nLINE4\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
