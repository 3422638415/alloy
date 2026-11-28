// Alloy Studio v1.0 主控逻辑（零外网依赖 ES6，覆盖智能路由推荐、语义混合切片、盲评竞技场、DAG 流水线与项目记忆库）

import {
  KIND_META,
  buildHandoffPrompt,
  detectFileLanguage,
  escapeHtml,
  renderCodeBlock,
  renderLangBadge,
} from "./modules/highlight.js";
import { parseUnifiedDiff, renderUnifiedDiff } from "./modules/diff.js";
import { renderEfficiencySvg, renderRateComparisonSvg } from "./modules/charts.js";
import { renderPipelineDagSvg } from "./modules/dag_svg.js";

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

const PIPE_PRESETS = {
  ollama_auto: {
    implement: { runner: "ollama_http", model: "qwen3.5:9b" },
    fix: { runner: "ollama_http", model: "qwen3.5:9b" },
    review: { runner: "ollama_http", model: "qwen3.5:9b" },
  },
  carbon_handoff: {
    implement: { runner: "handoff_pack", model: "Gemini 4 Carbon" },
    fix: { runner: "handoff_pack", model: "Gemini 4 Carbon" },
    review: { runner: "handoff_pack", model: "Gemini 4 Carbon" },
  },
  hybrid_review: {
    implement: { runner: "ollama_http", model: "qwen3.5:9b" },
    fix: { runner: "ollama_http", model: "qwen3.5:9b" },
    review: { runner: "handoff_pack", model: "Gemini 4 Carbon" },
  },
};

const FACT_CAT_LABELS = {
  architecture: { text: "架构", cls: "kind-target" },
  contract: { text: "契约", cls: "kind-dependency" },
  pitfall: { text: "坑点", cls: "kind-stack" },
  decision: { text: "决策", cls: "kind-test" },
};

const state = {
  activeView: "slicer",
  health: null,
  repoInspect: null,
  sliceTargets: ["alloy/arena.py:Arena.decide"],
  currentSlice: null,
  slicePreviewMode: "sections",
  sliceSectionFilter: "all",

  // 盲评竞技场状态
  runs: [],
  activeRunId: null,
  activeRun: null,
  prevSlotStates: {},
  selectedVerdict: "slot_a",
  applyPreviewByRun: {},
  pollTimer: null,
  pollInFlight: false,

  // DAG 流水线状态
  pipeTemplate: null,
  pipelines: [],
  activePipeId: null,
  activePipe: null,
  selectedDagNode: null,
  pipePollTimer: null,
  pipePollInFlight: false,

  // 项目记忆库状态
  memoryCat: "all",
  memoryData: null,

  // 侧滑抽屉、主题与效能账本
  themePref: "light",
  activeArtifactText: "",
  ledgerCategory: "all",
  ledgerData: null,
  routeStatsData: null,
  routerBias: "balanced",
  routerRecommendation: null,
};

const $ = (id) => document.getElementById(id);

function resolveEffectiveTheme(pref) {
  if (pref === "dark") return "dark";
  if (pref === "system") {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  return "light";
}

function applyThemePref(pref, persist = true) {
  const normalized = ["light", "dark", "system"].includes(pref) ? pref : "light";
  state.themePref = normalized;
  const effective = resolveEffectiveTheme(normalized);
  document.documentElement.setAttribute("data-theme", effective);
  document.documentElement.setAttribute("data-theme-pref", normalized);
  if (persist) {
    try {
      localStorage.setItem("alloy_theme_pref", normalized);
    } catch {
      // 忽略隐私窗口限制
    }
  }
  document.querySelectorAll("[data-action='set-theme']").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.themePref === normalized);
  });
}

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
  }, 3400);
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

/* ==================== 视图切换与按需单飞轮询管理 ==================== */

function stopArenaPolling() {
  if (state.pollTimer !== null) {
    window.clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }
}

function stopPipelinePolling() {
  if (state.pipePollTimer !== null) {
    window.clearTimeout(state.pipePollTimer);
    state.pipePollTimer = null;
  }
}

function hasInFlightCandidates(run) {
  if (!run) return false;
  if (run.status === "running" || run.status === "cancelling") return true;
  return (run.candidates || []).some((c) => c.status === "queued" || c.status === "executing");
}

function hasActivePipeline(pipe) {
  if (!pipe) return false;
  return ["initializing", "queued", "running"].includes(pipe.status);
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
      // 跳过瞬时抖动
    } finally {
      state.pollInFlight = false;
      syncArenaPolling();
    }
  }, POLL_INTERVAL_MS);
}

function syncPipelinePolling() {
  stopPipelinePolling();
  if (
    state.activeView !== "pipeline" ||
    document.visibilityState !== "visible" ||
    !state.activePipeId ||
    !hasActivePipeline(state.activePipe)
  ) {
    return;
  }
  state.pipePollTimer = window.setTimeout(async () => {
    state.pipePollTimer = null;
    if (state.pipePollInFlight || !state.activePipeId || state.activeView !== "pipeline") {
      syncPipelinePolling();
      return;
    }
    state.pipePollInFlight = true;
    try {
      const fresh = await apiFetch(`/api/pipelines/${encodeURIComponent(state.activePipeId)}`);
      const wasActive = hasActivePipeline(state.activePipe);
      state.activePipe = fresh;
      renderActivePipeline();
      if (wasActive && !hasActivePipeline(fresh)) {
        await loadPipelines({ reloadDetail: false });
      }
    } catch {
      // 跳过瞬时抖动
    } finally {
      state.pipePollInFlight = false;
      syncPipelinePolling();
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
  ["slicer", "arena", "pipeline", "memory", "ledger"].forEach((v) => {
    const panel = $(`view-${v}`);
    if (panel) {
      panel.hidden = v !== viewName;
      panel.classList.toggle("active", v === viewName);
    }
  });
  stopArenaPolling();
  stopPipelinePolling();

  if (viewName === "arena") {
    loadArenaRuns();
  } else if (viewName === "pipeline") {
    ensurePipelineTemplate();
    loadPipelines();
  } else if (viewName === "memory") {
    refreshMemorySourceOptions();
    loadMemoryFacts();
  } else if (viewName === "ledger") {
    loadLedgerSummary();
  }
}

/* ==================== 顶部本机健康探测与候选联动 ==================== */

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
  const spec = { runner_type: runnerType, model_name: modelName };
  if (effortVal && runnerType !== "ollama_http") {
    spec.reasoning_effort = effortVal;
  }
  return spec;
}

async function loadHealth(force = false) {
  try {
    const data = await apiFetch(`/api/health${force ? "?refresh=1" : ""}`);
    state.health = data;
    for (const id of ["slice-repo", "arena-repo", "pipe-repo", "memory-repo-input"]) {
      const inp = $(id);
      if (inp && !inp.value) inp.value = data.default_repo || "";
    }

    updateRunnerPill("pill-codex", "meta-codex", data.runners?.codex_cli, (info, ok) => ({
      short: ok ? String(info.version || "就绪").replace(/^codex-cli\s+/i, "").split("-")[0] : "离线",
      tooltip: ok ? `路径：${info.executable}\n版本：${info.version}` : (info?.detail || "不可用"),
    }));

    updateRunnerPill("pill-ollama", "meta-ollama", data.runners?.ollama_http, (info, ok) => {
      if (!ok) {
        return { short: "离线", tooltip: `${info?.endpoint || ""}\n${info?.detail || ""}` };
      }
      const models = (info.models || []).filter((m) => !m.startsWith("bge-"));
      return {
        short: models.length ? models[0].replace(/:latest$/, "") : "在线",
        tooltip: `Ollama 接口：${info.endpoint}\n已安装模型：${(info.models || []).join(", ") || "无"}`,
      };
    });

    const sem = data.semantic_search || {};
    updateRunnerPill("pill-bge", "meta-bge", { available: Boolean(sem.ready), ...sem }, (info, ok) => {
      const cacheEntries = Number(info?.cache?.entries || 0);
      return {
        short: ok ? (cacheEntries > 0 ? `缓存 ${cacheEntries}` : "就绪") : "降级",
        tooltip: `${info?.detail || ""}\n模型：${info?.model || "bge-m3:latest"}\n增量向量缓存：${cacheEntries} 条`,
      };
    });

    updateRunnerPill("pill-handoff", "meta-handoff", data.runners?.handoff_pack, (info) => ({
      short: "就绪",
      tooltip: `Antigravity / Carbon 交接目录：${info?.handoff_dir || ""}`,
    }));

    syncSlotSpecControls(1, $("spec-model-select-1")?.value || "gpt-6.2-sol", $("spec-effort-1")?.value || "medium");
    syncSlotSpecControls(2, $("spec-model-select-2")?.value || "Gemini 4 Carbon", $("spec-effort-2")?.value || "");
  } catch (err) {
    showToast(`健康检查失败：${err.message}`, "error");
  }
}

/* ==================== 视图 1：AST 多语言切片器（含项目记忆注入） ==================== */

function renderSliceTargetChips() {
  const wrap = $("slice-targets-chips");
  if (!state.sliceTargets.length) {
    wrap.innerHTML = `<span class="muted-hint">请至少添加 1 个文件或符号目标</span>`;
    return;
  }
  wrap.innerHTML = state.sliceTargets.map((t, idx) => {
    const lang = detectFileLanguage(t);
    return `
      <span class="target-pill">
        ${renderLangBadge(lang)}
        <span>${escapeHtml(t)}</span>
        <button type="button" data-action="remove-slice-target" data-index="${idx}" aria-label="移除目标">✕</button>
      </span>
    `;
  }).join("");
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
    box.innerHTML = `<span class="muted-hint">此文件无显式符号定义，可直接点击「+ 整文件」</span>`;
    return;
  }
  box.innerHTML = fileObj.symbols.map((sym) => {
    const selected = state.sliceTargets.includes(sym.target) ? "selected" : "";
    const shortKind = sym.kind === "class" || sym.kind === "struct" ? sym.kind : "fn";
    return `
      <button type="button" class="sym-chip ${selected}" data-action="toggle-symbol-target" data-target="${escapeHtml(sym.target)}">
        <span class="sym-kind">${escapeHtml(shortKind)}</span>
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
    const langPills = Object.entries(info.language_counts || {})
      .map(([lang, n]) => `${renderLangBadge(lang)} <span class="mono" style="font-size:11px">${n}</span>`)
      .join(" ");
    $("repo-meta-bar").innerHTML = `
      <span class="meta-tag">分支 ${escapeHtml(info.branch || "HEAD")}@${escapeHtml(info.head || "-")}</span>
      <span class="meta-tag">${info.source_file_count ?? info.python_file_count} 个源码文件</span>
      <span class="meta-tag">${info.symbol_count} 个符号</span>
      ${langPills}
    `;
    const explorer = $("symbol-explorer");
    const select = $("explorer-file-select");
    if (info.files && info.files.length > 0) {
      explorer.hidden = false;
      select.innerHTML = info.files.map(
        (f) => `<option value="${escapeHtml(f.path)}">[${escapeHtml(f.language || "Code")}] ${escapeHtml(f.path)} (${f.symbols.length} 符号 · ${f.lines} 行)</option>`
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
    : "已完成多语言静态依赖切片（预算内完整保留核心上下文）";
  $("slice-saving-pct").textContent = ratio >= 0 ? `-${pctStr}` : `+${Math.abs(ratio * 100).toFixed(1)}%`;
  $("slice-saving-delta").textContent = savedDelta >= 0
    ? `净省 ${savedDelta.toLocaleString()} Tokens`
    : `微型仓头部开销 +${Math.abs(savedDelta)} Tokens`;

  $("bar-full-stats").textContent = `${fullTok.toLocaleString()} Tokens · ${(slice.full_repo_chars || 0).toLocaleString()} 字符`;
  $("bar-sliced-stats").textContent = `${slicedTok.toLocaleString()} Tokens · ${(slice.sliced_chars || 0).toLocaleString()} 字符`;

  const slicedWidth = fullTok > 0 ? Math.min(100, Math.max(3, (slicedTok / fullTok) * 100)) : 0;
  $("bar-sliced-fill").style.width = `${slicedWidth.toFixed(1)}%`;

  // v0.3 语义混合检索与增量向量缓存反馈条
  const retBar = $("slice-retrieval-bar");
  const rMeta = slice.retrieval_meta || null;
  if (rMeta) {
    retBar.hidden = false;
    const mode = rMeta.mode || "lexical";
    const totalLookups = Number(rMeta.cache_hits || 0) + Number(rMeta.cache_misses || 0);
    const modeBadge = mode === "hybrid"
      ? `<span class="retrieval-mode-pill mode-hybrid">混合召回 (Hybrid RRF · ${escapeHtml(rMeta.model || "bge-m3")})</span>`
      : mode === "lexical_fallback"
        ? `<span class="retrieval-mode-pill mode-fallback">离线词法降级 (Lexical Fallback)</span>`
        : `<span class="retrieval-mode-pill mode-lexical">静态词法检索 (Lexical)</span>`;
    const cacheText = totalLookups > 0
      ? `<span class="meta-tag">向量缓存命中 ${rMeta.cache_hits} / ${totalLookups}</span>`
      : "";
    const semAddedText = mode === "hybrid"
      ? `<span class="meta-tag">语义补充 ${Number(rMeta.semantic_added || 0)} 处跨文件签名</span>`
      : "";
    const fallbackHint = rMeta.fallback_reason
      ? `<span class="text-tone-orange" style="font-size:11.5px">${escapeHtml(rMeta.fallback_reason)}</span>`
      : "";
    retBar.innerHTML = `
      <div class="toolbar-actions">${modeBadge}${semAddedText}${cacheText}</div>
      ${fallbackHint}
    `;
  } else {
    retBar.hidden = true;
    retBar.innerHTML = "";
  }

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
      const lang = f.language || detectFileLanguage(f.path);
      return `<button type="button" class="dep-chip" data-action="jump-slice-file" data-file="${escapeHtml(f.path)}">${renderLangBadge(lang)}<span>${escapeHtml(f.path)}</span></button>`;
    }),
  ];
  $("slice-file-chips").innerHTML = filterChips.join("");

  // 渲染命中的跨会话项目记忆条目
  const memBox = $("slice-memory-hits");
  const hits = slice.memory_hits || [];
  if (hits.length > 0) {
    memBox.hidden = false;
    memBox.innerHTML = `
      <div class="label-row">
        <span class="section-caption text-tone-purple">已自动挂载关联项目记忆（${hits.length} 条计入预算头部）</span>
      </div>
      ${hits.map((h) => {
        const catMeta = FACT_CAT_LABELS[h.category] || { text: h.category, cls: "kind-memory" };
        return `
          <div class="memory-hit-item">
            <span class="kind-badge ${catMeta.cls}">${escapeHtml(catMeta.text)}</span>
            <code class="mono text-tone-purple">${escapeHtml(h.key)}</code>
            <span>${escapeHtml(h.summary)}</span>
          </div>
        `;
      }).join("")}
    `;
  } else {
    memBox.hidden = true;
    memBox.innerHTML = "";
  }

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
  $("btn-send-to-pipeline").disabled = false;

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
    const isCode = !["history", "stack", "memory"].includes(sec.kind);
    const filePrefix = (sec.source || "").split(":")[0];
    const lang = isCode ? detectFileLanguage(filePrefix) : "";
    const lineRange = sec.start_line ? `L${sec.start_line}${sec.end_line ? `-L${sec.end_line}` : ""}` : "";
    return `
      <div class="slice-section-block" data-section-file="${escapeHtml(filePrefix)}" data-section-idx="${i}">
        <div class="slice-section-head">
          <span>
            <span class="kind-badge ${meta.cls}">${meta.label}</span>
            ${renderLangBadge(lang)}
            ${escapeHtml(sec.source || "上下文")}
          </span>
          <span class="muted-hint">${escapeHtml(lineRange)}</span>
        </div>
        ${renderCodeBlock(sec.text, sec.start_line ?? 1, isCode)}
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
    // 忽略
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
    showToast("请至少指定一个切片目标文件或符号", "error");
    return;
  }
  const btn = $("btn-run-slice");
  btn.disabled = true;
  try {
    const payload = {
      repo_path: $("slice-repo").value.trim(),
      targets: state.sliceTargets,
      error_stack: $("slice-error-stack").value,
      include_memory: Boolean($("slice-include-memory").checked),
      semantic_assist: Boolean($("slice-semantic-assist").checked),
      query_hint: $("slice-query-hint").value.trim(),
      token_budget: Number($("slice-token-budget").value) || 8000,
      max_chars: Number($("slice-max-chars").value) || 32000,
    };
    const result = await apiFetch("/api/slice", { method: "POST", body: payload });
    renderSliceView(result);
    await Promise.all([loadSliceHistory(), loadHealth(false)]);
    showToast("最小上下文切片已生成并落库", "success");
  } catch (err) {
    showToast(`切片失败：${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
}

/* ==================== 视图 2：双槽盲评竞技场（含补丁 Dry-Run → 3-Way 应用） ==================== */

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
    <div class="slot-error-banner">诊断状态：${escapeHtml(cand.error_message)}</div>
  ` : "";

  const showArtifactBtn = Boolean(cand.has_artifact) || Boolean(run.revealed);
  const artifactBtnLabel = cand.has_artifact ? "预览生成建议（只读）" : "查看执行报告";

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

function renderPatchApplyGuardPanel(run) {
  const preview = state.applyPreviewByRun[run.id];
  if (!preview) return "";

  const isOk = Boolean(preview.clean_worktree && preview.applicable);
  const isApplied = Boolean(preview.applied);
  const cls = isOk ? "apply-ok" : "apply-blocked";
  const filesStr = (preview.files || []).join(", ") || "无";
  const conflicts = preview.conflicts || [];

  return `
    <div class="apply-guard-panel ${cls}" id="arena-apply-guard-panel">
      <div class="label-row">
        <strong>${isApplied ? "✓ 补丁已通过三方合并安全写入主工作区" : isOk ? "✓ 安全预检通过（零冲突，主工作区干净）" : "⛔ 安全预检阻断（已保护主工作区不被修改）"}</strong>
        <span class="mono muted-hint">影响文件：${escapeHtml(filesStr)}</span>
      </div>
      <div style="font-size:12px">${escapeHtml(preview.message || "")}</div>
      ${conflicts.length ? `<ul class="apply-conflict-list">${conflicts.map((c) => `<li>${escapeHtml(c)}</li>`).join("")}</ul>` : ""}
      ${isOk && !isApplied ? `
        <div class="toolbar-actions" style="margin-top:4px">
          <button type="button" class="btn btn-emerald btn-sm" data-action="confirm-apply-patch" data-run-id="${escapeHtml(run.id)}">
            2. 确认三方应用到主工作区 (git apply --3way)
          </button>
        </div>
      ` : ""}
    </div>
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
              <button type="button" class="btn btn-primary btn-sm" data-action="dry-run-apply-patch" data-run-id="${escapeHtml(run.id)}">
                1. 安全预检 (Dry-Run)
              </button>
              <a class="btn btn-secondary btn-sm" href="/api/arena/runs/${encodeURIComponent(run.id)}/patch" download>导出 .patch</a>
              <button type="button" class="btn btn-ghost btn-sm" data-action="extract-memory-from-run" data-run-id="${escapeHtml(run.id)}" data-repo="${escapeHtml(run.repo_path)}">
                提炼胜者记忆
              </button>
            ` : ""}
            <button type="button" class="btn ${isCleaned ? "btn-ghost" : "btn-danger-soft"} btn-sm" data-action="cleanup-run" data-run-id="${escapeHtml(run.id)}" ${isCleaned ? "disabled" : ""}>
              ${isCleaned ? "✓ 临时 Worktree 已安全清理" : "清理临时 Worktree 与分支"}
            </button>
          </div>
        </div>
        ${hasPatch ? renderPatchApplyGuardPanel(run) : ""}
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
          <span class="step-node ${step4Done ? "done" : (step3Done ? "current" : "")}">4. 应用与清理</span>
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
  const targets = $("arena-targets").value.split(",").map((s) => s.trim()).filter(Boolean);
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

/* ==================== 视图 3：DAG 流水线监控台（Pipeline Studio） ==================== */

const PIPE_STATE_LABELS = {
  initializing: { text: "初始化中", cls: "state-running" },
  queued: { text: "排队待执行", cls: "state-running" },
  running: { text: "节点执行中", cls: "state-running" },
  awaiting_handoff: { text: "暂停待人工交接", cls: "state-awaiting" },
  interrupted: { text: "异常中断 · 待核查恢复", cls: "state-awaiting" },
  completed: { text: "全部门禁通过", cls: "state-decided" },
  halted_budget: { text: "触发预算硬熔断", cls: "state-failed" },
  halted_timeout: { text: "触发超时熔断", cls: "state-failed" },
  failed: { text: "执行失败中止", cls: "state-failed" },
  cancelled: { text: "已手动取消", cls: "state-cleaned" },
};

function checkPipeCodexWarning() {
  const anyCodex = ["pipe-impl-runner", "pipe-fix-runner", "pipe-rev-runner"].some(
    (id) => $(id)?.value === "codex_cli"
  );
  const alertBox = $("pipe-codex-alert");
  if (alertBox) alertBox.hidden = !anyCodex;
}

function applyPipelinePreset(presetKey) {
  const cfg = PIPE_PRESETS[presetKey];
  if (!cfg) return;
  document.querySelectorAll("[data-action='apply-pipe-preset']").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.pipePreset === presetKey);
  });
  $("pipe-impl-runner").value = cfg.implement.runner;
  $("pipe-impl-model").value = cfg.implement.model;
  $("pipe-fix-runner").value = cfg.fix.runner;
  $("pipe-fix-model").value = cfg.fix.model;
  $("pipe-rev-runner").value = cfg.review.runner;
  $("pipe-rev-model").value = cfg.review.model;
  checkPipeCodexWarning();
}

async function ensurePipelineTemplate() {
  if (state.pipeTemplate) return state.pipeTemplate;
  try {
    const res = await apiFetch("/api/pipelines/template");
    state.pipeTemplate = res.template;
    const b = res.template?.budget;
    if (b) {
      $("pipe-max-steps").value = b.max_total_steps;
      $("pipe-max-retries").value = b.max_retries_per_stage;
      $("pipe-max-wall").value = b.max_wall_seconds;
      $("pipe-max-tokens").value = b.max_total_tokens;
      $("pipe-max-cost").value = b.max_est_cost_usd;
    }
    return state.pipeTemplate;
  } catch {
    return null;
  }
}

function buildPipelineDefinitionFromForm() {
  const base = state.pipeTemplate
    ? JSON.parse(JSON.stringify(state.pipeTemplate))
    : {
        entry: "slice",
        budget: {},
        nodes: [
          { id: "slice", kind: "slice" },
          { id: "implement", kind: "implement" },
          { id: "test", kind: "test" },
          { id: "fix", kind: "fix" },
          { id: "review", kind: "review" },
        ],
        edges: [
          { from: "slice", on: "success", to: "implement" },
          { from: "implement", on: "success", to: "test" },
          { from: "test", on: "success", to: "review" },
          { from: "test", on: "failure", to: "fix", max_retries: 2 },
          { from: "fix", on: "success", to: "test" },
          { from: "review", on: "blocked", to: "fix", max_retries: 1 },
          { from: "review", on: "success", to: "completed" },
        ],
      };

  base.budget = {
    max_total_steps: Number($("pipe-max-steps").value),
    max_retries_per_stage: Number($("pipe-max-retries").value),
    max_wall_seconds: Number($("pipe-max-wall").value),
    max_total_tokens: Number($("pipe-max-tokens").value),
    max_est_cost_usd: Number($("pipe-max-cost").value),
  };

  const stageInputs = {
    implement: { runner: $("pipe-impl-runner").value, model: $("pipe-impl-model").value.trim() },
    fix: { runner: $("pipe-fix-runner").value, model: $("pipe-fix-model").value.trim() },
    review: { runner: $("pipe-rev-runner").value, model: $("pipe-rev-model").value.trim() },
  };

  base.nodes = base.nodes.map((node) => {
    const cfg = stageInputs[node.id];
    if (!cfg) return node;
    return {
      ...node,
      runner_type: cfg.runner,
      model_name: cfg.model,
    };
  });
  return base;
}

function renderPipelinePills() {
  const wrap = $("pipeline-runs-pills");
  if (!state.pipelines.length) {
    wrap.innerHTML = `<span class="muted-hint">暂无流水线记录，点击右侧「新建 DAG 流水线」</span>`;
    return;
  }
  wrap.innerHTML = state.pipelines.map((p) => {
    const st = PIPE_STATE_LABELS[p.status] || { text: p.status, cls: "state-cleaned" };
    const active = p.id === state.activePipeId ? "active" : "";
    const shortTask = p.task.length > 22 ? `${p.task.slice(0, 22)}…` : p.task;
    return `
      <button type="button" class="run-pill-btn ${active}" data-action="select-pipeline" data-id="${escapeHtml(p.id)}">
        <span>${escapeHtml(shortTask)}</span>
        <span class="state-badge ${st.cls}">${st.text}</span>
      </button>
    `;
  }).join("");
}

function renderGaugeCard(label, usedStr, limitStr, ratio) {
  const pct = Math.min(100, Math.max(0, ratio * 100));
  const warnCls = pct >= 85 ? "gauge-warn" : "";
  return `
    <div class="panel gauge-card">
      <div class="gauge-top">
        <span class="gauge-label">${escapeHtml(label)}</span>
        <span class="gauge-nums">${escapeHtml(usedStr)} / ${escapeHtml(limitStr)}</span>
      </div>
      <div class="gauge-track">
        <div class="gauge-fill ${warnCls}" style="width: ${pct.toFixed(1)}%"></div>
      </div>
    </div>
  `;
}

function renderPipelineResumeDock(pipe) {
  if (pipe.status === "awaiting_handoff") {
    const nodesById = Object.fromEntries((pipe.definition?.nodes || []).map((n) => [n.id, n]));
    const curNode = nodesById[pipe.current_node] || { id: pipe.current_node, kind: pipe.current_node };
    const lastStep = (pipe.steps || [])[pipe.steps.length - 1];
    const handoffPath = lastStep?.artifact_path || "";
    const isReview = curNode.kind === "review";

    return `
      <div class="panel pipe-action-dock" id="pipe-handoff-dock">
        <div class="eyebrow text-tone-orange">AWAITING HANDOFF · 节点 #${pipe.step_count} (${escapeHtml(curNode.id)}) 暂停等待交接</div>
        <h3 class="panel-title">
          ${isReview
            ? "人工只读审查门禁：请核查当前流水线工作区改动（审查期间严禁修改工作区文件），填写结论后恢复"
            : `请在流水线隔离工作区完成 ${escapeHtml(curNode.id)} 阶段修改，随后点击恢复继续推进至下一节点`}
        </h3>
        <div class="handoff-bar" style="margin-top:10px;border-radius:8px;border:1px solid var(--border-subtle)">
          ${handoffPath ? `
          <div class="handoff-path-row">
            <span class="muted-hint">交接包路径：</span>
            <span class="path-code">${escapeHtml(handoffPath)}</span>
            <button type="button" class="btn btn-secondary btn-xs" data-action="copy-text" data-copy="${escapeHtml(handoffPath)}" data-msg="已复制流水线交接包路径">一键复制交接包路径</button>
          </div>` : ""}
          <div class="handoff-path-row">
            <span class="muted-hint">隔离工作区：</span>
            <span class="path-code">${escapeHtml(pipe.worktree_path)}</span>
            <button type="button" class="btn btn-ghost btn-xs" data-action="copy-text" data-copy="${escapeHtml(pipe.worktree_path)}" data-msg="已复制流水线工作区路径">复制 Worktree 路径</button>
          </div>
        </div>

        ${isReview ? `
          <div class="review-resume-form">
            <select id="pipe-review-blocking" class="select-input" style="width:210px">
              <option value="false" selected>审查通过 (blocking: false)</option>
              <option value="true">阻断并回退修复 (blocking: true)</option>
            </select>
            <input type="text" id="pipe-review-comments" class="text-input" style="flex:1;min-width:220px" placeholder="填写审查意见 comments（如：边界校验完备，准予合入）" value="人工只读审查通过" />
            <button type="button" class="btn btn-primary" data-action="resume-pipeline" data-id="${escapeHtml(pipe.id)}" data-step="${pipe.step_count}" data-is-review="1">
              提交审查结论并恢复 (Step #${pipe.step_count}) →
            </button>
          </div>
        ` : `
          <div class="review-resume-form">
            <button type="button" class="btn btn-primary" data-action="resume-pipeline" data-id="${escapeHtml(pipe.id)}" data-step="${pipe.step_count}" data-is-review="0">
              已完成修改，继续恢复执行 (Step #${pipe.step_count}) →
            </button>
          </div>
        `}
      </div>
    `;
  }

  if (pipe.status === "interrupted") {
    return `
      <div class="panel pipe-action-dock interrupted-dock" id="pipe-interrupted-dock">
        <div class="eyebrow text-tone-red">INTERRUPTED RECOVERY · 崩溃恢复保护</div>
        <h3 class="panel-title">检测到上次运行在节点 <code>${escapeHtml(pipe.current_node)}</code> 中断，引擎不会自动重放</h3>
        <p class="panel-desc">请先核查隔离工作区 <code>${escapeHtml(pipe.worktree_path)}</code> 中已落地的文件改动与剩余预算；确认安全后点击下方按钮显式重放当前节点（将消耗 1 次阶段重试额度）。</p>
        <div class="review-resume-form">
          <button type="button" class="btn btn-ghost btn-sm" data-action="copy-text" data-copy="${escapeHtml(pipe.worktree_path)}" data-msg="已复制工作区路径">复制工作区路径核查</button>
          <button type="button" class="btn btn-primary btn-sm" data-action="resume-pipeline" data-id="${escapeHtml(pipe.id)}" data-step="${pipe.step_count}" data-is-review="0">
            已核查工作区，显式重放恢复 →
          </button>
        </div>
      </div>
    `;
  }

  return "";
}

function renderActivePipeline() {
  const wrap = $("pipeline-active-container");
  const pipe = state.activePipe;
  if (!pipe) {
    wrap.innerHTML = `
      <div class="panel empty-state">
        <div class="empty-icon">
          <svg width="28" height="28" viewBox="0 0 24 24" fill="none"><circle cx="5" cy="12" r="2.5" stroke="currentColor" stroke-width="1.6"/><circle cx="12" cy="6" r="2.5" stroke="currentColor" stroke-width="1.6"/><circle cx="19" cy="17" r="2.5" stroke="currentColor" stroke-width="1.6"/><path d="M7.2 10.5l2.8-3M13.8 8l3.5 6.8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>
        </div>
        <h4>尚无选中的 DAG 流水线</h4>
        <p>点击右上角「新建 DAG 流水线」，可视化编排「切片 → 改码 → 验收 ⇄ 修复 → 审查」闭环并实时观测五重预算熔断器。</p>
      </div>
    `;
    return;
  }

  const st = PIPE_STATE_LABELS[pipe.status] || { text: pipe.status, cls: "state-cleaned" };
  const budget = pipe.definition?.budget || {
    max_total_steps: 16,
    max_retries_per_stage: 3,
    max_wall_seconds: 900,
    max_total_tokens: 32000,
    max_est_cost_usd: 0,
  };

  const stageRetryValues = Object.entries(pipe.retries || {})
    .filter(([k]) => k.startsWith("stage:"))
    .map(([, v]) => Number(v) || 0);
  const maxStageRetryUsed = stageRetryValues.length ? Math.max(...stageRetryValues) : 0;

  const createdMs = Date.parse(pipe.created_at) || Date.now();
  const wallLimit = Number(budget.max_wall_seconds) || 900;
  const elapsedSec = Math.max(0, Math.min(wallLimit, Math.round((Date.now() / 1000) - (pipe.deadline - wallLimit))));

  const costLimit = Number(budget.max_est_cost_usd) || 0;
  const costUsed = Number(pipe.est_cost_usd) || 0;
  const costRatio = costLimit > 0 ? costUsed / costLimit : (costUsed > 0 ? 1 : 0);

  const gaugesHtml = `
    <div class="budget-gauges-grid">
      ${renderGaugeCard("全局步数", String(pipe.step_count || 0), String(budget.max_total_steps), (pipe.step_count || 0) / Math.max(1, budget.max_total_steps))}
      ${renderGaugeCard("阶段峰值重试", String(maxStageRetryUsed), String(budget.max_retries_per_stage), budget.max_retries_per_stage > 0 ? maxStageRetryUsed / budget.max_retries_per_stage : (maxStageRetryUsed > 0 ? 1 : 0))}
      ${renderGaugeCard("墙钟耗时 (s)", `${elapsedSec}s`, `${wallLimit}s`, elapsedSec / Math.max(1, wallLimit))}
      ${renderGaugeCard("预留/实测 Token", Number(pipe.total_tokens || 0).toLocaleString(), Number(budget.max_total_tokens).toLocaleString(), (pipe.total_tokens || 0) / Math.max(1, budget.max_total_tokens))}
      ${renderGaugeCard("估算费用 (USD)", `$${costUsed.toFixed(4)}`, `$${costLimit.toFixed(4)}`, costRatio)}
    </div>
  `;

  const isRunning = hasActivePipeline(pipe);
  const canCancel = ["initializing", "queued", "running", "awaiting_handoff", "interrupted"].includes(pipe.status);
  const allSteps = pipe.steps || [];
  const visibleSteps = state.selectedDagNode && state.selectedDagNode !== "completed"
    ? allSteps.filter((s) => s.node_id === state.selectedDagNode)
    : allSteps;

  const stepsHtml = visibleSteps.length ? visibleSteps.map((step) => {
    const exitBadge = step.exit_code !== null && step.exit_code !== undefined
      ? `<span class="meta-tag ${step.exit_code === 0 ? "exit-pass" : "exit-fail"}">Exit ${step.exit_code}</span>`
      : "";
    return `
      <div class="step-row-card">
        <div class="step-row-head">
          <div class="run-title-line">
            <strong class="mono">#${step.seq} · ${escapeHtml(step.node_id)}</strong>
            <span class="meta-tag">状态：${escapeHtml(step.status)}</span>
            ${step.outcome ? `<span class="meta-tag">结果：${escapeHtml(step.outcome)}</span>` : ""}
            ${exitBadge}
            ${step.duration_ms !== null && step.duration_ms !== undefined ? `<span class="muted-hint mono">${step.duration_ms} ms</span>` : ""}
            ${step.charged_tokens ? `<span class="muted-hint mono">计费 ${step.charged_tokens} tok</span>` : ""}
          </div>
          <div class="toolbar-actions">
            ${step.diff_bytes > 0 ? `
              <button type="button" class="btn btn-secondary btn-xs" data-action="view-pipe-step-diff" data-id="${escapeHtml(pipe.id)}" data-seq="${step.seq}">
                查看本步 Diff (${step.diff_bytes} B)
              </button>
            ` : ""}
          </div>
        </div>
        ${step.review_comments ? `<div class="text-tone-green" style="font-size:12px">审查意见：${escapeHtml(step.review_comments)}</div>` : ""}
        ${step.diff_stat ? `<pre class="raw-markdown-box mono" style="padding:7px 10px;font-size:11px">${escapeHtml(step.diff_stat.trim())}</pre>` : ""}
        ${step.output ? `
          <details class="optional-details">
            <summary>查看步骤输出日志</summary>
            <pre class="test-output-pre mono">${escapeHtml(step.output)}</pre>
          </details>
        ` : ""}
      </div>
    `;
  }).join("") : `<div class="empty-mini">当前筛选节点尚无执行步骤记录</div>`;

  wrap.innerHTML = `
    <div class="panel run-brief-card">
      <div class="run-brief-top">
        <div>
          <div class="run-title-line">
            <h3 class="run-title">${escapeHtml(pipe.task)}</h3>
            <span class="state-badge ${st.cls}">${st.text}</span>
            ${isRunning ? '<span class="pulse-pill"><span class="pulse-dot"></span>单飞轻量轮询中</span>' : ""}
            <span class="meta-tag">游标：${escapeHtml(pipe.current_node)}</span>
            <span class="meta-tag">基准：${escapeHtml((pipe.base_commit || "").slice(0, 8))}</span>
          </div>
          ${pipe.reason ? `<p class="run-prompt-text text-tone-red">终止/熔断原因：${escapeHtml(pipe.reason)}</p>` : ""}
          <div class="run-meta-chips" style="margin-top:8px">
            <span class="meta-tag">目标：${escapeHtml((pipe.targets || []).join(", "))}</span>
            <span class="meta-tag">验收：${escapeHtml((pipe.test_cmd || []).join(" "))}</span>
          </div>
        </div>
        <div class="toolbar-actions">
          ${pipe.status === "completed" ? `
            <button type="button" class="btn btn-emerald btn-sm" data-action="extract-memory-from-pipe" data-pipe-id="${escapeHtml(pipe.id)}" data-repo="${escapeHtml(pipe.repo_path)}">
              提炼流水线记忆
            </button>
          ` : ""}
          ${canCancel ? `
            <button type="button" class="btn btn-secondary btn-sm" data-action="cancel-pipeline" data-id="${escapeHtml(pipe.id)}">
              取消流水线
            </button>
          ` : ""}
          <button type="button" class="btn ${pipe.cleaned ? "btn-ghost" : "btn-danger-soft"} btn-sm" data-action="cleanup-pipeline" data-id="${escapeHtml(pipe.id)}" ${pipe.cleaned ? "disabled" : ""}>
            ${pipe.cleaned ? "✓ 工作区已清理" : "清理隔离 Worktree"}
          </button>
        </div>
      </div>
    </div>

    ${gaugesHtml}
    ${renderPipelineResumeDock(pipe)}

    <div class="panel dag-canvas-card">
      <div class="label-row" style="margin-bottom:10px">
        <span class="section-caption">交互式条件 DAG 状态图（点击节点可筛选下方执行轨迹）</span>
        ${state.selectedDagNode ? `<button type="button" class="btn btn-ghost btn-xs" data-action="clear-dag-filter">显示全部节点步骤 (当前筛选: ${escapeHtml(state.selectedDagNode)})</button>` : ""}
      </div>
      <div class="dag-svg-wrap">
        ${renderPipelineDagSvg(pipe, state.selectedDagNode)}
      </div>
    </div>

    <div class="panel steps-card">
      <div class="panel-header">
        <h3 class="panel-title">执行步骤时间轴（共 ${allSteps.length} 步）</h3>
      </div>
      <div class="steps-list">${stepsHtml}</div>
    </div>
  `;
}

async function selectPipeline(pipeId) {
  state.activePipeId = pipeId;
  state.selectedDagNode = null;
  renderPipelinePills();
  try {
    const detail = await apiFetch(`/api/pipelines/${encodeURIComponent(pipeId)}`);
    state.activePipe = detail;
    renderActivePipeline();
    syncPipelinePolling();
  } catch (err) {
    showToast(`读取流水线状态失败：${err.message}`, "error");
  }
}

async function loadPipelines(opts = { reloadDetail: true }) {
  try {
    const res = await apiFetch("/api/pipelines");
    state.pipelines = res.pipelines || [];
    if (!state.activePipeId && state.pipelines.length > 0) {
      state.activePipeId = state.pipelines[0].id;
    }
    renderPipelinePills();
    if (state.activePipeId && opts.reloadDetail !== false) {
      await selectPipeline(state.activePipeId);
    } else if (!state.activePipeId) {
      state.activePipe = null;
      renderActivePipeline();
      stopPipelinePolling();
    }
  } catch (err) {
    showToast(`加载流水线列表失败：${err.message}`, "error");
  }
}

async function submitCreatePipeline(ev) {
  ev.preventDefault();
  const targets = $("pipe-targets").value.split(",").map((s) => s.trim()).filter(Boolean);
  if (!targets.length) {
    showToast("请填写至少一个切片目标", "error");
    return;
  }
  const btn = $("btn-submit-pipeline");
  btn.disabled = true;
  try {
    const definition = buildPipelineDefinitionFromForm();
    const created = await apiFetch("/api/pipelines", {
      method: "POST",
      body: {
        repo_path: $("pipe-repo").value.trim(),
        targets,
        task: $("pipe-task").value.trim(),
        test_cmd: $("pipe-test-cmd").value.trim(),
        definition,
      },
    });
    $("pipe-task").value = "";
    $("pipeline-create-drawer").hidden = true;
    state.activePipeId = created.id;
    state.activePipe = created;
    await loadPipelines();
    showToast("DAG 流水线已创建并入队执行", "success");
  } catch (err) {
    showToast(`创建流水线失败：${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
}

/* ==================== 视图 4：跨会话项目记忆库 ==================== */

async function refreshMemorySourceOptions() {
  try {
    const [runsRes, pipesRes] = await Promise.all([
      apiFetch("/api/arena/runs"),
      apiFetch("/api/pipelines"),
    ]);
    const winRuns = (runsRes.runs || []).filter(
      (r) => r.revealed && (r.winner_slot === "slot_a" || r.winner_slot === "slot_b")
    );
    const donePipes = (pipesRes.pipelines || []).filter((p) => p.status === "completed");

    const runSel = $("mem-from-run");
    runSel.innerHTML = winRuns.length
      ? winRuns.map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.task_title)} (${r.id.slice(0, 8)})</option>`).join("")
      : `<option value="">暂无已揭晓获胜的盲评轮次</option>`;

    const pipeSel = $("mem-from-pipe");
    pipeSel.innerHTML = donePipes.length
      ? donePipes.map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.task.slice(0, 28))} (${p.id.slice(0, 8)})</option>`).join("")
      : `<option value="">暂无已完成的 DAG 流水线</option>`;
  } catch {
    // 忽略
  }
}

function renderMemoryView(data) {
  state.memoryData = data;
  $("memory-repo-input").value = data.repo_path || $("memory-repo-input").value;
  $("memory-count-badge").textContent = `${data.count || 0} 条记忆`;

  const retPill = $("memory-retrieval-pill");
  const rMeta = data.retrieval_meta;
  if (retPill) {
    if (data.query && rMeta) {
      retPill.hidden = false;
      const mode = rMeta.match_mode || "lexical";
      const totalLookups = Number(rMeta.cache_hits || 0) + Number(rMeta.cache_misses || 0);
      retPill.className = `retrieval-mode-pill ${mode === "hybrid" ? "mode-hybrid" : mode === "lexical_fallback" ? "mode-fallback" : "mode-lexical"}`;
      if (mode === "hybrid") {
        retPill.textContent = `混合召回 · 缓存命中 ${rMeta.cache_hits}/${totalLookups}`;
      } else if (mode === "lexical_fallback") {
        retPill.textContent = "离线降级 · 关键词匹配";
      } else {
        retPill.textContent = "关键词检索";
      }
      retPill.title = rMeta.fallback_reason || `检索模型：${rMeta.model || "lexical"}`;
    } else {
      retPill.hidden = true;
      retPill.textContent = "";
    }
  }

  document.querySelectorAll("[data-action='filter-memory-cat']").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.cat === state.memoryCat);
  });

  const wrap = $("memory-facts-list");
  const facts = data.facts || [];
  if (!facts.length) {
    wrap.innerHTML = `
      <div class="empty-state">
        <h4>${data.query ? "未检索到匹配的项目记忆" : "当前筛选下暂无项目记忆"}</h4>
        <p>${data.query ? "可尝试更换自然语言关键词或清空搜索框查看全部活跃事实。" : "可在左侧选择从近期提交、盲评胜者或已完成流水线一键提炼结构化记忆。"}</p>
      </div>
    `;
    return;
  }

  wrap.innerHTML = facts.map((f) => {
    const catMeta = FACT_CAT_LABELS[f.category] || { text: f.category, cls: "kind-history" };
    let matchBadge = "";
    if (f.match_mode === "hybrid") {
      const cosStr = f.semantic_score !== null && f.semantic_score !== undefined
        ? ` · cos ${Number(f.semantic_score).toFixed(2)}`
        : "";
      matchBadge = `<span class="retrieval-mode-pill mode-hybrid">混合召回${cosStr}</span>`;
    } else if (f.match_mode === "lexical_fallback") {
      matchBadge = `<span class="retrieval-mode-pill mode-fallback">离线降级 · 关键词</span>`;
    } else if (f.match_mode === "lexical") {
      matchBadge = `<span class="retrieval-mode-pill mode-lexical">关键词</span>`;
    }
    return `
      <div class="fact-card">
        <div class="fact-main">
          <div class="fact-meta-row">
            <span class="kind-badge ${catMeta.cls}">${escapeHtml(catMeta.text)}</span>
            <span class="fact-key">${escapeHtml(f.key)}</span>
            <span class="meta-tag">置信度 ${(Number(f.confidence || 0) * 100).toFixed(0)}%</span>
            ${matchBadge}
          </div>
          <p class="fact-summary">${escapeHtml(f.summary)}</p>
          <span class="fact-sub">来源：${escapeHtml(f.source_ref)} ｜ 更新于：${escapeHtml((f.updated_at || "").slice(0, 19).replace("T", " "))}</span>
        </div>
        <button type="button" class="btn btn-danger-soft btn-xs" data-action="delete-memory-fact" data-id="${escapeHtml(f.id)}">
          移除过期条目
        </button>
      </div>
    `;
  }).join("");
}

async function loadMemoryFacts() {
  const repo = $("memory-repo-input").value.trim() || state.health?.default_repo || "";
  if (!repo) return;
  try {
    const catParam = state.memoryCat && state.memoryCat !== "all"
      ? `&category=${encodeURIComponent(state.memoryCat)}`
      : "";
    const searchQ = $("memory-search-input")?.value.trim() || "";
    const useSem = Boolean($("memory-semantic-toggle")?.checked);
    const queryParam = searchQ
      ? `&query=${encodeURIComponent(searchQ)}&semantic=${useSem ? "1" : "0"}`
      : "";
    const data = await apiFetch(`/api/memory?repo=${encodeURIComponent(repo)}${catParam}${queryParam}`);
    renderMemoryView(data);
    if (searchQ && useSem) {
      loadHealth(false);
    }
  } catch (err) {
    showToast(`查询项目记忆失败：${err.message}`, "error");
  }
}

async function submitMemoryExtract(ev) {
  ev.preventDefault();
  const repo = $("memory-repo-input").value.trim();
  if (!repo) {
    showToast("请先填写目标 Git 仓库路径", "error");
    return;
  }
  const srcType = $("mem-source-type").value;
  const body = {
    repo_path: repo,
    use_ollama: Boolean($("mem-use-ollama").checked),
  };
  if (srcType === "commit") {
    body.commit = $("mem-commit-ref").value.trim() || "HEAD";
  } else if (srcType === "from_run") {
    body.from_run = $("mem-from-run").value;
    if (!body.from_run) {
      showToast("没有可用的已揭晓获胜盲评轮次", "error");
      return;
    }
  } else if (srcType === "from_pipeline") {
    body.from_pipeline = $("mem-from-pipe").value;
    if (!body.from_pipeline) {
      showToast("没有可用的已完成流水线", "error");
      return;
    }
  }

  const btn = $("btn-extract-memory");
  btn.disabled = true;
  try {
    const res = await apiFetch("/api/memory/extract", { method: "POST", body });
    const fb = $("mem-extract-feedback");
    fb.hidden = false;
    fb.textContent = `提炼完成：共写入/更新 ${res.extracted_count} 条记忆（来源 ${res.source_ref}，敏感脱敏 ${res.redacted_count} 处，拦截纯敏感/注入 ${res.skipped_sensitive} 条）`;
    await loadMemoryFacts();
    showToast(`成功提炼 ${res.extracted_count} 条跨会话项目记忆`, "success");
  } catch (err) {
    showToast(`提炼记忆失败：${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
}

/* ==================== 侧滑抽屉与视图 5：效能账本 ==================== */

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

    const metaPills = [`<span class="meta-tag">状态：${escapeHtml(data.execution_summary || data.status)}</span>`];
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
          <div class="section-caption" style="margin-bottom:6px">只读建议产物 Markdown</div>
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

async function openPipelineStepDiffDrawer(pipeId, seq) {
  try {
    const data = await apiFetch(`/api/pipelines/${encodeURIComponent(pipeId)}?step=${encodeURIComponent(seq)}`);
    const stepObj = (data.steps || []).find((s) => s.seq === Number(seq));
    $("artifact-drawer-eyebrow").textContent = "PIPELINE STEP SNAPSHOT · 步骤工作区快照 Diff";
    $("artifact-drawer-title").textContent = `步骤 #${seq} (${stepObj?.node_id || "-"}) — Unified Diff`;
    $("artifact-drawer-meta").innerHTML = `
      <span class="meta-tag">状态：${escapeHtml(stepObj?.status || "-")}</span>
      <span class="meta-tag">结果：${escapeHtml(stepObj?.outcome || "-")}</span>
    `;
    state.activeArtifactText = data.step_diff || "";
    $("btn-copy-artifact").hidden = !state.activeArtifactText;
    $("artifact-drawer-body").innerHTML = renderUnifiedDiff(data.step_diff || "", `pipe-${pipeId}-s${seq}`);
    $("artifact-drawer-backdrop").hidden = false;
  } catch (err) {
    showToast(`加载步骤 Diff 失败：${err.message}`, "error");
  }
}

function closeArtifactDrawer() {
  $("artifact-drawer-backdrop").hidden = true;
}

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

function renderRouteStats(statsData) {
  state.routeStatsData = statsData;
  const pillsBox = $("ledger-route-summary-pills");
  const wrap = $("ledger-route-wrap");
  if (!pillsBox || !wrap) return;

  const summary = statsData?.summary || { reliable_count: 0, preliminary_count: 0, insufficient_count: 0 };
  pillsBox.innerHTML = `
    <span class="tier-pill tier-reliable">高置信 (≥10)：${summary.reliable_count || 0}</span>
    <span class="tier-pill tier-preliminary">初步参考 (3–9)：${summary.preliminary_count || 0}</span>
    <span class="tier-pill tier-insufficient">样本不足 (&lt;3)：${summary.insufficient_count || 0}</span>
  `;

  const routes = statsData?.routes || [];
  if (!routes.length) {
    wrap.innerHTML = `<div class="empty-mini">尚无已揭晓对局的路由样本，请先完成盲评对局积累统计基线</div>`;
    return;
  }

  const tierMeta = {
    reliable: { label: "高置信 · 可优先路由", cls: "tier-reliable" },
    preliminary: { label: "初步参考 · 建议继续盲评", cls: "tier-preliminary" },
    insufficient: { label: "样本不足 (<3) · 不武断推荐", cls: "tier-insufficient" },
  };

  wrap.innerHTML = `
    <div class="route-readiness-grid">
      ${routes.map((r) => {
        const tm = tierMeta[r.confidence_tier] || tierMeta.insufficient;
        return `
          <div class="route-item-card">
            <div class="label-row">
              <strong>${escapeHtml(r.model_name)}</strong>
              <span class="tier-pill ${tm.cls}">${tm.label}</span>
            </div>
            <div class="run-meta-chips">
              <span class="meta-tag">类别：${escapeHtml(r.task_category)}</span>
              <span class="meta-tag">${escapeHtml(r.runner_type)}</span>
              <span class="meta-tag">样本 n=${r.sample_count}</span>
            </div>
            <div class="label-row mono" style="font-size:11.5px;color:var(--text-secondary)">
              <span>胜率 ${((r.win_rate || 0) * 100).toFixed(0)}%</span>
              <span>一次通过 ${((r.first_pass_rate || 0) * 100).toFixed(0)}%</span>
              <span>均耗 ${Math.round(r.avg_duration_ms || 0)} ms</span>
            </div>
          </div>
        `;
      }).join("")}
    </div>
  `;
}

const ROUTER_BIAS_LABELS = {
  balanced: "均衡",
  quality: "质量优先",
  speed: "速度优先",
  low_cost: "低成本",
};

const ROUTER_TIER_META = {
  reliable: { label: "高置信 (≥10)", cls: "tier-reliable" },
  preliminary: { label: "初步参考 (3–9)", cls: "tier-preliminary" },
  insufficient: { label: "样本不足 (<3)", cls: "tier-insufficient" },
};

function renderRouterSlotCard(cand, role) {
  const isLeader = role === "leader";
  const roleLabel = isLeader ? "主力推荐 · Recommended" : "UCB 探索挑战者 · Challenger";
  const roleCls = isLeader ? "role-leader" : "role-challenger";
  const cardCls = isLeader ? "leader-card" : "challenger-card";
  if (!cand) {
    return `
      <div class="router-slot-card ${cardCls}">
        <div class="router-slot-top">
          <span class="router-role-badge ${roleCls}">${roleLabel}</span>
        </div>
        <div class="empty-mini">当前就绪运行器不足以生成该槽位候选，请检查顶栏运行器在线状态</div>
      </div>
    `;
  }

  const tm = ROUTER_TIER_META[cand.confidence_tier] || ROUTER_TIER_META.insufficient;
  const effortStr = cand.reasoning_effort ? cand.reasoning_effort : "默认";
  const scorePct = Math.max(4, Math.min(100, (Number(cand.score || 0) * 100)));
  const scoreDisplay = `${(Number(cand.score || 0) * 100).toFixed(1)} 分`;
  const wilsonDisplay = `${(Number(cand.wilson_win_low || 0) * 100).toFixed(1)}%`;
  const passWinDisplay = `${(Number(cand.first_pass_rate || 0) * 100).toFixed(0)}% / ${(Number(cand.win_rate || 0) * 100).toFixed(0)}%`;
  const ucbDisplay = `+${Number(cand.ucb_bonus || 0).toFixed(2)}`;
  const scoreTitle = isLeader
    ? `综合路由得分（UCB 探索项 ${ucbDisplay}）`
    : `综合路由得分（挑战者 UCB 探索加成 ${ucbDisplay}）`;

  const durStr = cand.avg_duration_ms !== null && cand.avg_duration_ms !== undefined
    ? `${Math.round(Number(cand.avg_duration_ms)).toLocaleString()} ms`
    : "暂无实测";
  const tokStr = cand.avg_tokens !== null && cand.avg_tokens !== undefined
    ? `${Math.round(Number(cand.avg_tokens)).toLocaleString()} tok`
    : "暂无实测";
  const costStr = cand.avg_est_cost_usd !== null && cand.avg_est_cost_usd !== undefined
    ? `$${Number(cand.avg_est_cost_usd).toFixed(4)}`
    : "暂无实测";

  return `
    <div class="router-slot-card ${cardCls}">
      <div class="router-slot-top">
        <div>
          <span class="router-role-badge ${roleCls}">${roleLabel}</span>
          <h4 class="router-model-title">${escapeHtml(cand.model_name)}</h4>
        </div>
        <span class="tier-pill ${tm.cls}">${tm.label}</span>
      </div>

      <div class="router-spec-chips">
        <span class="meta-tag mono">${escapeHtml(cand.runner_type)}</span>
        <span class="meta-tag mono">推理强度：${escapeHtml(effortStr)}</span>
        <span class="meta-tag mono">样本 n=${Number(cand.sample_count || 0)}（全局 ${Number(cand.global_model_count || 0)}）</span>
      </div>

      <div>
        <div class="router-score-row">
          <span class="router-score-label">${escapeHtml(scoreTitle)}</span>
          <span class="router-score-val mono">${scoreDisplay}</span>
        </div>
        <div class="router-score-track">
          <div class="router-score-fill" style="width: ${scorePct.toFixed(1)}%"></div>
        </div>
      </div>

      <div class="router-metrics-grid">
        <div class="router-metric-box">
          <span>Wilson 胜率下界</span>
          <strong class="mono accent-indigo">${wilsonDisplay}</strong>
        </div>
        <div class="router-metric-box">
          <span>一次通过 / 后验胜率</span>
          <strong class="mono accent-emerald">${passWinDisplay}</strong>
        </div>
        <div class="router-metric-box">
          <span>速度 / 资源效率</span>
          <strong class="mono">${Math.round((cand.latency_efficiency || 0) * 100)}% / ${Math.round((cand.resource_efficiency || 0) * 100)}%</strong>
        </div>
      </div>

      <div class="router-telemetry-strip mono">
        <span>均耗：${escapeHtml(durStr)}</span>
        <span>均 Token：${escapeHtml(tokStr)}</span>
        <span>均成本：${escapeHtml(costStr)}</span>
      </div>
    </div>
  `;
}

function renderRouterRecommendation(rec) {
  state.routerRecommendation = rec;
  const scopeTag = $("router-scope-tag");
  const banner = $("router-rationale-banner");
  const bannerIcon = $("router-banner-icon");
  const bannerText = $("router-rationale-text");
  const pairGrid = $("router-pair-grid");
  const launchBtn = $("btn-launch-recommended-arena");
  if (!pairGrid || !banner || !bannerText) return;

  const biasKey = rec?.bias || state.routerBias || "balanced";
  document.querySelectorAll("#router-bias-tabs [data-bias]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.bias === biasKey);
  });

  if (scopeTag) {
    const catName = rec?.task_category || (state.ledgerCategory !== "all" ? state.ledgerCategory : "全局综合");
    scopeTag.textContent = `范围：${catName} · 策略：${ROUTER_BIAS_LABELS[biasKey] || biasKey}`;
  }

  const explore = Boolean(rec?.exploration_recommended);
  banner.classList.toggle("exploration-mode", explore);
  banner.classList.toggle("confident-mode", !explore && Boolean(rec?.recommended));
  if (bannerIcon) {
    bannerIcon.textContent = explore ? "⚠" : "✓";
  }
  bannerText.textContent = rec?.rationale || "已完成路由评估。";

  pairGrid.innerHTML = [
    renderRouterSlotCard(rec?.recommended || null, "leader"),
    renderRouterSlotCard(rec?.challenger || null, "challenger"),
  ].join("");

  if (launchBtn) {
    launchBtn.disabled = !(rec?.recommended && rec?.challenger);
  }
}

function buildRecommendQuery() {
  const params = new URLSearchParams();
  params.set("bias", state.routerBias || "balanced");
  if (state.ledgerCategory && state.ledgerCategory !== "all") {
    params.set("category", state.ledgerCategory);
  }
  return `?${params.toString()}`;
}

async function loadRouterRecommendation() {
  try {
    const rec = await apiFetch(`/api/ledger/recommend${buildRecommendQuery()}`);
    renderRouterRecommendation(rec);
  } catch (err) {
    showToast(`获取智能路由推荐失败：${err.message}`, "error");
  }
}

function launchRecommendedArena() {
  const rec = state.routerRecommendation;
  if (!rec?.recommended || !rec?.challenger) {
    showToast("当前至少需要主力推荐与挑战者两个候选才能发起同题盲评", "error");
    return;
  }
  const leader = rec.recommended;
  const challenger = rec.challenger;

  switchView("arena");
  const drawer = $("arena-create-drawer");
  if (drawer) drawer.hidden = false;

  document.querySelectorAll("[data-action='apply-combo-preset']").forEach((btn) => {
    btn.classList.remove("active");
  });

  const targetCat = rec.task_category || (state.ledgerCategory !== "all" ? state.ledgerCategory : null);
  const catSel = $("arena-category");
  if (targetCat && catSel) {
    const exists = Array.from(catSel.options).some((opt) => opt.value === targetCat);
    if (!exists) {
      const opt = document.createElement("option");
      opt.value = targetCat;
      opt.textContent = targetCat;
      catSel.appendChild(opt);
    }
    catSel.value = targetCat;
  }

  [
    [1, leader],
    [2, challenger],
  ].forEach(([idx, spec]) => {
    const runnerSel = $(`spec-runner-${idx}`);
    if (runnerSel) {
      runnerSel.value = spec.runner_type;
      syncSlotSpecControls(idx, spec.model_name, spec.reasoning_effort || "");
    }
  });

  drawer?.scrollIntoView({ behavior: "smooth", block: "start" });
  showToast(
    `已填入主力「${leader.model_name}」与挑战者「${challenger.model_name}」（提交时自动随机洗牌盲测）`,
    "success"
  );
}

async function loadLedgerSummary() {
  try {
    const q = state.ledgerCategory && state.ledgerCategory !== "all"
      ? `?category=${encodeURIComponent(state.ledgerCategory)}`
      : "";
    const [data, statsData, recData] = await Promise.all([
      apiFetch(`/api/ledger/summary${q}`),
      apiFetch(`/api/ledger/stats${q}`),
      apiFetch(`/api/ledger/recommend${buildRecommendQuery()}`),
    ]);
    renderLedger(data);
    renderRouteStats(statsData);
    renderRouterRecommendation(recData);
  } catch (err) {
    showToast(`加载效能账本失败：${err.message}`, "error");
  }
}

/* ==================== 全局事件委托与初始化 ==================== */

function bindEvents() {
  document.querySelectorAll(".view-tab").forEach((tab) => {
    tab.addEventListener("click", () => switchView(tab.dataset.view));
  });

  document.addEventListener("visibilitychange", () => {
    syncArenaPolling();
    syncPipelinePolling();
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
    if (ev.key === "3") switchView("pipeline");
    if (ev.key === "4") switchView("memory");
    if (ev.key === "5") switchView("ledger");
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
    if (state.currentSlice) copyText(state.currentSlice.markdown || "", "已复制切片 Markdown");
  });

  $("btn-copy-handoff-prompt").addEventListener("click", () => {
    if (state.currentSlice) copyText(buildHandoffPrompt(state.currentSlice), "已复制完整交接 Prompt");
  });

  $("btn-send-to-arena").addEventListener("click", () => {
    if (!state.currentSlice) return;
    $("arena-repo").value = state.currentSlice.query?.repo_path || "";
    $("arena-targets").value = (state.currentSlice.query?.targets || []).join(", ");
    $("arena-create-drawer").hidden = false;
    switchView("arena");
    showToast("已将切片目标带入盲评竞技场", "info");
  });

  $("btn-send-to-pipeline").addEventListener("click", () => {
    if (!state.currentSlice) return;
    $("pipe-repo").value = state.currentSlice.query?.repo_path || "";
    $("pipe-targets").value = (state.currentSlice.query?.targets || []).join(", ");
    $("pipeline-create-drawer").hidden = false;
    switchView("pipeline");
    showToast("已将切片目标带入 DAG 流水线监控台", "info");
  });

  // 竞技场联动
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
    $("arena-create-drawer").hidden = !$("arena-create-drawer").hidden;
  });
  $("btn-close-create-arena").addEventListener("click", () => {
    $("arena-create-drawer").hidden = true;
  });
  $("btn-refresh-arena").addEventListener("click", () => loadArenaRuns());
  $("arena-create-form").addEventListener("submit", submitCreateArena);

  // DAG 流水线绑定
  $("btn-toggle-create-pipeline").addEventListener("click", async () => {
    await ensurePipelineTemplate();
    $("pipeline-create-drawer").hidden = !$("pipeline-create-drawer").hidden;
  });
  $("btn-close-create-pipeline").addEventListener("click", () => {
    $("pipeline-create-drawer").hidden = true;
  });
  $("btn-refresh-pipeline").addEventListener("click", () => loadPipelines());
  $("pipeline-create-form").addEventListener("submit", submitCreatePipeline);

  ["pipe-impl-runner", "pipe-fix-runner", "pipe-rev-runner"].forEach((id) => {
    $(id).addEventListener("change", (ev) => {
      document.querySelectorAll("[data-action='apply-pipe-preset']").forEach((b) => b.classList.remove("active"));
      const modelInp = $(id.replace("-runner", "-model"));
      if (ev.target.value === "ollama_http") modelInp.value = "qwen3.5:9b";
      else if (ev.target.value === "handoff_pack") modelInp.value = "Gemini 4 Carbon";
      else if (ev.target.value === "codex_cli") modelInp.value = "gpt-6.2-sol";
      checkPipeCodexWarning();
    });
  });

  // 记忆库与语义搜索绑定
  $("mem-source-type").addEventListener("change", (ev) => {
    const val = ev.target.value;
    $("mem-commit-group").hidden = val !== "commit";
    $("mem-run-group").hidden = val !== "from_run";
    $("mem-pipe-group").hidden = val !== "from_pipeline";
    if (val !== "commit") refreshMemorySourceOptions();
  });
  $("btn-load-memory").addEventListener("click", () => loadMemoryFacts());
  $("btn-search-memory").addEventListener("click", () => loadMemoryFacts());
  $("memory-search-input").addEventListener("input", (ev) => {
    $("btn-clear-memory-search").hidden = !ev.target.value;
  });
  $("memory-search-input").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      loadMemoryFacts();
    }
  });
  $("btn-clear-memory-search").addEventListener("click", () => {
    $("memory-search-input").value = "";
    $("btn-clear-memory-search").hidden = true;
    loadMemoryFacts();
  });
  $("memory-semantic-toggle").addEventListener("change", () => {
    if ($("memory-search-input").value.trim()) {
      loadMemoryFacts();
    }
  });
  $("btn-copy-memory-md").addEventListener("click", () => {
    if (state.memoryData?.markdown) {
      copyText(state.memoryData.markdown, "已复制导出的项目记忆 Markdown");
    } else {
      showToast("当前无记忆可导出", "error");
    }
  });
  $("memory-extract-form").addEventListener("submit", submitMemoryExtract);

  $("btn-refresh-ledger").addEventListener("click", () => loadLedgerSummary());

  // 监听 macOS 系统深浅色外观切换（仅当主题偏好为 system 时实时跟随）
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    if (mq.addEventListener) {
      mq.addEventListener("change", () => {
        if (state.themePref === "system") {
          applyThemePref("system", false);
        }
      });
    }
  }

  // 侧滑抽屉
  $("btn-close-artifact").addEventListener("click", closeArtifactDrawer);
  $("artifact-drawer-backdrop").addEventListener("click", (ev) => {
    if (ev.target.id === "artifact-drawer-backdrop") closeArtifactDrawer();
  });
  $("btn-copy-artifact").addEventListener("click", () => {
    if (state.activeArtifactText) copyText(state.activeArtifactText, "已复制内容");
  });

  // 全局动作委托
  document.body.addEventListener("click", async (ev) => {
    const target = ev.target.closest("[data-action]");
    if (!target) return;
    const action = target.dataset.action;

    if (action === "remove-slice-target") {
      state.sliceTargets.splice(Number(target.dataset.index), 1);
      renderSliceTargetChips();
      renderExplorerSymbols();
    } else if (action === "toggle-symbol-target") {
      const sym = target.dataset.target;
      const idx = state.sliceTargets.indexOf(sym);
      if (idx >= 0) state.sliceTargets.splice(idx, 1);
      else state.sliceTargets.push(sym);
      renderSliceTargetChips();
      renderExplorerSymbols();
    } else if (action === "load-slice-item") {
      try {
        const detail = await apiFetch(`/api/slices/${encodeURIComponent(target.dataset.id)}`);
        if (detail.query?.targets) {
          state.sliceTargets = [...detail.query.targets];
          renderSliceTargetChips();
        }
        if (detail.query) {
          $("slice-include-memory").checked = Boolean(detail.query.include_memory);
          $("slice-semantic-assist").checked = Boolean(detail.query.semantic_assist);
          $("slice-query-hint").value = detail.query.query_hint || "";
        }
        renderSliceView(detail);
        loadSliceHistory();
      } catch (err) {
        showToast(`读取历史切片失败：${err.message}`, "error");
      }
    } else if (action === "set-theme") {
      applyThemePref(target.dataset.themePref, true);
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
    } else if (action === "apply-pipe-preset") {
      applyPipelinePreset(target.dataset.pipePreset);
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
        showToast("已停止当前轮次后台自动任务", "info");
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
    } else if (action === "dry-run-apply-patch") {
      target.disabled = true;
      try {
        const preview = await apiFetch(
          `/api/arena/runs/${encodeURIComponent(target.dataset.runId)}/apply`,
          { method: "POST", body: { dry_run: true } }
        );
        state.applyPreviewByRun[target.dataset.runId] = preview;
        renderActiveArenaRun({ preserveScroll: true });
        showToast(
          preview.applicable ? "安全预检通过，可确认三方应用" : "预检发现脏工作区或冲突，已安全阻断",
          preview.applicable ? "success" : "error"
        );
      } catch (err) {
        showToast(`补丁预检失败：${err.message}`, "error");
      } finally {
        target.disabled = false;
      }
    } else if (action === "confirm-apply-patch") {
      target.disabled = true;
      try {
        const applied = await apiFetch(
          `/api/arena/runs/${encodeURIComponent(target.dataset.runId)}/apply`,
          { method: "POST", body: { dry_run: false } }
        );
        state.applyPreviewByRun[target.dataset.runId] = applied;
        renderActiveArenaRun({ preserveScroll: true });
        showToast("已通过三方合并安全应用胜者补丁到主工作区", "success");
      } catch (err) {
        showToast(`应用补丁失败：${err.message}`, "error");
        target.disabled = false;
      }
    } else if (action === "extract-memory-from-run") {
      $("memory-repo-input").value = target.dataset.repo || "";
      switchView("memory");
      $("mem-source-type").value = "from_run";
      $("mem-commit-group").hidden = true;
      $("mem-run-group").hidden = false;
      $("mem-pipe-group").hidden = true;
      await refreshMemorySourceOptions();
      $("mem-from-run").value = target.dataset.runId;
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
    } else if (action === "select-pipeline") {
      await selectPipeline(target.dataset.id);
    } else if (action === "select-dag-node") {
      const nodeId = target.dataset.nodeId;
      if (nodeId === "completed") return;
      state.selectedDagNode = state.selectedDagNode === nodeId ? null : nodeId;
      renderActivePipeline();
    } else if (action === "clear-dag-filter") {
      state.selectedDagNode = null;
      renderActivePipeline();
    } else if (action === "resume-pipeline") {
      target.disabled = true;
      try {
        const body = { step: Number(target.dataset.step) };
        if (target.dataset.isReview === "1") {
          body.review_result = {
            blocking: $("pipe-review-blocking").value === "true",
            comments: $("pipe-review-comments").value || "",
          };
        }
        const resumed = await apiFetch(
          `/api/pipelines/${encodeURIComponent(target.dataset.id)}/resume`,
          { method: "POST", body }
        );
        state.activePipe = resumed;
        renderActivePipeline();
        syncPipelinePolling();
        await loadPipelines({ reloadDetail: false });
        showToast("流水线节点已恢复推进", "success");
      } catch (err) {
        showToast(`恢复流水线失败：${err.message}`, "error");
        target.disabled = false;
      }
    } else if (action === "cancel-pipeline") {
      target.disabled = true;
      try {
        const cancelled = await apiFetch(
          `/api/pipelines/${encodeURIComponent(target.dataset.id)}/cancel`,
          { method: "POST", body: {} }
        );
        state.activePipe = cancelled;
        renderActivePipeline();
        stopPipelinePolling();
        await loadPipelines({ reloadDetail: false });
        showToast("流水线已取消，工作区改动已保留", "info");
      } catch (err) {
        showToast(`取消失败：${err.message}`, "error");
        target.disabled = false;
      }
    } else if (action === "cleanup-pipeline") {
      target.disabled = true;
      try {
        const cleaned = await apiFetch(
          `/api/pipelines/${encodeURIComponent(target.dataset.id)}/cleanup`,
          { method: "POST", body: {} }
        );
        state.activePipe = cleaned;
        renderActivePipeline();
        stopPipelinePolling();
        await loadPipelines({ reloadDetail: false });
        showToast("已安全清理流水线隔离 Worktree 与分支", "success");
      } catch (err) {
        showToast(`清理流水线失败：${err.message}`, "error");
        target.disabled = false;
      }
    } else if (action === "view-pipe-step-diff") {
      await openPipelineStepDiffDrawer(target.dataset.id, target.dataset.seq);
    } else if (action === "extract-memory-from-pipe") {
      $("memory-repo-input").value = target.dataset.repo || "";
      switchView("memory");
      $("mem-source-type").value = "from_pipeline";
      $("mem-commit-group").hidden = true;
      $("mem-run-group").hidden = true;
      $("mem-pipe-group").hidden = false;
      await refreshMemorySourceOptions();
      $("mem-from-pipe").value = target.dataset.pipeId;
    } else if (action === "filter-memory-cat") {
      state.memoryCat = target.dataset.cat;
      await loadMemoryFacts();
    } else if (action === "delete-memory-fact") {
      target.disabled = true;
      try {
        await apiFetch(`/api/memory/${encodeURIComponent(target.dataset.id)}`, { method: "DELETE" });
        await loadMemoryFacts();
        showToast("已停用移除该条项目记忆", "success");
      } catch (err) {
        showToast(`移除记忆失败：${err.message}`, "error");
        target.disabled = false;
      }
    } else if (action === "filter-ledger-category") {
      state.ledgerCategory = target.dataset.category;
      await loadLedgerSummary();
    } else if (action === "set-router-bias") {
      const nextBias = target.dataset.bias || "balanced";
      if (state.routerBias !== nextBias) {
        state.routerBias = nextBias;
        document.querySelectorAll("#router-bias-tabs [data-bias]").forEach((btn) => {
          btn.classList.toggle("active", btn.dataset.bias === nextBias);
        });
        await loadRouterRecommendation();
      }
    } else if (action === "launch-recommended-arena") {
      launchRecommendedArena();
    }
  });
}

async function bootstrap() {
  let initialPref = "light";
  try {
    initialPref = localStorage.getItem("alloy_theme_pref") || "light";
  } catch {
    initialPref = "light";
  }
  applyThemePref(initialPref, false);
  renderSliceTargetChips();
  applyComboPreset("sol_vs_carbon");
  applyPipelinePreset("ollama_auto");
  bindEvents();
  await Promise.all([loadHealth(false), loadSliceHistory()]);
  await inspectRepo(true);
}

bootstrap();
