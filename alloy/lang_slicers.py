"""多语言轻量符号切片器：支持 JS/TS、Swift 与 C/C++ 的词法剥离与花括号层级平衡定位。"""

from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
import re

from .models import Section

LANG_FAMILIES: dict[str, str] = {
    ".js": "js_ts",
    ".jsx": "js_ts",
    ".ts": "js_ts",
    ".tsx": "js_ts",
    ".mjs": "js_ts",
    ".swift": "swift",
    ".c": "c_cpp",
    ".cc": "c_cpp",
    ".cpp": "c_cpp",
    ".h": "c_cpp",
    ".hpp": "c_cpp",
}

SUPPORTED_EXTENSIONS = frozenset(LANG_FAMILIES)

_JS_CONTROL = frozenset({
    "if", "else", "for", "while", "do", "switch", "case", "catch", "finally",
    "try", "with", "return", "throw", "typeof", "delete", "void", "new", "await", "yield",
})
_SWIFT_CONTROL = frozenset({
    "if", "else", "for", "while", "repeat", "switch", "case", "guard", "catch",
    "do", "defer", "return", "throw", "where", "in", "as", "is",
})
_CPP_CONTROL = frozenset({
    "if", "else", "for", "while", "do", "switch", "case", "catch", "try",
    "return", "throw", "sizeof", "alignof", "decltype", "static_assert",
    "typeof", "co_await", "co_return", "co_yield", "new", "delete",
})
_JS_REGEX_PREV = frozenset("=([,:;!&|?{}~+-*%^")
_JS_REGEX_KEYWORDS = frozenset({"return", "case", "throw", "typeof", "in", "of", "await", "yield", "delete", "void"})


def language_family(path: str | Path) -> str | None:
    return LANG_FAMILIES.get(Path(path).suffix.lower())


def _mask_span(chars: list[str], start: int, end: int) -> None:
    """将指定区间内除换行符以外的字符替换为空格，严格保持行号与字符偏移一致。"""
    for idx in range(start, end):
        if chars[idx] != "\n":
            chars[idx] = " "


def _is_js_regex_start(text: str, pos: int) -> bool:
    """启发式判断 JS/TS 中的 '/' 是否为正则字面量起始。"""
    j = pos - 1
    while j >= 0 and text[j] in " \t\r\n":
        j -= 1
    if j < 0:
        return True
    ch = text[j]
    if ch in _JS_REGEX_PREV:
        return True
    if ch.isalnum() or ch in "_$":
        k = j
        while k >= 0 and (text[k].isalnum() or text[k] in "_$"):
            k -= 1
        word = text[k + 1 : j + 1]
        return word in _JS_REGEX_KEYWORDS
    return False


def _mask_js_ts(text: str) -> str:
    n = len(text)
    out = list(text)
    i = 0
    # template_stack 每一项记录当前 ${...} 插值内部嵌套的普通花括号层数
    template_stack: list[int] = []
    in_template = False

    while i < n:
        ch = text[i]
        if in_template:
            if ch == "\\" and i + 1 < n:
                _mask_span(out, i, i + 2)
                i += 2
                continue
            if ch == "`":
                out[i] = " "
                in_template = False
                i += 1
                continue
            if ch == "$" and i + 1 < n and text[i + 1] == "{":
                out[i] = " "
                out[i + 1] = " "
                template_stack.append(0)
                in_template = False
                i += 2
                continue
            if ch != "\n":
                out[i] = " "
            i += 1
            continue

        # 单行注释
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            start = i
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            _mask_span(out, start, i)
            continue

        # 块注释
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            start = i
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            _mask_span(out, start, i)
            continue

        # 正则字面量
        if ch == "/" and _is_js_regex_start(text, i):
            j = i + 1
            in_class = False
            closed = False
            while j < n and text[j] != "\n":
                c = text[j]
                if c == "\\":
                    j += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    closed = True
                    j += 1
                    while j < n and text[j].isalpha():
                        j += 1
                    break
                j += 1
            if closed:
                _mask_span(out, i, j)
                i = j
                continue

        # 单引号 / 双引号字符串
        if ch in ("'", '"'):
            quote = ch
            start = i
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                if text[i] == "\n":
                    break
                i += 1
            _mask_span(out, start, i)
            continue

        # 模板字面量
        if ch == "`":
            out[i] = " "
            in_template = True
            i += 1
            continue

        if template_stack:
            if ch == "{":
                template_stack[-1] += 1
            elif ch == "}":
                if template_stack[-1] == 0:
                    template_stack.pop()
                    out[i] = " "
                    in_template = True
                    i += 1
                    continue
                template_stack[-1] -= 1

        i += 1

    return "".join(out)


def _mask_swift(text: str) -> str:
    n = len(text)
    out = list(text)
    i = 0
    # interp_stack 存储 (hashes, is_multiline, paren_depth)
    interp_stack: list[list] = []
    str_mode: tuple[int, bool] | None = None

    while i < n:
        ch = text[i]
        if str_mode is not None:
            hashes, multiline = str_mode
            delim = '"""' if multiline else '"'
            # 字符串插值 \#*(...)
            if ch == "\\":
                if text.startswith("#" * hashes + "(", i + 1):
                    end_seq = i + 1 + hashes + 1
                    _mask_span(out, i, end_seq)
                    interp_stack.append([hashes, multiline, 1])
                    str_mode = None
                    i = end_seq
                    continue
                if hashes == 0 and i + 1 < n:
                    _mask_span(out, i, i + 2)
                    i += 2
                    continue
            if text.startswith(delim + "#" * hashes, i):
                end_seq = i + len(delim) + hashes
                _mask_span(out, i, end_seq)
                str_mode = None
                i = end_seq
                continue
            if ch != "\n":
                out[i] = " "
            i += 1
            continue

        # 单行注释
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            start = i
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            _mask_span(out, start, i)
            continue

        # Swift 支持嵌套块注释 /* ... /* ... */ ... */
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            start = i
            depth = 1
            i += 2
            while i < n and depth > 0:
                if i + 1 < n and text[i] == "/" and text[i + 1] == "*":
                    depth += 1
                    i += 2
                elif i + 1 < n and text[i] == "*" and text[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            _mask_span(out, start, i)
            continue

        # 原始字符串 #"..."# 或 #"""..."""# 或普通字符串
        if ch == "#" or ch == '"':
            j = i
            while j < n and text[j] == "#":
                j += 1
            hashes = j - i
            if j < n and text[j] == '"':
                multiline = text.startswith('"""', j)
                end_open = j + (3 if multiline else 1)
                _mask_span(out, i, end_open)
                str_mode = (hashes, multiline)
                i = end_open
                continue

        if interp_stack:
            if ch == "(":
                interp_stack[-1][2] += 1
            elif ch == ")":
                interp_stack[-1][2] -= 1
                if interp_stack[-1][2] == 0:
                    hashes, multiline, _ = interp_stack.pop()
                    out[i] = " "
                    str_mode = (hashes, multiline)
                    i += 1
                    continue

        i += 1

    return "".join(out)


def _mask_c_cpp(text: str) -> str:
    n = len(text)
    out = list(text)
    i = 0
    while i < n:
        ch = text[i]
        # 单行注释（含行尾续行符 \）
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            start = i
            i += 2
            while i < n:
                if text[i] == "\\" and i + 1 < n and text[i + 1] == "\n":
                    i += 2
                    continue
                if text[i] == "\n":
                    break
                i += 1
            _mask_span(out, start, i)
            continue

        # 块注释
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            start = i
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            _mask_span(out, start, i)
            continue

        # C++ 原始字符串 R"delim(...)delim"
        raw_match = None
        if ch in ("R", "u", "U", "L"):
            raw_match = re.match(r'(?:u8|u|U|L)?R"([^()\s\\]{0,16})\(', text[i:])
        if raw_match:
            delim = raw_match.group(1)
            start = i
            end_marker = f'){delim}"'
            body_start = i + raw_match.end()
            close_idx = text.find(end_marker, body_start)
            i = n if close_idx == -1 else close_idx + len(end_marker)
            _mask_span(out, start, i)
            continue

        # 普通字符串与字符字面量
        if ch in ('"', "'"):
            quote = ch
            start = i
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                if text[i] == "\n":
                    break
                i += 1
            _mask_span(out, start, i)
            continue

        i += 1

    return "".join(out)


def mask_source(text: str, family: str) -> str:
    """按语言家族剥离注释、字符串与模板字面量干扰，保持字符偏移与行号严格一致。"""
    if family == "js_ts":
        return _mask_js_ts(text)
    if family == "swift":
        return _mask_swift(text)
    if family == "c_cpp":
        return _mask_c_cpp(text)
    return text


def _line_starts(text: str) -> list[int]:
    starts = [0]
    pos = text.find("\n")
    while pos != -1:
        starts.append(pos + 1)
        pos = text.find("\n", pos + 1)
    return starts


def _offset_to_line(starts: list[int], offset: int) -> int:
    return bisect_right(starts, max(0, offset))


def _brace_pairs(masked: str) -> tuple[dict[int, int], bool]:
    """扫描已掩码源码中的花括号配对表，返回 ({偏移: }偏移, 是否全部平衡)。"""
    stack: list[int] = []
    pairs: dict[int, int] = {}
    balanced = True
    for idx, ch in enumerate(masked):
        if ch == "{":
            stack.append(idx)
        elif ch == "}":
            if stack:
                pairs[stack.pop()] = idx
            else:
                balanced = False
    if stack:
        balanced = False
    return pairs, balanced


@dataclass
class SymbolDef:
    scope: tuple[str, ...]
    kind: str
    start_line: int
    end_line: int
    signature: str
    body_start: int
    body_end: int
    is_declaration_only: bool = False


def _clean_signature(raw: str, *, block: bool = True) -> str:
    lines = [line.rstrip() for line in raw.splitlines() if line.strip()]
    sig = "\n".join(lines).strip()
    sig = re.sub(r"\s*\{$", "", sig).rstrip()
    if block:
        return f"{sig} {{ ... }}"
    return sig if sig.endswith(";") else sig + ";"


def _trim_header_start(masked: str, raw: str, seg_start: int, seg_end: int, family: str) -> int:
    """精确定位声明头起始偏移，排除前置 import / #include / 无分号独立语句，保留紧贴装饰器或 template。"""
    chunk = masked[seg_start:seg_end]
    # 找到最后一个非空白字符
    stripped_right = chunk.rstrip()
    if not stripped_right:
        return seg_start

    # 从后向前按行分析声明起始边界
    lines_with_offsets: list[tuple[int, str, str]] = []
    cursor = seg_start
    for part in chunk.splitlines(keepends=True):
        m_line = part
        r_line = raw[cursor : cursor + len(part)]
        lines_with_offsets.append((cursor, m_line, r_line))
        cursor += len(part)
    if not lines_with_offsets:
        return seg_start

    # 跳过末尾纯空白行
    end_idx = len(lines_with_offsets) - 1
    while end_idx > 0 and not lines_with_offsets[end_idx][1].strip():
        end_idx -= 1

    # 检查括号平衡，确保多行签名被完整包含
    paren_balance = 0
    angle_balance = 0
    start_idx = end_idx
    for idx in range(end_idx, -1, -1):
        m_text = lines_with_offsets[idx][1].strip()
        r_text = lines_with_offsets[idx][2].strip()
        if not m_text:
            # 遇到空行且括号已平衡则在此停下
            if paren_balance == 0 and angle_balance == 0 and idx < end_idx:
                break
            continue
        if m_text.startswith("#") and family == "c_cpp":
            break
        if family in ("js_ts", "swift") and re.match(r"^(?:import|package)\b", m_text):
            break
        if family == "c_cpp" and re.match(r"^(?:public|private|protected)\s*:$", m_text):
            break

        start_idx = idx
        # 剔除箭头与移位/比较运算符，避免把 => / -> 误算作未闭合泛型尖括号
        scan_text = re.sub(r"=>|->|>=|<=|>>|<<", "  ", m_text)
        for ch in reversed(scan_text):
            if ch == ")":
                paren_balance += 1
            elif ch == "(":
                paren_balance = max(0, paren_balance - 1)
            elif ch == ">":
                angle_balance += 1
            elif ch == "<":
                angle_balance = max(0, angle_balance - 1)

        # 若当前行本身已明确以声明关键字开头，继续向上吸纳装饰器 / template 行后停止
        if paren_balance == 0 and angle_balance == 0:
            is_decl_head = False
            if family == "js_ts" and re.match(
                r"^(?:export\b|default\b|async\b|function\b|class\b|abstract\b|interface\b|type\b|enum\b|"
                r"const\b|let\b|var\b|public\b|private\b|protected\b|static\b|readonly\b|override\b|get\b|set\b)",
                m_text,
            ):
                is_decl_head = True
            elif family == "swift" and re.match(
                r"^(?:public\b|private\b|fileprivate\b|internal\b|open\b|final\b|static\b|class\b|"
                r"mutating\b|nonmutating\b|override\b|convenience\b|required\b|func\b|struct\b|actor\b|"
                r"enum\b|protocol\b|extension\b|init\b|deinit\b)",
                m_text,
            ):
                is_decl_head = True
            elif family == "c_cpp" and re.match(
                r"^(?:template\b|namespace\b|class\b|struct\b|enum\b|static\b|inline\b|virtual\b|"
                r"constexpr\b|extern\b|explicit\b|friend\b)",
                m_text,
            ):
                is_decl_head = True

            if is_decl_head:
                # 向上吸纳紧贴的装饰器/注解/template 行
                probe = idx - 1
                while probe >= 0:
                    prev_m = lines_with_offsets[probe][1].strip()
                    prev_r = lines_with_offsets[probe][2].strip()
                    if not prev_m and not prev_r:
                        break
                    if (prev_r.startswith("@")
                            or (family == "c_cpp" and re.match(r"^(?:template\s*<|\[\[)", prev_m))):
                        start_idx = probe
                        probe -= 1
                        continue
                    break
                break
            # 若上一行像是无分号独立语句（例如 JS/Swift 的 `const x = 1` 或 `foo()`），在此停止
            if idx > 0:
                prev_m = lines_with_offsets[idx - 1][1].strip()
                if family in ("js_ts", "swift") and prev_m and not prev_m.endswith((",", "=>", ":", "->", "\\", "(")):
                    if not prev_m.startswith("@"):
                        break

    # 跳过所选起始行中的前导空白与 C++ 访问标签
    pos = lines_with_offsets[start_idx][0]
    while pos < seg_end and raw[pos] in " \t\r\n":
        pos += 1
    return pos


def _strip_cpp_access_label(header: str) -> str:
    return re.sub(r"^\s*(?:public|private|protected)\s*:\s*", "", header).strip()


def _parse_cpp_func_name(header: str) -> str | None:
    """从 C/C++ 函数声明头提取函数名（支持 Class::method、~Destructor 与构造函数初始化列表）。"""
    clean = _strip_cpp_access_label(header)
    if not clean or clean.startswith("#"):
        return None
    # 找到最外层参数列表：若存在 `:`（成员初始化列表），先定位到 `)` 之前
    # 扫描最顶层的 `(` 与对应 `)`
    depth_angle = 0
    depth_paren = 0
    candidates: list[tuple[int, int]] = []
    start_paren = -1
    for idx, ch in enumerate(clean):
        if ch == "<":
            depth_angle += 1
        elif ch == ">" and depth_angle > 0:
            depth_angle -= 1
        elif ch == "(" and depth_angle == 0:
            if depth_paren == 0:
                start_paren = idx
            depth_paren += 1
        elif ch == ")" and depth_angle == 0 and depth_paren > 0:
            depth_paren -= 1
            if depth_paren == 0 and start_paren != -1:
                candidates.append((start_paren, idx))
                start_paren = -1
    if not candidates:
        return None

    # 跳过属性/模板里的括号（如 __attribute__((...))、alignas(...)），选择主函数参数列表
    chosen_open = None
    for open_idx, close_idx in candidates:
        before = clean[:open_idx].rstrip()
        if re.search(r"\b(?:alignas|__attribute__|decltype|noexcept|requires)$", before):
            continue
        chosen_open = open_idx
        break
    if chosen_open is None:
        return None

    prefix = clean[:chosen_open].rstrip()
    # 允许 C++ 运算符重载 operator+= 等暂不做特殊拼接，聚焦常规函数/方法/构造/析构
    m = re.search(r"([A-Za-z_~][A-Za-z0-9_~]*(?:::[A-Za-z_~][A-Za-z0-9_~]*)*)$", prefix)
    if not m:
        return None
    name = m.group(1)
    leaf = name.split("::")[-1]
    if leaf in _CPP_CONTROL:
        return None
    return name


def _merge_qualified_scope(scope: tuple[str, ...], qualified: str) -> tuple[str, ...]:
    parts = tuple(p for p in qualified.split("::") if p)
    if not parts:
        return scope
    # 若 qualified 已包含当前 scope 末尾重叠，避免重复拼接
    for overlap in range(min(len(scope), len(parts)), 0, -1):
        if scope[-overlap:] == parts[:overlap]:
            return scope + parts[overlap:]
    return scope + parts


def _match_block_header(family: str, header_masked: str, container_kind: str | None) -> tuple[str, str, bool] | None:
    """识别带花括号的代码块头部，返回 (kind, name_or_qualified, should_recurse) 或 None。"""
    h = header_masked.strip()
    if not h:
        return None

    if family == "js_ts":
        # 1. class
        m = re.match(r"^(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)\b", h)
        if m:
            return "class", m.group(1), True
        # 2. interface
        m = re.match(r"^(?:export\s+(?:default\s+)?)?interface\s+([A-Za-z_$][A-Za-z0-9_$]*)\b", h)
        if m:
            return "interface", m.group(1), False
        # 3. enum
        m = re.match(r"^(?:export\s+(?:default\s+)?)?(?:const\s+)?enum\s+([A-Za-z_$][A-Za-z0-9_$]*)\b", h)
        if m:
            return "enum", m.group(1), False
        # 4. type Foo = { ... }
        m = re.match(r"^(?:export\s+)?type\s+([A-Za-z_$][A-Za-z0-9_$]*)\b[\s\S]*=\s*$", h)
        if m:
            return "type", m.group(1), False
        # 5. function foo(...)
        m = re.match(r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[\s\S]*?>)?\s*\(", h)
        if m:
            return "function", m.group(1), False
        # 6. 箭头函数或函数表达式：const foo = (...) => { ... } / const foo = function(...) { ... }
        m = re.match(r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b", h)
        if m and "=" in h:
            rhs = h.split("=", 1)[1].strip()
            if rhs.endswith("=>") or re.match(r"^(?:async\s+)?function\b", rhs):
                return "function", m.group(1), False
        # 7. 类方法
        if container_kind == "class":
            cleaned = re.sub(
                r"^(?:(?:public|private|protected|static|async|readonly|override|declare|get|set)\s+)+",
                "",
                h,
            )
            m = re.match(r"^([A-Za-z_$#][A-Za-z0-9_$]*)\s*(?:<[\s\S]*?>)?\s*\(", cleaned)
            if m and m.group(1) not in _JS_CONTROL:
                return "method", m.group(1), False
        return None

    if family == "swift":
        # 1. 类型 / 容器定义（排除 `class func` / `class var`）
        m = re.search(r"\b(struct|actor|enum|protocol|extension)\s+([A-Za-z_][A-Za-z0-9_.]*)", h)
        if m:
            return m.group(1), m.group(2), True
        m = re.search(r"\bclass\s+(?!(?:func|var|let|subscript)\b)([A-Za-z_][A-Za-z0-9_.]*)", h)
        if m:
            return "class", m.group(1), True
        # 2. 函数 / 方法
        m = re.search(r"\bfunc\s+([A-Za-z_][A-Za-z0-9_]*)", h)
        if m:
            return ("method" if container_kind else "function"), m.group(1), False
        # 3. 构造 / 析构
        m = re.search(r"\b(init\??|deinit)\b", h)
        if m and container_kind:
            return "method", m.group(1).rstrip("?"), False
        return None

    if family == "c_cpp":
        clean = _strip_cpp_access_label(h)
        # 1. namespace
        m = re.match(r"^(?:inline\s+)?namespace(?:\s+([A-Za-z_][A-Za-z0-9_:]*))?\s*$", clean)
        if m:
            return "namespace", m.group(1) or "", True
        # 2. class / struct / enum（排除函数返回类型如 `struct Foo make_foo(...)`）
        if "(" not in clean:
            m = re.search(
                r"\b(class|struct|enum(?:\s+(?:class|struct))?)\s+(?:final\s+)?([A-Za-z_][A-Za-z0-9_:]*)",
                clean,
            )
            if m:
                kind_word = m.group(1).split()[0]
                return kind_word, m.group(2), kind_word in ("class", "struct")
        # 3. 函数或成员方法定义
        func_name = _parse_cpp_func_name(clean)
        if func_name:
            return ("method" if container_kind in ("class", "struct") else "function"), func_name, False
        return None

    return None


def _match_semicolon_stmt(family: str, stmt_masked: str, container_kind: str | None) -> tuple[str, str] | None:
    """识别无花括号的顶层符号（如 JS/TS 单表达式箭头函数、类型别名，或 C/C++ 头文件函数原型）。"""
    s = stmt_masked.strip()
    if not s:
        return None
    if family == "js_ts":
        m = re.match(r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b", s)
        if m and "=" in s:
            rhs = s.split("=", 1)[1]
            if "=>" in rhs:
                return "function", m.group(1)
        m = re.match(r"^(?:export\s+)?type\s+([A-Za-z_$][A-Za-z0-9_$]*)\b[\s\S]*=", s)
        if m:
            return "type", m.group(1)
        return None
    if family == "c_cpp":
        clean = _strip_cpp_access_label(s)
        if "=" in clean and not re.search(r"=\s*(?:0|default|delete)\s*$", clean):
            return None
        if "(" in clean and clean.endswith((")", "const", "noexcept", "override", "final", "0", "default", "delete")):
            # 要求声明前至少有返回类型或修饰符，排除普通调用语句 foo(a);
            name = _parse_cpp_func_name(clean)
            if name:
                prefix_before_name = clean[: clean.find(name)].strip()
                if prefix_before_name or name.startswith("~") or "::" in name:
                    return ("method" if container_kind in ("class", "struct") else "function"), name
        return None
    return None


class MultiLangSource:
    """单个多语言源码文件的轻量词法与符号表视图。"""

    def __init__(self, path: str, text: str, family: str):
        self.path = path
        self.text = text
        self.family = family
        self.lines = text.splitlines(keepends=True)
        self.starts = _line_starts(text)
        self.defs: dict[tuple[str, ...], SymbolDef] = {}
        self.imports: set[str] = set()
        # 压缩产物仍可按文件切片；避免对巨型单行执行声明与调用点正则。
        if any(len(line) > 16384 for line in self.lines):
            self.masked = ""
            self.pairs, self.balanced = {}, False
            self.error = f"{path}：单行超过 16384 字符，仅提供预算内原文"
            return
        self.masked = mask_source(text, family)
        self.pairs, self.balanced = _brace_pairs(self.masked)
        self.imports = self._extract_imports()
        self.error = None if self.balanced else f"{path}：花括号未完全平衡，按尽力模式切片"
        self._scan_scope(0, len(self.masked), (), None)

    def _extract_imports(self) -> set[str]:
        refs: set[str] = set()
        if self.family == "js_ts":
            for m in re.finditer(r"""(?:from\s+|import\s+|require\s*\(\s*)['"]([^'"]+)['"]""", self.text):
                refs.add(m.group(1))
        elif self.family == "c_cpp":
            for m in re.finditer(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]', self.text, re.MULTILINE):
                refs.add(m.group(1))
        return refs

    def _record_symbol(self, scope: tuple[str, ...], sym: SymbolDef) -> None:
        existing = self.defs.get(scope)
        if existing is None:
            self.defs[scope] = sym
            return
        # 完整定义优先覆盖仅声明或 extension 占位
        if existing.is_declaration_only and not sym.is_declaration_only:
            self.defs[scope] = sym
        elif existing.kind == "extension" and sym.kind != "extension":
            self.defs[scope] = sym

    def _scan_scope(self, start: int, end: int, scope: tuple[str, ...], container_kind: str | None, depth: int = 0) -> None:
        if depth >= 64:
            self.error = f"{self.path}：作用域嵌套超过 64 层，已省略深层符号"
            return
        i = start
        seg_start = start
        paren_depth = 0
        bracket_depth = 0
        masked = self.masked
        raw = self.text

        while i < end:
            ch = masked[i]
            if ch == "(":
                paren_depth += 1
                i += 1
                continue
            if ch == ")":
                paren_depth = max(0, paren_depth - 1)
                i += 1
                continue
            if ch == "[":
                bracket_depth += 1
                i += 1
                continue
            if ch == "]":
                bracket_depth = max(0, bracket_depth - 1)
                i += 1
                continue

            if paren_depth == 0 and bracket_depth == 0:
                if ch == ";":
                    stmt_start = _trim_header_start(masked, raw, seg_start, i, self.family)
                    stmt_masked = masked[stmt_start:i]
                    matched = _match_semicolon_stmt(self.family, stmt_masked, container_kind)
                    if matched:
                        kind, name = matched
                        sym_scope = _merge_qualified_scope(scope, name) if self.family == "c_cpp" else (*scope, name)
                        s_line = _offset_to_line(self.starts, stmt_start)
                        e_line = _offset_to_line(self.starts, i)
                        sig = _clean_signature(raw[stmt_start : i + 1], block=False)
                        self._record_symbol(
                            sym_scope,
                            SymbolDef(sym_scope, kind, s_line, e_line, sig, stmt_start, i + 1,
                                      is_declaration_only=(self.family == "c_cpp")),
                        )
                    seg_start = i + 1
                    i += 1
                    continue

                if ch == "{":
                    close = self.pairs.get(i)
                    if close is None or close >= end:
                        close = end - 1
                    header_start = _trim_header_start(masked, raw, seg_start, i, self.family)
                    header_masked = masked[header_start:i]
                    matched = _match_block_header(self.family, header_masked, container_kind)
                    if matched:
                        kind, name, should_recurse = matched
                        if kind == "namespace" and not name:
                            # 匿名 namespace 直接透传当前作用域递归
                            self._scan_scope(i + 1, close, scope, "namespace", depth + 1)
                        else:
                            if self.family == "c_cpp":
                                sym_scope = _merge_qualified_scope(scope, name)
                            elif self.family == "swift" and "." in name:
                                sym_scope = (*scope, *name.split("."))
                            else:
                                sym_scope = (*scope, name)
                            # C++ struct/class 结尾可能紧跟 `;`
                            block_end = close
                            probe = close + 1
                            while probe < end and masked[probe] in " \t":
                                probe += 1
                            if self.family == "c_cpp" and kind in ("class", "struct", "enum") and probe < end and masked[probe] == ";":
                                block_end = probe
                            s_line = _offset_to_line(self.starts, header_start)
                            e_line = _offset_to_line(self.starts, block_end)
                            sig_raw = raw[header_start:i]
                            if kind in ("interface", "enum") and (e_line - s_line) <= 20:
                                sig = self.excerpt(s_line, e_line)
                            else:
                                sig = _clean_signature(sig_raw, block=True)
                            self._record_symbol(
                                sym_scope,
                                SymbolDef(sym_scope, kind, s_line, e_line, sig, i, block_end + 1),
                            )
                            if should_recurse:
                                self._scan_scope(i + 1, close, sym_scope, kind, depth + 1)
                    i = close + 1
                    seg_start = i
                    continue
            i += 1

    def excerpt(self, start: int, end: int) -> str:
        return "".join(self.lines[start - 1 : end]).rstrip("\r\n")

    def line_of(self, offset: int) -> int:
        return _offset_to_line(self.starts, offset)


def _resolve_import_paths(source: MultiLangSource, all_paths: set[str]) -> set[str]:
    """将 import/include 粗略解析到仓库内的匹配路径，用于依赖与调用点消歧。"""
    resolved: set[str] = set()
    base_dir = Path(source.path).parent
    for ref in source.imports:
        if source.family == "js_ts":
            if not ref.startswith("."):
                continue
            cand_base = (base_dir / ref).as_posix()
            # 规范化 ../ 等相对路径段
            parts: list[str] = []
            for p in Path(cand_base).parts:
                if p == ".":
                    continue
                if p == ".." and parts:
                    parts.pop()
                else:
                    parts.append(p)
            norm = "/".join(parts)
            candidates = [norm]
            for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs"):
                candidates.append(norm + ext)
                candidates.append(f"{norm}/index{ext}")
            for cand in candidates:
                if cand in all_paths:
                    resolved.add(cand)
        elif source.family == "c_cpp":
            norm = (base_dir / ref).as_posix()
            if norm in all_paths:
                resolved.add(norm)
            else:
                ref_name = Path(ref).name
                for p in all_paths:
                    if p.endswith("/" + ref) or p == ref or Path(p).name == ref_name:
                        resolved.add(p)
            # 若包含 foo.hpp / foo.h，同时关联同 stem 的实现文件 foo.cpp / foo.c
            stem = Path(ref).stem
            for p in all_paths:
                if Path(p).stem == stem and Path(p).suffix.lower() in (".c", ".cc", ".cpp"):
                    resolved.add(p)
    return resolved


def _is_test_file(path: str, family: str) -> bool:
    p = Path(path)
    name = p.name.lower()
    parts = {part.lower() for part in p.parts}
    if family == "js_ts":
        return (".test." in name or ".spec." in name or "__tests__" in parts
                or "tests" in parts or name.startswith("test_"))
    if family == "swift":
        return name.endswith(("tests.swift", "test.swift")) or "tests" in parts
    if family == "c_cpp":
        return name.startswith("test_") or p.stem.lower().endswith("_test") or "tests" in parts
    return False


def _extract_called_identifiers(masked_slice: str, family: str) -> set[str]:
    """从目标已掩码源码中提取被调用或构造的标识符集合。"""
    control = {"js_ts": _JS_CONTROL, "swift": _SWIFT_CONTROL, "c_cpp": _CPP_CONTROL}[family]
    names: set[str] = set()
    # 函数/方法调用 ident(...) 或 ident<T>(...)
    for m in re.finditer(r"\b([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^()\n;{}]{1,80}>\s*)?\(", masked_slice):
        ident = m.group(1)
        if ident not in control and len(ident) >= 2:
            names.add(ident)
    # new ClassName / 类型实例化
    for m in re.finditer(r"\bnew\s+([A-Za-z_$][A-Za-z0-9_$]*)\b", masked_slice):
        names.add(m.group(1))
    # 作用域限定前缀 Scope::member / Class.member
    for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*(?:::|\.)\s*([A-Za-z_][A-Za-z0-9_]*)", masked_slice):
        left, right = m.group(1), m.group(2)
        if left not in control and len(left) >= 2:
            names.add(left)
        if right not in control and len(right) >= 2:
            names.add(right)
    # 大驼峰类型名引用（结构体/类/接口/协议）
    for m in re.finditer(r"\b([A-Z][A-Za-z0-9_]{1,64})\b", masked_slice):
        names.add(m.group(1))
    return names


def collect_multilang_context(
    sources: dict[str, MultiLangSource],
    selected: set[tuple[str, tuple[str, ...]]],
    ranges: dict[str, list[tuple[int, int]]],
) -> tuple[list[Section], list[Section], list[Section]]:
    """为多语言目标提取同仓下游依赖签名、上游调用点（±5 行）与关联测试签名。"""
    all_paths = set(sources)
    import_map = {path: _resolve_import_paths(src, all_paths) for path, src in sources.items()}

    # 建立按语言家族与末段名称索引的符号表
    by_family_leaf: dict[tuple[str, str], list[tuple[str, tuple[str, ...], SymbolDef]]] = {}
    for path, src in sources.items():
        for scope, sym in src.defs.items():
            by_family_leaf.setdefault((src.family, scope[-1]), []).append((path, scope, sym))

    dependencies: dict[tuple[str, tuple[str, ...]], Section] = {}
    callers: dict[tuple[str, int, int], Section] = {}
    tests: dict[tuple[str, tuple[str, ...]], Section] = {}

    # 1. 下游依赖签名：扫描所有已选目标范围中的符号调用/类型引用
    for target_path, line_spans in ranges.items():
        src = sources.get(target_path)
        if src is None:
            continue
        imported_files = import_map.get(target_path, set())
        for start_line, end_line in line_spans:
            s_off = src.starts[start_line - 1]
            e_off = src.starts[end_line] if end_line < len(src.starts) else len(src.masked)
            called = _extract_called_identifiers(src.masked[s_off:e_off], src.family)
            for ident in sorted(called):
                cands = by_family_leaf.get((src.family, ident), [])
                if not cands:
                    continue
                # 优先级：导入文件 > 同文件 > 同仓唯一匹配（或 Swift 同模块）
                preferred = [c for c in cands if c[0] in imported_files]
                if not preferred:
                    preferred = [c for c in cands if c[0] == target_path]
                if not preferred and (len(cands) == 1 or src.family == "swift"):
                    preferred = cands[:2]
                for other_path, scope, sym in preferred:
                    if (other_path, scope) in selected:
                        continue
                    # 跳过已选目标行范围内部的子符号
                    if other_path == target_path and any(a <= sym.start_line <= b for a, b in line_spans):
                        continue
                    dependencies[(other_path, scope)] = Section(
                        "dependency",
                        f"{other_path}:{'.'.join(scope)}",
                        sym.signature,
                        sym.start_line,
                        sym.end_line,
                    )

    # 2. 上游调用点（±5 行）与关联测试
    selected_by_family: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
    for path, scope in selected:
        src = sources.get(path)
        if src is not None:
            selected_by_family.setdefault(src.family, []).append((path, scope))

    target_stems = {Path(rel).stem.lower() for rel in ranges}

    for src in sources.values():
        family_targets = selected_by_family.get(src.family, [])
        if not family_targets:
            continue
        is_test = _is_test_file(src.path, src.family)
        stem_low = Path(src.path).stem.lower()
        related_test = any(
            stem_low in (f"test_{t}", f"{t}_test", f"{t}.test", f"{t}.spec", f"{t}tests", f"{t}test")
            for t in target_stems
        )
        imported = import_map.get(src.path, set())
        caller_intervals: list[tuple[int, int]] = []

        for t_path, t_scope in family_targets:
            leaf = t_scope[-1]
            if len(leaf) < 2:
                continue
            direct_link = (src.path == t_path) or (t_path in imported) or (src.family == "swift")
            # 非直接导入文件且名称太短，避免误报
            if not direct_link and len(leaf) < 4:
                continue
            pattern = re.compile(rf"(?<![A-Za-z0-9_$]){re.escape(leaf)}(?![A-Za-z0-9_$])")
            t_spans = ranges.get(src.path, [])
            for m in pattern.finditer(src.masked):
                line = src.line_of(m.start())
                if any(a <= line <= b for a, b in t_spans):
                    continue
                # 排除文件自身的符号声明头部行
                line_text = src.masked[src.starts[line - 1] : (src.starts[line] if line < len(src.starts) else len(src.masked))]
                if re.match(r"^\s*(?:import|export\s+\{.*from|#\s*include)\b", line_text):
                    continue
                # 确认为调用、实例化、成员引用或类型使用
                after = src.masked[m.end() : m.end() + 24].lstrip()
                before = src.masked[max(0, m.start() - 16) : m.start()].rstrip()
                looks_like_ref = (
                    after.startswith(("(", "<", ".", "::"))
                    or before.endswith((".", "::", "new", ":", "->"))
                    or (leaf[0].isupper() and bool(re.match(r"^[\s,{)>;&*]", src.masked[m.end() : m.end() + 2])))
                )
                if not looks_like_ref:
                    continue
                related_test = True
                a = max(1, line - 5)
                b = min(len(src.lines), line + 5)
                caller_intervals.append((a, b))

        # 合并同文件重叠的调用点区间
        if caller_intervals:
            caller_intervals.sort()
            merged: list[list[int]] = [[caller_intervals[0][0], caller_intervals[0][1]]]
            for a, b in caller_intervals[1:]:
                if a <= merged[-1][1] + 1:
                    merged[-1][1] = max(merged[-1][1], b)
                else:
                    merged.append([a, b])
            for a, b in merged:
                callers[(src.path, a, b)] = Section("caller", f"{src.path}:{a}-{b}", src.excerpt(a, b), a, b)

        if is_test and related_test:
            for scope, sym in src.defs.items():
                if (src.path, scope) in selected:
                    continue
                if scope[-1].lower().startswith("test"):
                    tests[(src.path, scope)] = Section(
                        "test", f"{src.path}:{'.'.join(scope)}", sym.signature, sym.start_line, sym.end_line
                    )
            # 兼容 JS/TS 的 test("...", ...) / it("...", ...) 无名回调测试
            if src.family == "js_ts" and not any(k[0] == src.path for k in tests):
                for m in re.finditer(r"^\s*(?:test|it)\s*\([^\n]+", src.text, re.MULTILINE):
                    line_no = src.line_of(m.start())
                    sig = m.group(0).strip()
                    tests[(src.path, (f"L{line_no}",))] = Section(
                        "test", f"{src.path}:L{line_no}", sig, line_no, line_no
                    )

    return list(dependencies.values()), list(callers.values()), list(tests.values())
