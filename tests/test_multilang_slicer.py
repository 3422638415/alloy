from alloy.models import SliceRequest
from alloy.slicer import build_slice
from support import RepositoryTest


class MultiLangSlicerTests(RepositoryTest):
    def pack(self, *targets, **kw):
        return build_slice(SliceRequest(str(self.repo), list(targets), **kw))

    def test_js_ts_arrow_function_template_braces_dependencies_callers_and_tests(self):
        self.write(
            "src/util.ts",
            "export interface FormatOptions {\n"
            "  prefix: string;\n"
            "}\n\n"
            "export function formatLabel(name: string, opts: FormatOptions): string {\n"
            "  const secretBody = `内部实现细节 { } }`;\n"
            "  return `${opts.prefix}:${name}:${secretBody}`;\n"
            "}\n\n"
            "export const doubleValue = (n: number): number => n * 2;\n",
        )
        self.write(
            "src/service.ts",
            "import { formatLabel, FormatOptions, doubleValue } from './util';\n\n"
            "export const buildBanner = (user: string, count: number): string => {\n"
            "  // 注释中的干扰花括号 } } {\n"
            "  /* 块注释干扰 { } */\n"
            "  const fake = \"字符串花括号 } { }\";\n"
            "  const pattern = /\\{[0-9]{1,3}\\}/g;\n"
            "  const tpl = `模板伪花括号 } { ${ { nested: `内层 } ${doubleValue(count)}` }.nested } 结尾 {`;\n"
            "  const opts: FormatOptions = { prefix: 'OK' };\n"
            "  return `${formatLabel(user, opts)}:${tpl}:${pattern.source}`;\n"
            "};\n\n"
            "export class Greeter {\n"
            "  greet(name: string): string {\n"
            "    return buildBanner(name, 3);\n"
            "  }\n"
            "}\n\n"
            "export function unrelatedHuge() {\n"
            + ("  const pad = 'x';\n" * 80)
            + "  return pad;\n"
            "}\n",
        )
        self.write(
            "src/client.ts",
            "import { buildBanner } from './service';\n"
            + ("// 前置上下文\n" * 6)
            + "const header = buildBanner('alice', 2);\n"
            + ("// 后置上下文\n" * 6),
        )
        self.write(
            "src/service.test.ts",
            "import { buildBanner } from './service';\n"
            "test('buildBanner renders', () => {\n"
            "  expect(buildBanner('a', 1)).toContain('OK');\n"
            "});\n",
        )
        self.commit("新增 TypeScript 示例模块")

        pack = self.pack("src/service.ts:buildBanner")
        by_kind: dict[str, list] = {}
        for sec in pack.sections:
            by_kind.setdefault(sec.kind, []).append(sec)

        # 精确起止行：包含完整箭头函数（未被模板/注释/正则中的花括号提前截断），不包含后续 Greeter / unrelatedHuge
        target_text = by_kind["target"][0].text
        self.assertIn("const tpl =", target_text)
        self.assertIn("return `${formatLabel(user, opts)}", target_text)
        self.assertNotIn("class Greeter", target_text)
        self.assertNotIn("unrelatedHuge", target_text)

        # 下游依赖签名：包含 formatLabel / doubleValue / FormatOptions 签名，不展开 formatLabel 实现体
        dep_text = "\n".join(s.text for s in by_kind.get("dependency", []))
        self.assertIn("export function formatLabel", dep_text)
        self.assertIn("doubleValue", dep_text)
        self.assertNotIn("内部实现细节", dep_text)

        # 上游调用点（±5 行）与关联测试签名
        caller_text = "\n".join(s.text for s in by_kind.get("caller", []))
        self.assertIn("buildBanner('alice', 2)", caller_text)
        self.assertEqual(caller_text.count("// 前置上下文"), 5)
        self.assertEqual(caller_text.count("// 后置上下文"), 5)
        test_text = "\n".join(s.text for s in by_kind.get("test", []))
        self.assertIn("test('buildBanner renders'", test_text)

        # 压缩率与双预算校验
        self.assertGreater(pack.saving_ratio, 0.2)
        tight = self.pack("src/service.ts:buildBanner", max_chars=300, token_budget=60)
        self.assertTrue(tight.truncated)
        self.assertLessEqual(len(tight.to_markdown()), 240)
        self.assertLessEqual(tight.sliced_tokens, 60)

        # 类方法与单表达式箭头函数均可直接按符号切片
        method_pack = self.pack("src/service.ts:Greeter.greet")
        self.assertIn("greet(name: string)", method_pack.sections[0].text)
        self.assertNotIn("unrelatedHuge", method_pack.sections[0].text)
        expr_pack = self.pack("src/util.ts:doubleValue")
        self.assertIn("n * 2", expr_pack.sections[0].text)

    def test_swift_struct_extension_nested_comments_raw_string_and_callers(self):
        self.write(
            "Sources/Helper.swift",
            "public func clampUnit(_ value: Double) -> Double {\n"
            "    let hidden = \"实现细节内部字符串\"\n"
            "    _ = hidden\n"
            "    return max(0.0, min(1.0, value))\n"
            "}\n",
        )
        self.write(
            "Sources/Point.swift",
            "public struct Point {\n"
            "    public var x: Double\n"
            "    public var y: Double\n\n"
            "    /* 外层注释 /* 嵌套注释干扰 } { */ 外层闭合 */\n"
            "    public func normalizedSum() -> Double {\n"
            "        let raw = #\"原始字符串花括号 } { \\#(x)\"#\n"
            "        _ = raw\n"
            "        return clampUnit(x + y)\n"
            "    }\n"
            "}\n\n"
            "extension Point {\n"
            "    public func scale(_ factor: Double) -> Point {\n"
            "        return Point(x: x * factor, y: y * factor)\n"
            "    }\n"
            "}\n\n"
            "func unrelatedSwift() {\n"
            + ("    let pad = 1\n" * 60)
            + "}\n",
        )
        self.write(
            "Sources/App.swift",
            "// 头部\n" * 6
            + "func runApp(p: Point) -> Double {\n"
            + "    return p.normalizedSum()\n"
            + "}\n"
            + "// 尾部\n" * 6,
        )
        self.write(
            "Tests/PointTests.swift",
            "final class PointTests {\n"
            "    func testNormalizedSum() {\n"
            "        let _ = Point(x: 0.4, y: 0.4).normalizedSum()\n"
            "    }\n"
            "}\n",
        )
        self.commit("新增 Swift 示例模块")

        pack = self.pack("Sources/Point.swift:Point.normalizedSum")
        by_kind: dict[str, list] = {}
        for sec in pack.sections:
            by_kind.setdefault(sec.kind, []).append(sec)

        target_text = by_kind["target"][0].text
        self.assertIn("public func normalizedSum()", target_text)
        self.assertIn("return clampUnit(x + y)", target_text)
        self.assertNotIn("unrelatedSwift", target_text)

        dep_text = "\n".join(s.text for s in by_kind.get("dependency", []))
        self.assertIn("public func clampUnit", dep_text)
        self.assertNotIn("实现细节内部字符串", dep_text)

        caller_text = "\n".join(s.text for s in by_kind.get("caller", []))
        self.assertIn("p.normalizedSum()", caller_text)

        test_text = "\n".join(s.text for s in by_kind.get("test", []))
        self.assertIn("func testNormalizedSum()", test_text)

        # extension 中的方法也能通过 Point.scale 精准定位
        ext_pack = self.pack("Sources/Point.swift:Point.scale")
        self.assertIn("func scale(_ factor: Double)", ext_pack.sections[0].text)
        self.assertNotIn("normalizedSum", ext_pack.sections[0].text)

    def test_cpp_namespace_class_raw_string_and_double_colon_target(self):
        self.write(
            "include/ops.hpp",
            "#pragma once\n"
            "namespace geo {\n"
            "double squareSum(double a, double b);\n"
            "}\n",
        )
        self.write(
            "src/ops.cpp",
            '#include "ops.hpp"\n'
            "namespace geo {\n"
            "double squareSum(double a, double b) {\n"
            "    const char* secret = \"cpp实现体内部\";\n"
            "    (void)secret;\n"
            "    return a * a + b * b;\n"
            "}\n"
            "}\n",
        )
        self.write(
            "src/vec2.hpp",
            '#include "ops.hpp"\n'
            "namespace geo::math {\n"
            "class Vec2 {\n"
            "public:\n"
            "    double x;\n"
            "    double y;\n"
            "    double lengthSq() const {\n"
            '        const char* raw = R"delim( 原始字符串花括号 } } { )delim";\n'
            "        (void)raw;\n"
            "        return geo::squareSum(x, y);\n"
            "    }\n"
            "};\n"
            "}\n\n"
            "int unrelatedCpp() {\n"
            + ("    int pad = 0;\n" * 60)
            + "    return pad;\n"
            "}\n",
        )
        self.write(
            "src/main.cpp",
            '#include "vec2.hpp"\n'
            + ("// 前\n" * 6)
            + "double measure(const geo::math::Vec2& v) {\n"
            + "    return v.lengthSq();\n"
            + "}\n"
            + ("// 后\n" * 6),
        )
        self.commit("新增 C++ 示例模块")

        # 支持 :: 或 . 作为限定符
        pack = self.pack("src/vec2.hpp:geo::math::Vec2::lengthSq")
        by_kind: dict[str, list] = {}
        for sec in pack.sections:
            by_kind.setdefault(sec.kind, []).append(sec)

        target_text = by_kind["target"][0].text
        self.assertIn("double lengthSq() const", target_text)
        self.assertIn("return geo::squareSum(x, y);", target_text)
        self.assertNotIn("unrelatedCpp", target_text)

        dep_text = "\n".join(s.text for s in by_kind.get("dependency", []))
        self.assertIn("squareSum", dep_text)
        self.assertNotIn("cpp实现体内部", dep_text)

        caller_text = "\n".join(s.text for s in by_kind.get("caller", []))
        self.assertIn("v.lengthSq()", caller_text)

        # 整个 namespace 或 class 也可直接定位
        cls_pack = self.pack("src/vec2.hpp:geo.math.Vec2")
        self.assertIn("class Vec2", cls_pack.sections[0].text)
        self.assertNotIn("unrelatedCpp", cls_pack.sections[0].text)

        # 不存在的符号或不支持的扩展名报错
        with self.assertRaises(ValueError):
            self.pack("src/vec2.hpp:geo.math.Missing")
        self.write("notes.txt", "hello")
        with self.assertRaises(ValueError):
            self.pack("notes.txt")

    def test_asi_jsx_out_of_line_cpp_method_unbalanced_and_symlink_guards(self):
        # 无分号 JSX/MJS 箭头函数、类外 C++ 成员函数定义与损坏花括号容错
        self.write(
            "ui/Widget.jsx",
            "import React from 'react'\n"
            "const version = 1\n"
            "export const Badge = ({ text }) => {\n"
            "  return `<span>${text} { }</span>`\n"
            "}\n",
        )
        self.write(
            "cpp/vec.cpp",
            "namespace geo {\n"
            "double Vec2::norm() const {\n"
            "  return x + y;\n"
            "}\n"
            "}\n",
        )
        self.write("cpp/broken.cpp", "int broken() {\n  return 1;\n")
        self.commit("新增 JSX 与类外 C++ 定义")

        jsx_pack = self.pack("ui/Widget.jsx:Badge")
        self.assertIn("export const Badge", jsx_pack.sections[0].text)
        self.assertNotIn("import React", jsx_pack.sections[0].text)

        cpp_pack = self.pack("cpp/vec.cpp:geo::Vec2::norm")
        self.assertIn("double Vec2::norm() const", cpp_pack.sections[0].text)

        # 花括号未闭合的文件整文件切片不崩溃并附带告警
        broken_pack = self.pack("cpp/broken.cpp")
        self.assertIn("int broken()", broken_pack.sections[0].text)
        self.assertTrue(any("未完全平衡" in w for w in broken_pack.warnings))

        # 多语言切片同样拦截符号链接与越界路径
        (self.root / "outside.ts").write_text("export const secret = () => 1;\n")
        (self.repo / "link.ts").symlink_to(self.root / "outside.ts")
        for bad in ("../outside.ts", "link.ts"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.pack(bad)
