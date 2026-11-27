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
