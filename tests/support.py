import tempfile
import unittest
from pathlib import Path

from alloy.process import run

CLI = Path(__file__).resolve().parents[1] / "alloy_cli.py"


class RepositoryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.data = self.root / "data"
        self.git("init", "-q")
        self.git("config", "user.name", "Alloy")
        self.git("config", "user.email", "test@localhost")
        self.write("main.py", "def answer():\n    return 1\n")
        self.commit("基线")

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def command(self, args, cwd=None, check=True):
        output = run(args, cwd or self.repo, timeout=20, limit=128 * 1024)
        contents = output.data.decode(errors="replace")
        self.assertFalse(output.truncated, "测试夹具的子进程输出超过上限")
        self.assertFalse(output.timed_out, contents)
        if check:
            self.assertEqual(output.code, 0, contents)
        return output.code, contents

    def git(self, *args):
        return self.command(["git", *args])[1].strip()

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
