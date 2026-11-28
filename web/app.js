// Alloy Studio 主控逻辑（零外部依赖 ES6 模块，支持多 Runner 异步派发、按需轻量轮询与盲评全链路脱敏）

import {
  KIND_META,
  buildHandoffPrompt,
  escapeHtml,
  renderCodeBlock,
} from "./modules/highlight.js";
import { parseUnifiedDiff, renderUnifiedDiff } from "./modules/diff.js";
import { renderEfficiencySvg, renderRateComparisonSvg } from "./modules/charts.js";

const POLL_INTERVAL_MS = 1200;

const COMBO_PRESETS = {
  sol_vs_carbon: [
    { runner_type: "codex_cli", model_name: "gpt-6.2-sol", reasoning_effort: "medium" },
    { runner_type: "handoff_pack", model_name: "Gemini 4 Carbon", reasoning_effort: "" },
  ],
  sol_vs_astra: [
    { runner_type: "codex_cli", model_name: "gpt-6.2-sol", reasoning_effort: "high" },
    { runner_type: "codex_cli", model_name: "gpt-6.2-astra", reasoning_effort: "high" },
  ],
  sol_vs_qwen: [
    { runner_type: "codex_cli", model_name: "gpt-6.2-sol", reasoning_effort: "medium" },
    { runner_type: "ollama_http", model_name: "qwen3.5:9b", reasoning_effort: "" },
  ],
  carbon_vs_qwen: [
    { runner_type: "handoff_pack", model_name: "Gemini 4 Carbon", reasoning_effort: "" },
    { runner_type: "ollama_http", model_name: "qwen3.5:9b", reasoning_effort: "" },
  ],
  dual_handoff: [
    { runner_type: "handoff_pack", model_name: "Gemini 4 Carbon", reasoning_effort: "" },
    { runner_type: "handoff_pack", model_name: "gpt-6.2-sol", reasoning_effort: "" },
  ],
};

const state = {
  activeView: "slicer",
  health: null,
  repoInspect: null,
  sliceTargets: ["alloy/arena.py:Arena.decide"],
  currentSlice: null,
  slicePreviewMode: "sections",
  sliceSectionFilter: "all",
  runs: [],
  activeRunId: null,
  activeRun: null,
  prevSlotStates: {},
  selectedVerdict: "slot_a",
  pollTimer: null,
  pollInFlight: false,
  activeArtifactText: "",
  ledgerCategory: "all",
  ledgerData: null,
};

const $ = (id) => document.getElementById(id);

async function apiFetch(path, options = {}) {
  const init = {
    method: options.method || "GET",
    headers: { ...(options.headers || {}) },
  };
  if (options.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  const resp = await fetch(path, init);
  const contentType = resp.headers.get("Content-Type") || "";
  const data = contentType.includes("application/json")
    ? await resp.json()
    : await resp.text();
  if (!resp.ok) {
    const msg = typeof data === "object" && data !== null
      ? (data.error?.message || data.message || `请求失败 (${resp.status})`)
      : `请求失败 (${resp.status})`;
    throw new Error(msg);
  }
  return data;
}

function showToast(message, kind = "info") {
  const stack = $("toast-stack");
  const item = document.createElement("div");
  item.className = `toast ${kind === "error" ? "toast-error" : kind === "success" ? "toast-success" : ""}`;
  item.textContent = message;
  stack.appendChild(item);
  window.setTimeout(() => {
    item.remove();
  }, 3200);
}

async function copyText(text, successMsg = "已复制到剪贴板") {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const area = document.createElement("textarea");
      area.value = text;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    showToast(successMsg, "success");
  } catch {
    showToast("剪贴板复制受限，请手动选择复制", "error");
  }
}

/* ==================== 视图切换与轻量按需轮询调度 ==================== */

function stopArenaPolling() {
  if (state.pollTimer !== null) {
    window.clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }
}

function hasInFlightCandidates(run) {
  if (!run) return false;
  if (run.status === "running" || run.status === "cancelling") return true;
  return (run.candidates || []).some((c) => c.status === "queued" || c.status === "executing");
}

function syncArenaPolling() {
  stopArenaPolling();
  if (
    state.activeView !== "arena" ||
    document.visibilityState !== "visible" ||
    !state.activeRunId ||
    !hasInFlightCandidates(state.activeRun)
  ) {
    return;
  }
  state.pollTimer = window.setTimeout(async () => {
    state.pollTimer = null;
    if (state.pollInFlight || !state.activeRunId || state.activeView !== "arena") {
      syncArenaPolling();
      return;
    }
    state.pollInFlight = true;
    try {
      const fresh = await apiFetch(`/api/arena/runs/${encodeURIComponent(state.activeRunId)}`);
      const wasRunning = hasInFlightCandidates(state.activeRun);
      state.activeRun = fresh;
      renderActiveArenaRun({ preserveScroll: true });
      if (wasRunning && !hasInFlightCandidates(fresh)) {
        await loadArenaRuns({ reloadDetail: false });
      }
    } catch {
      // 静默跳过单次瞬时网络抖动，由下轮或手动刷新恢复
    } finally {
      state.pollInFlight = false;
      syncArenaPolling();
    }
  }, POLL_INTERVAL_MS);
}

function switchView(viewName) {
  state.activeView = viewName;
  document.querySelectorAll(".view-tab").forEach((btn) => {
    const active = btn.dataset.view === viewName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  ["slicer", "arena", "ledger"].forEach((v) => {
    const panel = $(`view-${v}`);
    if (panel) {
      panel.hidden = v !== viewName;
      panel.classList.toggle("active", v === viewName);
    }
  });
  if (viewName === "arena") {
    loadArenaRuns();
  } else {
    stopArenaPolling();
    if (viewName === "ledger") {
      loadLedgerSummary();
    }
  }
}

/* ==================== 顶部本机健康探测与候选表单联动 ==================== */

function updateRunnerPill(pillId, metaId, info, formatter) {
  const pill = $(pillId);
  const meta = $(metaId);
  if (!pill || !meta) return;
  pill.classList.remove("loading", "online", "offline");
  const ok = Boolean(info?.available);
  pill.classList.add(ok ? "online" : "offline");
  const summary = formatter(info, ok);
  meta.textContent = summary.short;
  pill.title = summary.tooltip;
}

function getRunnerModels(runnerType) {
  const runners = state.health?.runners || {};
  if (runnerType === "codex_cli") {
    return runners.codex_cli?.models?.length
      ? [...runners.codex_cli.models]
      : ["gpt-6.2-sol", "gpt-6.2-astra"];
  }
  if (runnerType === "ollama_http") {
    const probed = (runners.ollama_http?.models || []).filter((m) => !m.startsWith("bge-"));
    return probed.length ? probed : ["qwen3.5:9b"];
  }
  const handoffModels = ["Gemini 4 Carbon", "gpt-6.2-sol", "gpt-6.2-astra"];
  for (const m of runners.ollama_http?.models || []) {
    if (!m.startsWith("bge-") && !handoffModels.includes(m)) {
      handoffModels.push(m);
    }
  }
  return handoffModels;
}

function syncSlotSpecControls(index, preferredModel = null, preferredEffort = null) {
  const runnerSel = $(`spec-runner-${index}`);
  const modelSel = $(`spec-model-select-${index}`);
  const customInp = $(`spec-model-custom-${index}`);
  const effortSel = $(`spec-effort-${index}`);
  const availTag = $(`spec-avail-${index}`);
  if (!runnerSel || !modelSel || !customInp || !effortSel) return;

  const rType = runnerSel.value;
  const rInfo = state.health?.runners?.[rType];
  if (availTag) {
    const online = rType === "handoff_pack" ? true : Boolean(rInfo?.available);
    availTag.classList.toggle("offline", !online);
    availTag.textContent = rType === "handoff_pack"
      ? "零 Key 就绪"
      : online
        ? "本机已就绪"
        : "当前离线";
  }

  const models = getRunnerModels(rType);
  const currentVal = preferredModel !== null ? preferredModel : modelSel.value;
  modelSel.innerHTML = [
    ...models.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`),
    `<option value="__custom__">自定义模型名称…</option>`,
  ].join("");

  if (currentVal && models.includes(currentVal)) {
    modelSel.value = currentVal;
    customInp.hidden = true;
  } else if (currentVal && currentVal !== "__custom__") {
    modelSel.value = "__custom__";
    customInp.value = currentVal;
    customInp.hidden = false;
  } else {
    modelSel.value = models[0] || "__custom__";
    customInp.hidden = modelSel.value !== "__custom__";
  }

  if (rType === "ollama_http") {
    effortSel.innerHTML = `<option value="">模型默认推理</option>`;
    effortSel.disabled = true;
  } else if (rType === "codex_cli") {
    effortSel.disabled = false;
    effortSel.innerHTML = `
      <option value="low">low · 轻量快速</option>
      <option value="medium">medium · 均衡推荐</option>
      <option value="high">high · 深度推理</option>
      <option value="xhigh">xhigh · 极限攻坚</option>
    `;
    effortSel.value = preferredEffort || "medium";
  } else {
    effortSel.disabled = false;
    effortSel.innerHTML = `
      <option value="">默认（不指定）</option>
      <option value="low">low · 轻量快速</option>
      <option value="medium">medium · 均衡推荐</option>
      <option value="high">high · 深度推理</option>
      <option value="xhigh">xhigh · 极限攻坚</option>
    `;
    effortSel.value = preferredEffort ?? "";
  }
}

function applyComboPreset(presetKey) {
  const pair = COMBO_PRESETS[presetKey];
  if (!pair) return;
  document.querySelectorAll("[data-action='apply-combo-preset']").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.preset === presetKey);
  });
  pair.forEach((spec, idx) => {
    const n = idx + 1;
    const runnerSel = $(`spec-runner-${n}`);
    if (runnerSel) {
      runnerSel.value = spec.runner_type;
      syncSlotSpecControls(n, spec.model_name, spec.reasoning_effort);
    }
  });
}

function readSlotSpecFromForm(index) {
  const runnerType = $(`spec-runner-${index}`).value;
  const modelSelVal = $(`spec-model-select-${index}`).value;
  const modelName = modelSelVal === "__custom__"
    ? $(`spec-model-custom-${index}`).value.trim()
    : modelSelVal.trim();
  const effortVal = $(`spec-effort-${index}`).value.trim();
  const spec = {
    runner_type: runnerType,
    model_name: modelName,
  };
  if (effortVal && runnerType !== "ollama_http") {
    spec.reasoning_effort = effortVal;
  }
  return spec;
}

async function loadHealth(force = false) {
  try {
    const data = await apiFetch(`/api/health${force ? "?refresh=1" : ""}`);
    state.health = data;
    const sliceRepo = $("slice-repo");
    const arenaRepo = $("arena-repo");
    if (sliceRepo && !sliceRepo.value) sliceRepo.value = data.default_repo || "";
    if (arenaRepo && !arenaRepo.value) arenaRepo.value = data.default_repo || "";

    updateRunnerPill("pill-codex", "meta-codex", data.runners?.codex_cli, (info, ok) => ({
      short: ok ? (info.version || "已就绪") : "未检测到",
      tooltip: ok ? `路径：${info.executable}\n版本：${info.version}` : (info?.detail || "不可用"),
    }));

    updateRunnerPill("pill-ollama", "meta-ollama", data.runners?.ollama_http, (info, ok) => {
      if (!ok) {
        return { short: "未启动", tooltip: `${info?.endpoint || ""}\n${info?.detail || ""}` };
      }
      const models = info.models || [];
      const shortList = models.length ? models.join(" · ") : "在线 (无模型)";
      return {
        short: shortList,
        tooltip: `Ollama 接口：${info.endpoint}\n已安装模型：${models.join(", ") || "无"}`,
      };
    });

    updateRunnerPill("pill-handoff", "meta-handoff", data.runners?.handoff_pack, (info) => ({
      short: "零 Key 交接就绪",
      tooltip: `Antigravity / Carbon 交接目录：${info?.handoff_dir || ""}`,
    }));

    syncSlotSpecControls(1, $(`spec-model-select-1`)?.value || "gpt-6.2-sol", $(`spec-effort-1`)?.value || "medium");
    syncSlotSpecControls(2, $(`spec-model-select-2`)?.value || "Gemini 4 Carbon", $(`spec-effort-2`)?.value || "");
  } catch (err) {
    showToast(`健康检查失败：${err.message}`, "error");
  }
}

/* ==================== 视图 1：AST 上下文切片器 ==================== */

function renderSliceTargetChips() {
  const wrap = $("slice-targets-chips");
  if (!state.sliceTargets.length) {
    wrap.innerHTML = `<span class="muted-hint">请至少添加 1 个文件或符号目标</span>`;
    return;
  }
  wrap.innerHTML = state.sliceTargets.map((t, idx) => `
    <span class="target-pill">
      <span>${escapeHtml(t)}</span>
      <button type="button" data-action="remove-slice-target" data-index="${idx}" aria-label="移除目标">✕</button>
    </span>
  `).join("");
}

function addSliceTarget(targetStr) {
  const cleaned = String(targetStr || "").trim();
  if (!cleaned) return;
  if (!state.sliceTargets.includes(cleaned)) {
    state.sliceTargets.push(cleaned);
    renderSliceTargetChips();
    renderExplorerSymbols();
  }
}

function renderExplorerSymbols() {
  const box = $("explorer-symbols");
  const select = $("explorer-file-select");
  if (!state.repoInspect || !select || !box) return;
  const chosenFile = select.value;
  const fileObj = (state.repoInspect.files || []).find((f) => f.path === chosenFile);
  if (!fileObj) {
    box.innerHTML = "";
    return;
  }
  if (!fileObj.symbols.length) {
    box.innerHTML = `<span class="muted-hint">此文件无顶层函数或类定义，可直接点击「+ 整文件」</span>`;
    return;
  }
  box.innerHTML = fileObj.symbols.map((sym) => {
    const selected = state.sliceTargets.includes(sym.target) ? "selected" : "";
    return `
      <button type="button" class="sym-chip ${selected}" data-action="toggle-symbol-target" data-target="${escapeHtml(sym.target)}">
        <span class="sym-kind">${sym.kind === "class" ? "cls" : "def"}</span>
        <span>${escapeHtml(sym.name)}</span>
      </button>
    `;
  }).join("");
}

async function inspectRepo(silent = false) {
  const repoPath = $("slice-repo").value.trim();
  if (!repoPath) return;
  try {
    const info = await apiFetch(`/api/repo/inspect?repo=${encodeURIComponent(repoPath)}`);
    state.repoInspect = info;
    $("slice-repo").value = info.repo_path;
    $("repo-meta-bar").innerHTML = `
      <span class="meta-tag">分支 ${escapeHtml(info.branch || "HEAD")}@${escapeHtml(info.head || "-")}</span>
      <span class="meta-tag">${info.python_file_count} 个 Python 文件</span>
      <span class="meta-tag">${info.symbol_count} 个 AST 符号</span>
    `;
    const explorer = $("symbol-explorer");
    const select = $("explorer-file-select");
    if (info.files && info.files.length > 0) {
      explorer.hidden = false;
      select.innerHTML = info.files.map(
        (f) => `<option value="${escapeHtml(f.path)}">${escapeHtml(f.path)} (${f.symbols.length} 符号 · ${f.lines} 行)</option>`
      ).join("");
      renderExplorerSymbols();
    } else {
      explorer.hidden = true;
    }
  } catch (err) {
    if (!silent) showToast(`扫描仓库失败：${err.message}`, "error");
  }
}

function renderSliceView(slice) {
  state.currentSlice = slice;
  state.sliceSectionFilter = "all";

  const fullTok = Number(slice.full_repo_tokens) || 0;
  const slicedTok = Number(slice.sliced_tokens) || 0;
  const ratio = Number(slice.saving_ratio) || 0;
  const pctStr = `${(ratio * 100).toFixed(1)}%`;
  const savedDelta = fullTok - slicedTok;

  $("slice-headline").textContent = slice.truncated
    ? "已完成最小上下文提取（触发预算上限，已按优先级安全截断）"
    : "已完成 AST 静态依赖切片（预算内完整保留核心上下文）";
  $("slice-saving-pct").textContent = ratio >= 0 ? `-${pctStr}` : `+${Math.abs(ratio * 100).toFixed(1)}%`;
  $("slice-saving-delta").textContent = savedDelta >= 0
    ? `净省 ${savedDelta.toLocaleString()} Tokens`
    : `小仓库头部开销 +${Math.abs(savedDelta)} Tokens`;

  $("bar-full-stats").textContent = `${fullTok.toLocaleString()} Tokens · ${(slice.full_repo_chars || 0).toLocaleString()} 字符`;
  $("bar-sliced-stats").textContent = `${slicedTok.toLocaleString()} Tokens · ${(slice.sliced_chars || 0).toLocaleString()} 字符`;

  const slicedWidth = fullTok > 0 ? Math.min(100, Math.max(3, (slicedTok / fullTok) * 100)) : 0;
  $("bar-sliced-fill").style.width = `${slicedWidth.toFixed(1)}%`;

  const sections = slice.sections || [];
  const kindCounts = {};
  sections.forEach((s) => {
    kindCounts[s.kind] = (kindCounts[s.kind] || 0) + 1;
  });

  const filterChips = [
    `<button type="button" class="dep-chip" data-action="filter-slice-kind" data-kind="all"><span class="kind-badge kind-target">全部段落</span><span>${sections.length}</span></button>`,
    ...Object.entries(kindCounts).map(([kind, count]) => {
      const meta = KIND_META[kind] || { label: kind, cls: "kind-history" };
      return `<button type="button" class="dep-chip" data-action="filter-slice-kind" data-kind="${escapeHtml(kind)}"><span class="kind-badge ${meta.cls}">${meta.label}</span><span>${count}</span></button>`;
    }),
    ...(slice.files || []).map((f) => {
      const primaryKind = f.kinds?.[0] || "dependency";
      const meta = KIND_META[primaryKind] || KIND_META.dependency;
      return `<button type="button" class="dep-chip" data-action="jump-slice-file" data-file="${escapeHtml(f.path)}"><span class="kind-badge ${meta.cls}">文件</span><span>${escapeHtml(f.path)}</span></button>`;
    }),
  ];
  $("slice-file-chips").innerHTML = filterChips.join("");

  const warnBanner = $("slice-warnings-banner");
  const warnings = [...(slice.warnings || [])];
  if (slice.truncated) {
    warnings.unshift("当前切片已触达字符或 Token 预算上限，低优先级段落已自动截断。");
  }
  if (warnings.length) {
    warnBanner.hidden = false;
    warnBanner.textContent = warnings.join(" ｜ ");
  } else {
    warnBanner.hidden = true;
  }

  $("btn-copy-markdown").disabled = false;
  $("btn-copy-handoff-prompt").disabled = false;
  $("btn-send-to-arena").disabled = false;

  renderSlicePreviewBody();
}

function renderSlicePreviewBody() {
  const body = $("slice-preview-body");
  const slice = state.currentSlice;
  if (!slice) return;

  if (state.slicePreviewMode === "markdown") {
    body.innerHTML = `<pre class="raw-markdown-box mono">${escapeHtml(slice.markdown || "")}</pre>`;
    return;
  }

  const filtered = (slice.sections || []).filter(
    (s) => state.sliceSectionFilter === "all" || s.kind === state.sliceSectionFilter
  );
  if (!filtered.length) {
    body.innerHTML = `<div class="empty-mini">该分类下无上下文段落</div>`;
    return;
  }

  body.innerHTML = filtered.map((sec, i) => {
    const meta = KIND_META[sec.kind] || { label: sec.kind, cls: "kind-history" };
    const isPy = sec.kind !== "history" && sec.kind !== "stack";
    const filePrefix = (sec.source || "").split(":")[0];
    const lineRange = sec.start_line ? `L${sec.start_line}${sec.end_line ? `-L${sec.end_line}` : ""}` : "";
    return `
      <div class="slice-section-block" data-section-file="${escapeHtml(filePrefix)}" data-section-idx="${i}">
        <div class="slice-section-head">
          <span><span class="kind-badge ${meta.cls}">${meta.label}</span> ${escapeHtml(sec.source || "上下文")}</span>
          <span class="muted-hint">${escapeHtml(lineRange)}</span>
        </div>
        ${renderCodeBlock(sec.text, sec.start_line ?? 1, isPy)}
      </div>
    `;
  }).join("");
}

async function loadSliceHistory() {
  try {
    const res = await apiFetch("/api/slices");
    const list = res.slices || [];
    $("slice-history-count").textContent = String(list.length);
    const wrap = $("slice-history-list");
    if (!list.length) {
      wrap.innerHTML = `<div class="empty-mini">暂无历史切片记录</div>`;
      return;
    }
    wrap.innerHTML = list.slice(0, 12).map((item) => {
      const pct = ((item.saving_ratio || 0) * 100).toFixed(1);
      const repoShort = String(item.repo_path || "").split("/").slice(-2).join("/");
      const active = state.currentSlice?.id === item.id ? "active" : "";
      return `
        <button type="button" class="history-item ${active}" data-action="load-slice-item" data-id="${escapeHtml(item.id)}">
          <div class="history-item-main">
            <span class="history-repo">${escapeHtml(repoShort)}</span>
            <span class="history-sub">${item.sliced_tokens} / ${item.full_repo_tokens} Tokens</span>
          </div>
          <span class="history-saving">-${pct}%</span>
        </button>
      `;
    }).join("");
  } catch {
    // 静默忽略列表加载异常
  }
}

async function submitSlice(ev) {
  ev.preventDefault();
  const pendingInput = $("slice-target-input").value.trim();
  if (pendingInput) {
    addSliceTarget(pendingInput);
    $("slice-target-input").value = "";
  }
  if (!state.sliceTargets.length) {
    showToast("请至少指定一个切片目标文件或函数符号", "error");
    return;
  }
  const btn = $("btn-run-slice");
  btn.disabled = true;
  try {
    const payload = {
      repo_path: $("slice-repo").value.trim(),
      targets: state.sliceTargets,
      error_stack: $("slice-error-stack").value,
      token_budget: Number($("slice-token-budget").value) || 8000,
      max_chars: Number($("slice-max-chars").value) || 32000,
    };
    const result = await apiFetch("/api/slice", { method: "POST", body: payload });
    renderSliceView(result);
    await loadSliceHistory();
    showToast("AST 最小上下文切片已生成并落库", "success");
  } catch (err) {
    showToast(`切片失败：${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
}

/* ==================== 视图 2：多模型同题盲评竞技场 ==================== */

const RUN_STATE_LABELS = {
  created: { text: "初始化中", cls: "state-running" },
  running: { text: "后台派发执行中", cls: "state-running" },
  cancelling: { text: "正在停止任务", cls: "state-awaiting" },
  awaiting_handoff: { text: "待交接回收", cls: "state-awaiting" },
  failed: { text: "含失败槽位 · 可裁决", cls: "state-failed" },
  evaluated: { text: "待盲评裁决", cls: "state-evaluated" },
  decided: { text: "已揭晓定胜", cls: "state-decided" },
  cleaned: { text: "已清理归档", cls: "state-cleaned" },
};

const SLOT_STATUS_BADGES = {
  queued: { text: "排队等待执行", cls: "pulse-pill", pulse: true },
  executing: { text: "自动执行与验收中…", cls: "pulse-pill", pulse: true },
  awaiting_handoff: { text: "待应用改动并回收", cls: "state-badge state-awaiting", pulse: false },
  evaluated: { text: "已完成验收", cls: "state-badge state-evaluated", pulse: false },
  failed: { text: "执行未完成", cls: "state-badge state-failed", pulse: false },
  decided: { text: "已裁决锁定", cls: "state-badge state-decided", pulse: false },
  cleaned: { text: "已清理归档", cls: "state-badge state-cleaned", pulse: false },
};

function renderArenaRunsPills() {
  const wrap = $("arena-runs-pills");
  if (!state.runs.length) {
    wrap.innerHTML = `<span class="muted-hint">暂无盲评记录，点击右侧创建新对局</span>`;
    return;
  }
  wrap.innerHTML = state.runs.map((r) => {
    const st = RUN_STATE_LABELS[r.status] || { text: r.status, cls: "state-cleaned" };
    const active = r.id === state.activeRunId ? "active" : "";
    return `
      <button type="button" class="run-pill-btn ${active}" data-action="select-arena-run" data-id="${escapeHtml(r.id)}">
        <span>${escapeHtml(r.task_title)}</span>
        <span class="state-badge ${st.cls}">${st.text}</span>
      </button>
    `;
  }).join("");
}

function ensureValidVerdictSelection(run) {
  if (!run || run.revealed) return;
  const cands = Object.fromEntries((run.candidates || []).map((c) => [c.slot_label, c]));
  if (state.selectedVerdict === "slot_a" && cands.slot_a?.status !== "evaluated") {
    state.selectedVerdict = cands.slot_b?.status === "evaluated" ? "slot_b" : "discard";
  } else if (state.selectedVerdict === "slot_b" && cands.slot_b?.status !== "evaluated") {
    state.selectedVerdict = cands.slot_a?.status === "evaluated" ? "slot_a" : "discard";
  }
}

function renderSlotColumn(run, cand, justEvaluated = false) {
  const isSlotA = cand.slot_label === "slot_a";
  const slotTitle = isSlotA ? "Slot A" : "Slot B";
  const slotChar = isSlotA ? "A" : "B";
  const isWinner = run.revealed && run.winner_slot === cand.slot_label;
  const slotSt = SLOT_STATUS_BADGES[cand.status] || { text: cand.status, cls: "state-badge state-cleaned", pulse: false };

  // 严格盲评保护：仅在 run.revealed === true 时渲染真实模型身份与 Runner 类型
  const effortSuffix = run.revealed && cand.reasoning_effort ? ` · ${cand.reasoning_effort}` : "";
  const identityBadge = run.revealed
    ? `<span class="revealed-model-pill">
         ${isWinner ? "★ 胜出 · " : ""}${escapeHtml(cand.model_name || "未知模型")}
         <small style="opacity:0.78">(${escapeHtml(cand.runner_type || "-")}${escapeHtml(effortSuffix)})</small>
       </span>`
    : `<span class="blind-mask-pill">
         <svg width="12" height="12" viewBox="0 0 16 16" fill="none"><rect x="3" y="7" width="10" height="7" rx="1.8" stroke="currentColor" stroke-width="1.4"/><path d="M5.2 7V5a2.8 2.8 0 015.6 0v2" stroke="currentColor" stroke-width="1.4"/></svg>
         身份盲评加密中
       </span>`;

  const statusPillHtml = `<span class="${slotSt.cls}">${slotSt.pulse ? '<span class="pulse-dot"></span>' : ""}${escapeHtml(slotSt.text)}</span>`;

  const hasExit = cand.test_exit_code !== null && cand.test_exit_code !== undefined;
  const exitCls = !hasExit
    ? (cand.status === "failed" ? "exit-fail" : "exit-pending")
    : cand.test_exit_code === 0
      ? "exit-pass"
      : "exit-fail";
  const exitText = !hasExit
    ? (cand.status === "failed" ? "执行未完成" : (slotSt.pulse ? "运行中…" : "待验收"))
    : cand.test_exit_code === 0
      ? "通过 (Exit 0)"
      : `失败 (Exit ${cand.test_exit_code})`;

  const diffParsed = parseUnifiedDiff(cand.diff_patch || "");
  const hasDuration = hasExit || (cand.runner_duration_ms !== null && cand.runner_duration_ms !== undefined);
  const durationStr = hasDuration ? `${cand.duration_ms || cand.runner_duration_ms || 0} ms` : "—";

  const hasTokens = cand.input_tokens !== null && cand.input_tokens !== undefined;
  const thirdLabel = hasTokens ? "实测 Token" : "首轮表现";
  const thirdVal = hasTokens
    ? `${Number(cand.input_tokens || 0) + Number(cand.output_tokens || 0)} tok`
    : cand.first_pass_ok === null || cand.first_pass_ok === undefined
      ? "—"
      : cand.first_pass_ok
        ? `首轮通过${cand.retries ? ` (重试 ${cand.retries})` : ""}`
        : `首轮未过 (重试 ${cand.retries || 0})`;

  const isInFlight = cand.status === "queued" || cand.status === "executing";
  const canManualCollect = !isInFlight &&
    (cand.status === "awaiting_handoff" || cand.status === "evaluated") &&
    !["decided", "cleaned", "cancelling"].includes(run.status);

  const liveProgressHtml = isInFlight ? `
    <div class="slot-live-banner">
      <div class="label-row">
        <span class="muted-hint">${cand.status === "queued" ? "已进入持久调度队列，等待执行线程领取…" : "正在隔离 Worktree 内调用候选并自动执行验收…"}</span>
        <span class="mono muted-hint">自动同步中</span>
      </div>
      <div class="shimmer-bar"></div>
    </div>
  ` : "";

  const errorBannerHtml = cand.status === "failed" && cand.error_message ? `
    <div class="slot-error-banner">
      诊断状态：${escapeHtml(cand.error_message)}
    </div>
  ` : "";

  const showArtifactBtn = Boolean(cand.has_artifact) || Boolean(run.revealed);
  const artifactBtnLabel = cand.has_artifact
    ? "预览生成建议（只读）"
    : "查看执行报告";

  const actionZoneHtml = (!isInFlight && (cand.pack_path || cand.has_artifact || canManualCollect || showArtifactBtn)) ? `
    <div class="handoff-bar">
      ${cand.pack_path ? `
      <div class="handoff-path-row">
        <span class="muted-hint">任务包：</span>
        <span class="path-code" title="${escapeHtml(cand.pack_path)}">${escapeHtml(cand.pack_path)}</span>
        <button type="button" class="btn btn-ghost btn-xs" data-action="copy-text" data-copy="${escapeHtml(cand.pack_path)}" data-msg="已复制交接任务包路径">一键复制任务包路径</button>
      </div>` : ""}
      ${cand.artifact_path ? `
      <div class="handoff-path-row">
        <span class="muted-hint">建议包：</span>
        <span class="path-code" title="${escapeHtml(cand.artifact_path)}">${escapeHtml(cand.artifact_path)}</span>
        <button type="button" class="btn btn-ghost btn-xs" data-action="copy-text" data-copy="${escapeHtml(cand.artifact_path)}" data-msg="已复制建议 Markdown 路径">复制建议路径</button>
      </div>` : ""}
      <div class="handoff-actions">
        <div class="toolbar-actions">
          <button type="button" class="btn btn-ghost btn-xs" data-action="copy-text" data-copy="${escapeHtml(cand.worktree_path)}" data-msg="已复制候选隔离工作区路径">
            复制 Worktree 路径
          </button>
          ${showArtifactBtn ? `
          <button type="button" class="btn btn-secondary btn-xs" data-action="open-artifact-drawer" data-run-id="${escapeHtml(run.id)}" data-slot="${escapeHtml(cand.slot_label)}">
            ${artifactBtnLabel}
          </button>` : ""}
        </div>
        ${canManualCollect ? `
        <button type="button" class="btn btn-secondary btn-sm" data-action="collect-slot" data-run-id="${escapeHtml(run.id)}" data-slot="${escapeHtml(cand.slot_label)}">
          一键点击回收改动并验收
        </button>` : `<span class="muted-hint">${escapeHtml(cand.execution_summary || "")}</span>`}
      </div>
    </div>
  ` : "";

  const testOutputSection = hasExit ? `
    <details class="test-output-details" ${cand.test_exit_code !== 0 ? "open" : ""}>
      <summary>验收命令输出摘要（验收耗时 ${cand.test_duration_ms ?? cand.duration_ms ?? 0} ms）</summary>
      <pre class="test-output-pre mono">${escapeHtml(cand.test_output || "（无标准输出）")}</pre>
    </details>
  ` : "";

  return `
    <article class="panel slot-card ${isSlotA ? "slot-a" : "slot-b"} ${isWinner ? "winner-card" : ""} ${justEvaluated ? "diff-just-ready" : ""}">
      <div class="slot-head">
        <div class="slot-identity">
          <div class="slot-emblem">${slotChar}</div>
          <div>
            <div class="run-title-line">
              <span class="slot-title">${slotTitle}</span>
              ${statusPillHtml}
            </div>
            <div class="muted-hint mono">${escapeHtml(cand.branch_name || "")}</div>
          </div>
        </div>
        ${identityBadge}
      </div>

      <div class="slot-metrics-row">
        <div class="mini-metric">
          <span class="mini-metric-label">验收状态</span>
          <span class="mini-metric-val ${exitCls}">${exitText}</span>
        </div>
        <div class="mini-metric">
          <span class="mini-metric-label">总计耗时</span>
          <span class="mini-metric-val">${escapeHtml(durationStr)}</span>
        </div>
        <div class="mini-metric">
          <span class="mini-metric-label">代码变更</span>
          <span class="mini-metric-val">
            <span class="add-num">+${diffParsed.totalAdditions}</span> / <span class="del-num">-${diffParsed.totalDeletions}</span>
          </span>
        </div>
        <div class="mini-metric">
          <span class="mini-metric-label">${escapeHtml(thirdLabel)}</span>
          <span class="mini-metric-val">${escapeHtml(thirdVal)}</span>
        </div>
      </div>

      ${liveProgressHtml}
      ${errorBannerHtml}
      ${actionZoneHtml}
      ${testOutputSection}

      <div class="slot-diff-stage">
        ${renderUnifiedDiff(cand.diff_patch || "", `${run.id}-${cand.slot_label}`)}
      </div>
    </article>
  `;
}

function renderCeremonyDock(run) {
  if (run.revealed) {
    const verdictLabelMap = {
      slot_a: "Slot A 胜出",
      slot_b: "Slot B 胜出",
      tie: "平局 (Tie)",
      discard: "均不采纳 (Discard)",
    };
    const slotMap = Object.fromEntries((run.candidates || []).map((c) => [c.slot_label, c.model_name]));
    const hasPatch = run.winner_slot === "slot_a" || run.winner_slot === "slot_b";
    const isCleaned = run.status === "cleaned";

    return `
      <div class="panel ceremony-dock revealed-dock">
        <div class="ceremony-inner">
          <div>
            <div class="eyebrow" style="color: var(--emerald-400)">BLIND VERDICT REVEALED · 盲评身份已揭晓并记入账本</div>
            <h3 class="panel-title">
              裁决结果：${escapeHtml(verdictLabelMap[run.winner_slot] || run.winner_slot || "")}
              ｜ Slot A = <span class="accent-indigo">${escapeHtml(slotMap.slot_a || "-")}</span>
              ，Slot B = <span class="accent-emerald">${escapeHtml(slotMap.slot_b || "-")}</span>
            </h3>
            ${run.patch_path ? `<p class="panel-desc mono">胜者补丁路径：${escapeHtml(run.patch_path)}</p>` : `<p class="panel-desc">本轮为平局或放弃，未生成单槽补丁文件。</p>`}
          </div>
          <div class="verdict-options">
            ${hasPatch ? `
              <a class="btn btn-emerald btn-sm" href="/api/arena/runs/${encodeURIComponent(run.id)}/patch" download>导出下载 .patch</a>
              ${run.patch_path ? `<button type="button" class="btn btn-secondary btn-sm" data-action="copy-text" data-copy="${escapeHtml(run.patch_path)}" data-msg="已复制胜者 Patch 本地路径">复制 Patch 路径</button>` : ""}
            ` : ""}
            <button type="button" class="btn ${isCleaned ? "btn-ghost" : "btn-danger-soft"} btn-sm" data-action="cleanup-run" data-run-id="${escapeHtml(run.id)}" ${isCleaned ? "disabled" : ""}>
              ${isCleaned ? "✓ 临时 Worktree 已安全清理" : "清理临时 Worktree 与分支"}
            </button>
          </div>
        </div>
      </div>
    `;
  }

  if (run.status !== "evaluated" && run.status !== "failed") {
    const isRunning = run.status === "running";
    return `
      <div class="panel ceremony-dock">
        <div class="ceremony-inner">
          <div>
            <div class="eyebrow">${isRunning ? "STEP 2 · 后台自动调度与验收执行中" : "STEP 2 · 等待候选改动回收"}</div>
            <h3 class="panel-title">${isRunning ? "自动槽位正在后台独立进程中执行，完成后将自动亮起 Unified Diff 并解锁盲选" : "请对待回收槽位应用改动后点击「一键点击回收改动并验收」，完成后解锁盲评揭晓"}</h3>
            <p class="panel-desc">无运行中自动槽位时轮询自动休眠，保持无风扇 Mac 零额外能耗。</p>
          </div>
          <div class="verdict-options">
            ${isRunning ? `
              <button type="button" class="btn btn-secondary btn-sm" data-action="cancel-run" data-run-id="${escapeHtml(run.id)}">
                停止自动执行（保留工作区）
              </button>
            ` : ""}
            <button type="button" class="btn btn-danger-soft btn-sm" data-action="cleanup-run" data-run-id="${escapeHtml(run.id)}" ${run.status === "cleaned" ? "disabled" : ""}>
              ${run.status === "cleaned" ? "工作区已清理" : "中止并清理临时 Worktree"}
            </button>
          </div>
        </div>
      </div>
    `;
  }

  ensureValidVerdictSelection(run);
  const candBySlot = Object.fromEntries((run.candidates || []).map((c) => [c.slot_label, c]));
  const choices = [
    { key: "slot_a", label: "盲选 Slot A 胜出", disabled: candBySlot.slot_a?.status !== "evaluated" },
    { key: "slot_b", label: "盲选 Slot B 胜出", disabled: candBySlot.slot_b?.status !== "evaluated" },
    { key: "tie", label: "判定平局 (Tie)", disabled: false },
    { key: "discard", label: "均不采纳 (Discard)", disabled: false },
  ];

  return `
    <div class="panel ceremony-dock">
      <div class="ceremony-inner">
        <div>
          <div class="eyebrow">STEP 3 · 盲评裁决仪式</div>
          <h3 class="panel-title">候选轮次已结束，请仅凭测试结果与 Unified Diff 质量做出盲选裁决</h3>
          <p class="panel-desc">提交裁决后将原子写入 SQLite 效能账本、揭晓真实模型归属并导出胜者 <code>.patch</code>。</p>
        </div>
        <div class="verdict-options">
          ${choices.map((c) => `
            <button type="button" class="verdict-choice ${state.selectedVerdict === c.key ? "selected" : ""}"
              data-action="pick-verdict" data-verdict="${c.key}" ${c.disabled ? 'disabled title="该槽位未完成有效验收，不可选为胜者"' : ""}>
              ${c.label}
            </button>
          `).join("")}
          <button type="button" class="btn btn-primary" data-action="submit-verdict" data-run-id="${escapeHtml(run.id)}">
            确认盲选并揭晓真实模型 →
          </button>
        </div>
      </div>
    </div>
  `;
}

function captureCollapsedDiffFiles() {
  const keys = new Set();
  document.querySelectorAll(".diff-file.collapsed").forEach((el) => {
    keys.add(`${el.dataset.diffScope}::${el.dataset.fileIndex}`);
  });
  return keys;
}

function restoreCollapsedDiffFiles(keys) {
  if (!keys || !keys.size) return;
  document.querySelectorAll(".diff-file").forEach((el) => {
    if (keys.has(`${el.dataset.diffScope}::${el.dataset.fileIndex}`)) {
      el.classList.add("collapsed");
    }
  });
}

function renderActiveArenaRun(opts = {}) {
  const wrap = $("arena-active-container");
  const run = state.activeRun;
  if (!run) {
    wrap.innerHTML = `
      <div class="panel empty-state arena-empty">
        <div class="empty-icon">
          <svg width="30" height="30" viewBox="0 0 24 24" fill="none"><path d="M12 3v18M4 7h6v10H4zM14 7h6v10h-6z" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </div>
        <h4>尚无进行中的盲评对局</h4>
        <p>点击右上角「新建同题盲评任务」，支持一键发起 Codex 自动执行、Ollama 本地建议或 Carbon 桌面交接对决。</p>
      </div>
    `;
    return;
  }

  const collapsedSet = opts.preserveScroll ? captureCollapsedDiffFiles() : null;

  const st = RUN_STATE_LABELS[run.status] || { text: run.status, cls: "state-cleaned" };
  const step2Done = ["evaluated", "failed", "decided", "cleaned"].includes(run.status) || run.revealed;
  const step3Done = Boolean(run.revealed);
  const step4Done = run.status === "cleaned";

  let sliceBadge = "";
  if (run.slice_summary) {
    const netSaved = run.slice_summary.full_repo_tokens - run.slice_summary.sliced_tokens;
    sliceBadge = netSaved >= 0
      ? `<span class="meta-tag">切片省下 ${netSaved.toLocaleString()} Tokens (${(run.slice_summary.saving_ratio * 100).toFixed(1)}%)</span>`
      : `<span class="meta-tag">切片体积 ${run.slice_summary.sliced_tokens} Tokens（微型仓基线 ${run.slice_summary.full_repo_tokens}）</span>`;
  }

  const livePollingBadge = hasInFlightCandidates(run)
    ? `<span class="pulse-pill"><span class="pulse-dot"></span>实时追踪进度中</span>`
    : "";

  const cmdStr = (run.test_cmd || []).join(" ");
  const candidatesHtml = (run.candidates || []).map((c) => {
    const prevKey = `${run.id}:${c.slot_label}`;
    const prevSt = state.prevSlotStates[prevKey];
    const justEvaluated = (prevSt === "queued" || prevSt === "executing") && c.status === "evaluated";
    state.prevSlotStates[prevKey] = c.status;
    return renderSlotColumn(run, c, justEvaluated);
  }).join("");

  wrap.innerHTML = `
    <div class="panel run-brief-card">
      <div class="run-brief-top">
        <div>
          <div class="run-title-line">
            <h3 class="run-title">${escapeHtml(run.task_title)}</h3>
            <span class="state-badge ${st.cls}">${st.text}</span>
            ${livePollingBadge}
            <span class="meta-tag">类别：${escapeHtml(run.task_category)}</span>
            <span class="meta-tag">基准：${escapeHtml((run.base_commit || "").slice(0, 8))}</span>
            ${sliceBadge}
          </div>
          <p class="run-prompt-text">${escapeHtml(run.task_prompt)}</p>
          <div class="run-meta-chips">
            <span class="meta-tag">验收命令：${escapeHtml(cmdStr)}</span>
            <span class="meta-tag">仓库：${escapeHtml(run.repo_path)}</span>
          </div>
        </div>
        <div class="stepper">
          <span class="step-node done">1. 隔离建仓</span>
          <span class="step-node ${step2Done ? "done" : "current"}">2. 自动执行/回收</span>
          <span class="step-node ${step3Done ? "done" : ((run.status === "evaluated" || run.status === "failed") ? "current" : "")}">3. 盲评揭晓</span>
          <span class="step-node ${step4Done ? "done" : (step3Done ? "current" : "")}">4. 导出清理</span>
        </div>
      </div>
    </div>

    <div class="arena-dual-grid">
      ${candidatesHtml}
    </div>

    ${renderCeremonyDock(run)}
  `;

  restoreCollapsedDiffFiles(collapsedSet);
}

async function openArtifactDrawer(runId, slotLabel) {
  try {
    const data = await apiFetch(
      `/api/arena/runs/${encodeURIComponent(runId)}/candidates/${encodeURIComponent(slotLabel)}/artifact`
    );
    const slotTitle = slotLabel === "slot_a" ? "Slot A" : "Slot B";
    $("artifact-drawer-eyebrow").textContent = data.revealed
      ? "REVEALED EXECUTION REPORT · 已揭晓候选产物与报告"
      : "BLIND SANITIZED ARTIFACT · 盲评脱敏只读预览";
    $("artifact-drawer-title").textContent = data.revealed && data.model_name
      ? `${slotTitle} — ${data.model_name} (${data.runner_type || "-"})`
      : `${slotTitle} — 候选生成建议与验收摘要`;

    const metaPills = [
      `<span class="meta-tag">状态：${escapeHtml(data.execution_summary || data.status)}</span>`,
    ];
    if (data.runner_duration_ms !== null && data.runner_duration_ms !== undefined) {
      metaPills.push(`<span class="meta-tag">模型耗时：${data.runner_duration_ms} ms</span>`);
    }
    if (data.input_tokens !== null && data.input_tokens !== undefined) {
      metaPills.push(`<span class="meta-tag">输入 ${data.input_tokens} / 输出 ${data.output_tokens ?? 0} Tokens</span>`);
    }
    if (data.runner_truncated) {
      metaPills.push(`<span class="state-badge state-awaiting">输出已达上限截断</span>`);
    }
    $("artifact-drawer-meta").innerHTML = metaPills.join("");

    const copyBtn = $("btn-copy-artifact");
    state.activeArtifactText = data.artifact_markdown || data.runner_stdout || "";
    copyBtn.hidden = !state.activeArtifactText;

    const blocks = [];
    if (data.artifact_markdown) {
      blocks.push(`
        <div>
          <div class="section-caption" style="margin-bottom:6px">只读建议产物 Markdown（不会自动覆写源码，可审阅后手动应用）</div>
          <pre class="raw-markdown-box mono">${escapeHtml(data.artifact_markdown)}</pre>
        </div>
      `);
    }
    if (data.revealed && data.runner_stdout && !data.artifact_markdown) {
      blocks.push(`
        <div>
          <div class="section-caption" style="margin-bottom:6px">Runner 标准输出 (stdout)</div>
          <pre class="raw-markdown-box mono">${escapeHtml(data.runner_stdout)}</pre>
        </div>
      `);
    }
    if (data.revealed && data.runner_stderr) {
      blocks.push(`
        <div>
          <div class="section-caption" style="margin-bottom:6px">Runner 诊断输出 (stderr)</div>
          <pre class="raw-markdown-box mono">${escapeHtml(data.runner_stderr)}</pre>
        </div>
      `);
    }
    if (data.test_output) {
      blocks.push(`
        <div>
          <div class="section-caption" style="margin-bottom:6px">统一验收输出 (Exit ${data.test_exit_code ?? "-"})</div>
          <pre class="raw-markdown-box mono">${escapeHtml(data.test_output)}</pre>
        </div>
      `);
    }
    if (!blocks.length) {
      blocks.push(`<div class="empty-mini">当前槽位暂无可展示的建议文本或执行输出</div>`);
    }
    $("artifact-drawer-body").innerHTML = blocks.join("");
    $("artifact-drawer-backdrop").hidden = false;
  } catch (err) {
    showToast(`读取候选产物失败：${err.message}`, "error");
  }
}

function closeArtifactDrawer() {
  $("artifact-drawer-backdrop").hidden = true;
}

async function selectArenaRun(runId) {
  state.activeRunId = runId;
  renderArenaRunsPills();
  try {
    const detail = await apiFetch(`/api/arena/runs/${encodeURIComponent(runId)}`);
    state.activeRun = detail;
    renderActiveArenaRun();
    syncArenaPolling();
  } catch (err) {
    showToast(`加载盲评详情失败：${err.message}`, "error");
  }
}

async function loadArenaRuns(opts = { reloadDetail: true }) {
  try {
    const res = await apiFetch("/api/arena/runs");
    state.runs = res.runs || [];
    if (!state.activeRunId && state.runs.length > 0) {
      state.activeRunId = state.runs[0].id;
    }
    renderArenaRunsPills();
    if (state.activeRunId && opts.reloadDetail !== false) {
      await selectArenaRun(state.activeRunId);
    } else if (!state.activeRunId) {
      state.activeRun = null;
      renderActiveArenaRun();
      stopArenaPolling();
    }
  } catch (err) {
    showToast(`读取盲评列表失败：${err.message}`, "error");
  }
}

async function submitCreateArena(ev) {
  ev.preventDefault();
  const targets = $("arena-targets").value
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  if (!targets.length) {
    showToast("请填写至少一个目标文件或符号", "error");
    return;
  }
  const spec1 = readSlotSpecFromForm(1);
  const spec2 = readSlotSpecFromForm(2);
  if (!spec1.model_name || !spec2.model_name) {
    showToast("请为两个候选槽位填写有效的模型名称", "error");
    return;
  }

  const btn = $("btn-submit-arena");
  btn.disabled = true;
  try {
    const created = await apiFetch("/api/arena/runs", {
      method: "POST",
      body: {
        repo_path: $("arena-repo").value.trim(),
        targets,
        title: $("arena-title").value.trim(),
        prompt: $("arena-prompt").value.trim(),
        category: $("arena-category").value,
        test_cmd: $("arena-test-cmd").value.trim(),
        slot_specs: [spec1, spec2],
      },
    });
    // 提交后立即重置表单状态并收起抽屉，防止界面残留输入映射
    $("arena-title").value = "";
    $("arena-prompt").value = "";
    applyComboPreset("sol_vs_carbon");
    $("arena-create-drawer").hidden = true;

    state.activeRunId = created.id;
    state.activeRun = created;
    await loadArenaRuns();
    showToast(
      created.status === "running"
        ? "盲评任务已异步入队，后台正在并行执行并自动同步状态"
        : "盲评对局已创建，双候选已随机分配至匿名槽位",
      "success"
    );
  } catch (err) {
    showToast(`创建盲评失败：${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
}

/* ==================== 视图 3：模型效能账本 ==================== */

function renderLedger(data) {
  state.ledgerData = data;
  const totals = data.totals || { entries: 0, models: 0, saved_tokens: 0, overall_first_pass_rate: 0 };

  $("kpi-entries").textContent = Number(totals.entries || 0).toLocaleString();
  $("kpi-models").textContent = Number(totals.models || 0).toLocaleString();
  $("kpi-pass-rate").textContent = `${((totals.overall_first_pass_rate || 0) * 100).toFixed(1)}%`;
  $("kpi-saved-tokens").textContent = Number(totals.saved_tokens || 0).toLocaleString();

  const pillsWrap = $("ledger-category-pills");
  const cats = ["all", ...(data.categories || [])];
  pillsWrap.innerHTML = cats.map((cat) => {
    const active = state.ledgerCategory === cat ? "active" : "";
    const label = cat === "all" ? "全部类别" : cat;
    return `<button type="button" class="cat-pill ${active}" data-action="filter-ledger-category" data-category="${escapeHtml(cat)}">${escapeHtml(label)}</button>`;
  }).join("");

  $("chart-rates-stage").innerHTML = renderRateComparisonSvg(data.by_model || []);
  $("chart-efficiency-stage").innerHTML = renderEfficiencySvg(data.by_model || []);

  const tableWrap = $("ledger-table-wrap");
  const rows = data.summary || [];
  if (!rows.length) {
    tableWrap.innerHTML = `
      <div class="empty-state">
        <h4>当前筛选下尚无已揭晓的账本记录</h4>
        <p>完成盲评竞技场的裁决揭晓后，各模型的一次通过率、胜率与节省 Token 数据将自动汇总于此。</p>
      </div>
    `;
    return;
  }

  tableWrap.innerHTML = `
    <table class="data-table">
      <thead>
        <tr>
          <th>模型名称</th>
          <th>任务类别</th>
          <th>评测轮数</th>
          <th>一次通过率</th>
          <th>盲评胜率</th>
          <th>平均耗时</th>
          <th>累计节省 Token</th>
          <th>实测消耗 / 估算成本</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((r) => {
          const costStr = r.est_cost_usd !== null && r.est_cost_usd !== undefined
            ? `$${Number(r.est_cost_usd).toFixed(4)}`
            : "本机 / 零 Key";
          const tokStr = r.total_tokens !== null && r.total_tokens !== undefined
            ? `${Number(r.total_tokens).toLocaleString()} tok · ${costStr}`
            : costStr;
          return `
            <tr>
              <td><strong>${escapeHtml(r.model_name)}</strong></td>
              <td><span class="meta-tag">${escapeHtml(r.task_category)}</span></td>
              <td class="mono">${r.entries}</td>
              <td class="mono accent-indigo">${((r.first_pass_rate || 0) * 100).toFixed(1)}%</td>
              <td class="mono accent-emerald">${((r.win_rate || 0) * 100).toFixed(1)}%</td>
              <td class="mono">${Math.round(r.avg_duration_ms || 0).toLocaleString()} ms</td>
              <td class="mono">-${Number(r.saved_tokens || 0).toLocaleString()}</td>
              <td class="mono muted-hint">${escapeHtml(tokStr)}</td>
            </tr>
          `;
        }).join("")}
      </tbody>
    </table>
  `;
}

async function loadLedgerSummary() {
  try {
    const q = state.ledgerCategory && state.ledgerCategory !== "all"
      ? `?category=${encodeURIComponent(state.ledgerCategory)}`
      : "";
    const data = await apiFetch(`/api/ledger/summary${q}`);
    renderLedger(data);
  } catch (err) {
    showToast(`加载效能账本失败：${err.message}`, "error");
  }
}

/* ==================== 全局事件委托与绑定 ==================== */

function bindEvents() {
  document.querySelectorAll(".view-tab").forEach((tab) => {
    tab.addEventListener("click", () => switchView(tab.dataset.view));
  });

  document.addEventListener("visibilitychange", () => {
    syncArenaPolling();
  });

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !$("artifact-drawer-backdrop").hidden) {
      closeArtifactDrawer();
      return;
    }
    const tag = document.activeElement?.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || ev.metaKey || ev.ctrlKey || ev.altKey) {
      return;
    }
    if (ev.key === "1") switchView("slicer");
    if (ev.key === "2") switchView("arena");
    if (ev.key === "3") switchView("ledger");
  });

  $("btn-refresh-health").addEventListener("click", () => loadHealth(true));
  $("btn-inspect-repo").addEventListener("click", () => inspectRepo(false));
  $("explorer-file-select").addEventListener("change", renderExplorerSymbols);
  $("btn-add-whole-file").addEventListener("click", () => {
    const file = $("explorer-file-select").value;
    if (file) addSliceTarget(file);
  });

  $("btn-add-target").addEventListener("click", () => {
    const inp = $("slice-target-input");
    if (inp.value.trim()) {
      addSliceTarget(inp.value.trim());
      inp.value = "";
    }
  });
  $("slice-target-input").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      $("btn-add-target").click();
    }
  });

  const syncBudget = (rangeId, numId, labelId) => {
    const r = $(rangeId);
    const n = $(numId);
    const lbl = $(labelId);
    r.addEventListener("input", () => {
      n.value = r.value;
      lbl.textContent = Number(r.value).toLocaleString();
    });
    n.addEventListener("input", () => {
      r.value = n.value;
      lbl.textContent = Number(n.value || 0).toLocaleString();
    });
  };
  syncBudget("slice-token-range", "slice-token-budget", "val-token-budget");
  syncBudget("slice-chars-range", "slice-max-chars", "val-max-chars");

  $("slice-form").addEventListener("submit", submitSlice);

  document.querySelectorAll("[data-preview-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.slicePreviewMode = btn.dataset.previewMode;
      document.querySelectorAll("[data-preview-mode]").forEach((b) => b.classList.toggle("active", b === btn));
      renderSlicePreviewBody();
    });
  });

  $("btn-copy-markdown").addEventListener("click", () => {
    if (state.currentSlice) {
      copyText(state.currentSlice.markdown || "", "已复制切片 Markdown");
    }
  });

  $("btn-copy-handoff-prompt").addEventListener("click", () => {
    if (state.currentSlice) {
      copyText(buildHandoffPrompt(state.currentSlice), "已复制完整交接 Prompt");
    }
  });

  $("btn-send-to-arena").addEventListener("click", () => {
    if (!state.currentSlice) return;
    $("arena-repo").value = state.currentSlice.query?.repo_path || "";
    $("arena-targets").value = (state.currentSlice.query?.targets || []).join(", ");
    $("arena-create-drawer").hidden = false;
    switchView("arena");
    showToast("已将当前切片仓库与目标带入盲评竞技场", "info");
  });

  // 槽位配置联动监听
  [1, 2].forEach((idx) => {
    $(`spec-runner-${idx}`).addEventListener("change", () => {
      document.querySelectorAll("[data-action='apply-combo-preset']").forEach((b) => b.classList.remove("active"));
      syncSlotSpecControls(idx);
    });
    $(`spec-model-select-${idx}`).addEventListener("change", (ev) => {
      const customInp = $(`spec-model-custom-${idx}`);
      customInp.hidden = ev.target.value !== "__custom__";
      if (!customInp.hidden) customInp.focus();
    });
  });

  $("btn-toggle-create-arena").addEventListener("click", () => {
    const drawer = $("arena-create-drawer");
    drawer.hidden = !drawer.hidden;
  });
  $("btn-close-create-arena").addEventListener("click", () => {
    $("arena-create-drawer").hidden = true;
  });
  $("btn-refresh-arena").addEventListener("click", () => loadArenaRuns());
  $("arena-create-form").addEventListener("submit", submitCreateArena);
  $("btn-refresh-ledger").addEventListener("click", () => loadLedgerSummary());

  // 抽屉关闭与复制
  $("btn-close-artifact").addEventListener("click", closeArtifactDrawer);
  $("artifact-drawer-backdrop").addEventListener("click", (ev) => {
    if (ev.target.id === "artifact-drawer-backdrop") closeArtifactDrawer();
  });
  $("btn-copy-artifact").addEventListener("click", () => {
    if (state.activeArtifactText) {
      copyText(state.activeArtifactText, "已复制候选建议内容");
    }
  });

  // 统一动态动作委托
  document.body.addEventListener("click", async (ev) => {
    const target = ev.target.closest("[data-action]");
    if (!target) return;
    const action = target.dataset.action;

    if (action === "remove-slice-target") {
      const idx = Number(target.dataset.index);
      state.sliceTargets.splice(idx, 1);
      renderSliceTargetChips();
      renderExplorerSymbols();
    } else if (action === "toggle-symbol-target") {
      const sym = target.dataset.target;
      const idx = state.sliceTargets.indexOf(sym);
      if (idx >= 0) {
        state.sliceTargets.splice(idx, 1);
      } else {
        state.sliceTargets.push(sym);
      }
      renderSliceTargetChips();
      renderExplorerSymbols();
    } else if (action === "load-slice-item") {
      try {
        const detail = await apiFetch(`/api/slices/${encodeURIComponent(target.dataset.id)}`);
        if (detail.query?.targets) {
          state.sliceTargets = [...detail.query.targets];
          renderSliceTargetChips();
        }
        renderSliceView(detail);
        loadSliceHistory();
      } catch (err) {
        showToast(`读取历史切片失败：${err.message}`, "error");
      }
    } else if (action === "filter-slice-kind") {
      state.sliceSectionFilter = target.dataset.kind;
      state.slicePreviewMode = "sections";
      $("btn-mode-sections").classList.add("active");
      $("btn-mode-markdown").classList.remove("active");
      renderSlicePreviewBody();
    } else if (action === "jump-slice-file") {
      state.sliceSectionFilter = "all";
      state.slicePreviewMode = "sections";
      renderSlicePreviewBody();
      const el = document.querySelector(`[data-section-file="${CSS.escape(target.dataset.file)}"]`);
      if (el) el.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } else if (action === "apply-combo-preset") {
      applyComboPreset(target.dataset.preset);
    } else if (action === "select-arena-run") {
      await selectArenaRun(target.dataset.id);
    } else if (action === "copy-text") {
      await copyText(target.dataset.copy || "", target.dataset.msg || "已复制");
    } else if (action === "open-artifact-drawer") {
      await openArtifactDrawer(target.dataset.runId, target.dataset.slot);
    } else if (action === "toggle-diff-file") {
      const card = target.closest(".diff-file");
      if (card) card.classList.toggle("collapsed");
    } else if (action === "expand-all-diff" || action === "collapse-all-diff") {
      const scope = target.dataset.targetScope;
      const collapse = action === "collapse-all-diff";
      document.querySelectorAll(`.diff-file[data-diff-scope="${CSS.escape(scope)}"]`).forEach((el) => {
        el.classList.toggle("collapsed", collapse);
      });
    } else if (action === "collect-slot") {
      target.disabled = true;
      const origText = target.textContent;
      target.textContent = "验收执行中…";
      try {
        await apiFetch(
          `/api/arena/runs/${encodeURIComponent(target.dataset.runId)}/candidates/${encodeURIComponent(target.dataset.slot)}/collect`,
          { method: "POST", body: {} }
        );
        await selectArenaRun(target.dataset.runId);
        await loadArenaRuns({ reloadDetail: false });
        showToast(`已完成 ${target.dataset.slot === "slot_a" ? "Slot A" : "Slot B"} 改动回收与验收`, "success");
      } catch (err) {
        showToast(`回收失败：${err.message}`, "error");
        target.disabled = false;
        target.textContent = origText;
      }
    } else if (action === "cancel-run") {
      target.disabled = true;
      try {
        const cancelled = await apiFetch(
          `/api/arena/runs/${encodeURIComponent(target.dataset.runId)}/cancel`,
          { method: "POST", body: {} }
        );
        state.activeRun = cancelled;
        renderActiveArenaRun();
        syncArenaPolling();
        await loadArenaRuns({ reloadDetail: false });
        showToast("已停止当前轮次后台自动任务，工作区已保留", "info");
      } catch (err) {
        showToast(`停止失败：${err.message}`, "error");
        target.disabled = false;
      }
    } else if (action === "pick-verdict") {
      state.selectedVerdict = target.dataset.verdict;
      renderActiveArenaRun({ preserveScroll: true });
    } else if (action === "submit-verdict") {
      target.disabled = true;
      try {
        const revealed = await apiFetch(
          `/api/arena/runs/${encodeURIComponent(target.dataset.runId)}/decide`,
          { method: "POST", body: { winner: state.selectedVerdict } }
        );
        state.activeRun = revealed;
        renderActiveArenaRun();
        stopArenaPolling();
        await loadArenaRuns({ reloadDetail: false });
        showToast("盲评已揭晓！真实模型身份与胜负记录已写入账本", "success");
      } catch (err) {
        showToast(`提交裁决失败：${err.message}`, "error");
        target.disabled = false;
      }
    } else if (action === "cleanup-run") {
      target.disabled = true;
      try {
        const cleaned = await apiFetch(
          `/api/arena/runs/${encodeURIComponent(target.dataset.runId)}/cleanup`,
          { method: "POST", body: {} }
        );
        state.activeRun = cleaned;
        renderActiveArenaRun();
        stopArenaPolling();
        await loadArenaRuns({ reloadDetail: false });
        showToast("已安全清理临时 Worktree、临时分支与交接文件", "success");
      } catch (err) {
        showToast(`清理失败：${err.message}`, "error");
        target.disabled = false;
      }
    } else if (action === "filter-ledger-category") {
      state.ledgerCategory = target.dataset.category;
      await loadLedgerSummary();
    }
  });
}

async function bootstrap() {
  renderSliceTargetChips();
  applyComboPreset("sol_vs_carbon");
  bindEvents();
  await Promise.all([loadHealth(false), loadSliceHistory()]);
  await inspectRepo(true);
}

bootstrap();
