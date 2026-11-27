// 零外部依赖的 Python 语法高亮与切片交接 Prompt 生成器

const PY_KEYWORDS = new Set([
  "def", "class", "return", "import", "from", "as", "if", "elif", "else",
  "for", "while", "in", "not", "and", "or", "is", "None", "True", "False",
  "try", "except", "finally", "raise", "with", "async", "await", "yield",
  "lambda", "pass", "break", "continue", "assert", "del", "global", "nonlocal", "match", "case",
]);

const PY_BUILTINS = new Set([
  "self", "cls", "int", "str", "float", "bool", "bytes", "dict", "list", "set",
  "tuple", "Path", "Any", "Literal", "len", "range", "enumerate", "zip", "min",
  "max", "sum", "sorted", "isinstance", "super", "property", "staticmethod", "classmethod",
]);

const TOKEN_RE = /(#.*$)|("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(@[A-Za-z_][A-Za-z0-9_.]*)|\b([A-Za-z_][A-Za-z0-9_]*)\b|\b(\d+(?:\.\d+)?)\b/gm;

export function escapeHtml(raw) {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function highlightPythonLine(line) {
  let result = "";
  let lastIndex = 0;
  let expectDefName = false;
  TOKEN_RE.lastIndex = 0;

  let match;
  while ((match = TOKEN_RE.exec(line)) !== null) {
    if (match.index > lastIndex) {
      result += escapeHtml(line.slice(lastIndex, match.index));
    }
    const [full, comment, strLit, decorator, ident, numLit] = match;
    if (comment !== undefined) {
      result += `<span class="tok-com">${escapeHtml(comment)}</span>`;
    } else if (strLit !== undefined) {
      result += `<span class="tok-str">${escapeHtml(strLit)}</span>`;
    } else if (decorator !== undefined) {
      result += `<span class="tok-dec">${escapeHtml(decorator)}</span>`;
    } else if (ident !== undefined) {
      if (expectDefName) {
        result += `<span class="tok-def">${escapeHtml(ident)}</span>`;
        expectDefName = false;
      } else if (PY_KEYWORDS.has(ident)) {
        result += `<span class="tok-kw">${escapeHtml(ident)}</span>`;
        if (ident === "def" || ident === "class") {
          expectDefName = true;
        }
      } else if (PY_BUILTINS.has(ident)) {
        result += `<span class="tok-bi">${escapeHtml(ident)}</span>`;
      } else {
        result += escapeHtml(ident);
      }
    } else if (numLit !== undefined) {
      result += `<span class="tok-num">${escapeHtml(numLit)}</span>`;
    } else {
      result += escapeHtml(full);
    }
    lastIndex = TOKEN_RE.lastIndex;
  }
  if (lastIndex < line.length) {
    result += escapeHtml(line.slice(lastIndex));
  }
  return result || " ";
}

export function renderCodeBlock(text, startLine = 1, isPython = true) {
  const lines = String(text ?? "").split("\n");
  const rows = lines.map((line, idx) => {
    const lineNo = startLine !== null && startLine !== undefined ? startLine + idx : idx + 1;
    const htmlCode = isPython ? highlightPythonLine(line) : (escapeHtml(line) || " ");
    return `<tr><td class="code-ln">${lineNo}</td><td class="code-src">${htmlCode}</td></tr>`;
  }).join("");
  return `<table class="code-table"><tbody>${rows}</tbody></table>`;
}

export const KIND_META = {
  target: { label: "目标源码", cls: "kind-target" },
  stack: { label: "报错堆栈", cls: "kind-stack" },
  dependency: { label: "下游依赖签名", cls: "kind-dependency" },
  caller: { label: "上游调用点", cls: "kind-caller" },
  test: { label: "关联单测", cls: "kind-test" },
  history: { label: "近期提交", cls: "kind-history" },
};

export function buildHandoffPrompt(sliceData) {
  const pct = ((sliceData.saving_ratio || 0) * 100).toFixed(1);
  const targets = (sliceData.query?.targets || []).join(", ");
  return [
    "# Alloy 最小上下文交接任务包",
    "",
    `- **目标仓库**：\`${sliceData.query?.repo_path || ""}\``,
    `- **切片目标**：\`${targets}\``,
    `- **上下文预算**：${sliceData.sliced_tokens} Tokens（相对全仓 ${sliceData.full_repo_tokens} Tokens 已压缩 ${pct}%）`,
    "",
    "## 待执行任务说明",
    "请仅基于下方 AST 最小上下文定位并完成修改，保持最小可行变更并通过相关单元测试：",
    "",
    "---",
    "",
    sliceData.markdown || "",
  ].join("\n");
}
