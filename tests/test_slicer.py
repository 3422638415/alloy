import json

from support import RepositoryTest
from alloy.models import SliceRequest
from alloy.slicer import build_slice


class SliceTests(RepositoryTest):
    def pack(self, *targets, **kw):
        return build_slice(SliceRequest(str(self.repo), list(targets), **kw))

    def test_nested_decorated_target_alias_callers_and_tests(self):
        self.write("pkg/core.py", "from .util import helper as h\nclass Outer:\n    class Inner:\n        @staticmethod\n        def compute(n):\n            return h(n)\n\ndef unrelated(): pass\n")
        self.write("pkg/util.py", 'def helper(n: int = 1):\n    """说明"""\n    return "实现细节"\n')
        self.write("other.py", "def helper(): return '错误同名'\n")
        self.write("client.py", "from pkg.core import Outer as O\n" + "# 前\n"*6 + "O.Inner.compute(1)\n" + "# 后\n"*6)
        self.write("tests/test_core.py", "def test_compute():\n    assert False\n")
        self.commit("第二次")
        self.write("broken.py", "def (")
        self.commit("第三次")
        pack = self.pack("pkg/core.py:Outer.Inner.compute")
        parts = {s.kind: s.text for s in pack.sections}
        self.assertTrue(parts["target"].lstrip().startswith("@staticmethod"))
        self.assertNotIn("unrelated", parts["target"])
        self.assertIn("def helper(n: int", parts["dependency"])
        self.assertIn("说明", parts["dependency"])
        self.assertNotIn("实现细节", parts["dependency"])
        self.assertNotIn("错误同名", pack.to_markdown())
        self.assertEqual(parts["caller"].count("# 前"), 5)
        self.assertEqual(parts["caller"].count("# 后"), 5)
        self.assertIn("def test_compute", parts["test"])
        self.assertNotIn("assert False", parts["test"])
        self.assertEqual(len(parts["history"].splitlines()), 3)
        self.assertEqual(json.loads(pack.to_json())["sections"][0]["kind"], "target")

    def test_budget_counts_headers_and_stack_priority(self):
        self.write("wide.py", "# 长长长\n" * 1000)
        pack = self.pack("main.py:answer", error_stack="栈" * 200, max_chars=150, token_budget=25)
        self.assertIn("return 1", pack.to_markdown())
        self.assertIn("栈", pack.to_markdown())
        self.assertTrue(pack.truncated)
        self.assertLessEqual(len(pack.to_markdown()), 100)
        self.assertLessEqual(pack.sliced_tokens, 25)
        self.assertAlmostEqual(pack.saving_ratio, 1 - pack.sliced_tokens / pack.full_repo_tokens)
        tiny = self.pack("main.py", max_chars=1)
        self.assertLessEqual(len(tiny.to_markdown()), 1)

    def test_syntax_error_file_and_invalid_symbol(self):
        self.write("bad.py", "def (")
        self.assertIn("def (", self.pack("bad.py").to_markdown())
        with self.assertRaises(ValueError):
            self.pack("bad.py:bad")
        with self.assertRaises(ValueError):
            self.pack("main.py:missing")

    def test_reject_escape_and_skip_symlink(self):
        (self.root / "outside.py").write_text("def private(): pass")
        (self.repo / "link.py").symlink_to(self.root / "outside.py")
        for path in ("../outside.py", "link.py"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.pack(path)
        self.assertNotIn("private", self.pack("main.py").to_markdown())

    def test_constructor_method_and_decorator_dependencies(self):
        self.write("ops.py", "def traced(fn): return fn\nclass Count:\n    def value(self): return 3\n")
        self.write("main.py", "from ops import Count, traced\n@traced\ndef answer():\n    return Count().value()\n")
        pack = self.pack("main.py:answer")
        deps = [s.source for s in pack.sections if s.kind == "dependency"]
        self.assertCountEqual(deps, ["ops.py:traced", "ops.py:Count", "ops.py:Count.value"])
