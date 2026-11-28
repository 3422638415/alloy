// 零外部依赖的多语言语法高亮（Python / JS / TS / Swift / C++）与切片交接 Prompt 生成器

const KEYWORDS = new Set([
  // Python
  "def", "class", "return", "import", "from", "as", "if", "elif", "else",
  "for", "while", "in", "not", "and", "or", "is", "None", "True", "False",
  "try", "except", "finally", "raise", "with", "async", "await", "yield",
  "lambda", "pass", "break", "continue", "assert", "match", "case",
  // JS / TS / Swift / C++
  "function", "const", "let", "var", "export", "default", "interface", "type",
  "enum", "implements", "extends", "new", "typeof", "void", "null", "undefined",
  "true", "false", "func", "struct", "actor", "protocol", "extension", "guard",
  "defer", "init", "deinit", "mutating", "public", "private", "protected",
  "internal", "static", "final", "override", "namespace", "template", "typename",
  "constexpr", "inline", "virtual", "auto", "nullptr",
]);

const BUILTINS = new Set([
  "self", "cls", "this", "super", "int", "str", "float", "bool", "bytes",
  "dict", "list", "set", "tuple", "Path", "Any", "Literal", "Promise",
  "Record", "Array", "String", "Int", "Double", "Bool", "std", "size_t",
]);

const TOKEN_RE = /(\/\/.*$|#.*$)|("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)|(@[A-Za-z_][A-Za-z0-9_.]*)|\b([A-Za-z_][A-Za-z0-9_]*)\b|\b(\d+(?:\.\d+)?)\b/gm;

export function escapeHtml(raw) {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function detectFileLanguage(sourceStr = "") {
  const filePart = String(sourceStr).split(":")[0].toLowerCase();
  if (filePart.endsWith(".py")) return "Py";
  if (filePart.endsWith(".ts") || filePart.endsWith(".tsx")) return "TS";
  if (filePart.endsWith(".js") || filePart.endsWith(".jsx") || filePart.endsWith(".mjs")) return "JS";
  if (filePart.endsWith(".swift")) return "Swift";
  if ([".c", ".cc", ".cpp", ".h", ".hpp"].some((ext) => filePart.endsWith(ext))) return "C++";
  return "";
}

export function renderLangBadge(lang) {
  if (!lang) return "";
  const clsMap = {
    Py: "lang-py",
    TS: "lang-ts",
    JS: "lang-js",
    Swift: "lang-swift",
    "C++": "lang-cpp",
  };
  return `<span class="lang-badge ${clsMap[lang] || "lang-code"}">${escapeHtml(lang)}</span>`;
}

export function highlightSourceLine(line) {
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
      } else if (KEYWORDS.has(ident)) {
        result += `<span class="tok-kw">${escapeHtml(ident)}</span>`;
        if (["def", "class", "function", "func", "struct", "interface", "actor"].includes(ident)) {
          expectDefName = true;
        }
      } else if (BUILTINS.has(ident)) {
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

export const highlightPythonLine = highlightSourceLine;

export function renderCodeBlock(text, startLine = 1, isCode = true) {
  const lines = String(text ?? "").split("\n");
  const rows = lines.map((line, idx) => {
    const lineNo = startLine !== null && startLine !== undefined ? startLine + idx : idx + 1;
    const htmlCode = isCode ? highlightSourceLine(line) : (escapeHtml(line) || " ");
    return `<tr><td class="code-ln">${lineNo}</td><td class="code-src">${htmlCode}</td></tr>`;
  }).join("");
  return `<table class="code-table"><tbody>${rows}</tbody></table>`;
}

export const KIND_META = {
  memory: { label: "项目记忆", cls: "kind-memory" },
  target: { label: "目标源码", cls: "kind-target" },
  stack: { label: "报错堆栈", cls: "kind-stack" },
  dependency: { label: "下游依赖签名", cls: "kind-dependency" },
  caller: { label: "上游调用点", cls: "kind-caller" },
  semantic: { label: "语义关联签名", cls: "kind-semantic" },
  test: { label: "关联单测", cls: "kind-test" },
  history: { label: "近期提交", cls: "kind-history" },
};

export function buildHandoffPrompt(sliceData) {
  const pct = ((sliceData.saving_ratio || 0) * 100).toFixed(1);
  const targets = (sliceData.query?.targets || []).join(", ");
  const memCount = (sliceData.memory_hits || []).length;
  const semAdded = Number(sliceData.retrieval_meta?.semantic_added || 0);
  const extras = [
    memCount ? `已挂载 ${memCount} 条跨会话项目记忆` : "",
    semAdded ? `语义混合补充 ${semAdded} 个跨文件签名` : "",
  ].filter(Boolean).join("，");
  return [
    "# Alloy 最小上下文交接任务包",
    "",
    `- **目标仓库**：\`${sliceData.query?.repo_path || ""}\``,
    `- **切片目标**：\`${targets}\``,
    `- **上下文预算**：${sliceData.sliced_tokens} Tokens（相对全仓 ${sliceData.full_repo_tokens} Tokens 已压缩 ${pct}%${extras ? `，${extras}` : ""}）`,
    "",
    "## 待执行任务说明",
    "请仅基于下方最小上下文与项目记忆约束完成修改，保持最小可行变更并通过相关测试：",
    "",
    "---",
    "",
    sliceData.markdown || "",
  ].join("\n");
}
