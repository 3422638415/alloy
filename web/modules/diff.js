// Unified Diff 解析与带行号红绿着色、按文件折叠渲染组件

import { escapeHtml } from "./highlight.js";

const HUNK_RE = /^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@(.*)$/;

export function parseUnifiedDiff(patchText) {
  const raw = String(patchText ?? "");
  if (!raw.trim()) {
    return { files: [], totalAdditions: 0, totalDeletions: 0, fileCount: 0 };
  }

  const lines = raw.split("\n");
  const files = [];
  let currentFile = null;
  let currentHunk = null;
  let oldLine = 0;
  let newLine = 0;
  let totalAdditions = 0;
  let totalDeletions = 0;

  const ensureFile = (fallbackName = "未命名变更") => {
    if (!currentFile) {
      currentFile = {
        oldPath: fallbackName,
        newPath: fallbackName,
        displayPath: fallbackName,
        additions: 0,
        deletions: 0,
        isBinary: false,
        isNew: false,
        isDeleted: false,
        hunks: [],
      };
      files.push(currentFile);
    }
    return currentFile;
  };

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];

    if (line.startsWith("diff --git ")) {
      const m = /^diff --git a\/(.+?) b\/(.+)$/.exec(line);
      const oldPath = m ? m[1] : line.slice(11);
      const newPath = m ? m[2] : oldPath;
      currentFile = {
        oldPath,
        newPath,
        displayPath: oldPath === newPath ? newPath : `${oldPath} → ${newPath}`,
        additions: 0,
        deletions: 0,
        isBinary: false,
        isNew: false,
        isDeleted: false,
        hunks: [],
      };
      files.push(currentFile);
      currentHunk = null;
      continue;
    }

    if (line.startsWith("new file mode ")) {
      ensureFile().isNew = true;
      continue;
    }
    if (line.startsWith("deleted file mode ")) {
      ensureFile().isDeleted = true;
      continue;
    }
    if (line.startsWith("Binary files ") || line.startsWith("GIT binary patch")) {
      ensureFile().isBinary = true;
      continue;
    }
    if (
      line.startsWith("index ") ||
      line.startsWith("--- ") ||
      line.startsWith("+++ ") ||
      line.startsWith("similarity index ") ||
      line.startsWith("rename from ") ||
      line.startsWith("rename to ")
    ) {
      continue;
    }

    const hunkMatch = HUNK_RE.exec(line);
    if (hunkMatch) {
      const f = ensureFile();
      oldLine = parseInt(hunkMatch[1], 10);
      newLine = parseInt(hunkMatch[3], 10);
      currentHunk = {
        header: line,
        lines: [],
      };
      f.hunks.push(currentHunk);
      continue;
    }

    if (!currentHunk) {
      continue;
    }

    if (line.startsWith("+")) {
      currentHunk.lines.push({
        type: "add",
        sign: "+",
        oldNo: "",
        newNo: newLine++,
        content: line.slice(1),
      });
      currentFile.additions += 1;
      totalAdditions += 1;
    } else if (line.startsWith("-")) {
      currentHunk.lines.push({
        type: "del",
        sign: "-",
        oldNo: oldLine++,
        newNo: "",
        content: line.slice(1),
      });
      currentFile.deletions += 1;
      totalDeletions += 1;
    } else if (line.startsWith(" ")) {
      currentHunk.lines.push({
        type: "ctx",
        sign: " ",
        oldNo: oldLine++,
        newNo: newLine++,
        content: line.slice(1),
      });
    } else if (line.startsWith("\\")) {
      currentHunk.lines.push({
        type: "meta",
        sign: "!",
        oldNo: "",
        newNo: "",
        content: line,
      });
    }
  }

  return {
    files,
    totalAdditions,
    totalDeletions,
    fileCount: files.length,
  };
}

export function renderUnifiedDiff(patchText, scopeId = "diff") {
  const parsed = parseUnifiedDiff(patchText);
  if (!parsed.fileCount) {
    return `<div class="empty-mini">当前候选工作区相对基准提交暂无代码改动</div>`;
  }

  const fileBlocks = parsed.files.map((file, idx) => {
    const badge = file.isNew
      ? `<span class="kind-badge kind-test">新增</span>`
      : file.isDeleted
        ? `<span class="kind-badge kind-stack">删除</span>`
        : "";

    let bodyHtml = "";
    if (file.isBinary && file.hunks.length === 0) {
      bodyHtml = `<div class="empty-mini">二进制文件变更（已安全纳入快照补丁）</div>`;
    } else {
      const rows = [];
      for (const hunk of file.hunks) {
        rows.push(
          `<tr class="diff-row-hunk"><td class="diff-ln">⋯</td><td class="diff-ln">⋯</td><td class="diff-sign"></td><td class="diff-code">${escapeHtml(hunk.header)}</td></tr>`
        );
        for (const ln of hunk.lines) {
          const rowCls = ln.type === "add"
            ? "diff-row-add"
            : ln.type === "del"
              ? "diff-row-del"
              : "";
          rows.push(
            `<tr class="${rowCls}"><td class="diff-ln">${ln.oldNo}</td><td class="diff-ln">${ln.newNo}</td><td class="diff-sign">${escapeHtml(ln.sign)}</td><td class="diff-code">${escapeHtml(ln.content) || " "}</td></tr>`
          );
        }
      }
      bodyHtml = `<table class="diff-table"><tbody>${rows.join("")}</tbody></table>`;
    }

    return `
      <div class="diff-file" data-diff-scope="${escapeHtml(scopeId)}" data-file-index="${idx}">
        <button type="button" class="diff-file-header" data-action="toggle-diff-file">
          <span>
            <span class="diff-chevron">▾</span>
            ${escapeHtml(file.displayPath)}
            ${badge}
          </span>
          <span class="diff-stat-nums">
            <span class="add-num">+${file.additions}</span>
            <span class="del-num">-${file.deletions}</span>
          </span>
        </button>
        <div class="diff-file-body">${bodyHtml}</div>
      </div>
    `;
  }).join("");

  return `
    <div class="diff-toolbar">
      <span>共 <strong>${parsed.fileCount}</strong> 个变更文件 · <span class="add-num">+${parsed.totalAdditions}</span> / <span class="del-num">-${parsed.totalDeletions}</span></span>
      <div>
        <button type="button" class="btn btn-ghost btn-xs" data-action="expand-all-diff" data-target-scope="${escapeHtml(scopeId)}">全部展开</button>
        <button type="button" class="btn btn-ghost btn-xs" data-action="collapse-all-diff" data-target-scope="${escapeHtml(scopeId)}">全部折叠</button>
      </div>
    </div>
    ${fileBlocks}
  `;
}
