// 原生交互式 DAG 流水线拓扑渲染器（零外部依赖 SVG，支持条件回退边、重试角标与实时脉冲游标）

import { escapeHtml } from "./highlight.js";

const NODE_LABELS = {
  slice: { title: "AST 切片", sub: "slice" },
  implement: { title: "生成改码", sub: "implement" },
  test: { title: "统一验收", sub: "test" },
  fix: { title: "回退修复", sub: "fix" },
  review: { title: "只读审查", sub: "review" },
  completed: { title: "交付完成", sub: "completed" },
};

const STATE_PALETTE = {
  idle: { stroke: "rgba(148,163,184,0.28)", bg: "#121622", badgeBg: "rgba(148,163,184,0.14)", badgeText: "#94a3b8", text: "待命" },
  running: { stroke: "#22d3ee", bg: "rgba(34,211,238,0.10)", badgeBg: "rgba(34,211,238,0.2)", badgeText: "#67e8f9", text: "执行中" },
  queued: { stroke: "#818cf8", bg: "rgba(99,102,241,0.12)", badgeBg: "rgba(99,102,241,0.22)", badgeText: "#c7d2fe", text: "排队中" },
  awaiting_handoff: { stroke: "#fbbf24", bg: "rgba(251,191,36,0.10)", badgeBg: "rgba(251,191,36,0.2)", badgeText: "#fde68a", text: "待交接" },
  interrupted: { stroke: "#fb923c", bg: "rgba(251,146,60,0.12)", badgeBg: "rgba(251,146,60,0.22)", badgeText: "#fed7aa", text: "已中断" },
  finished: { stroke: "#34d399", bg: "rgba(16,185,129,0.09)", badgeBg: "rgba(16,185,129,0.2)", badgeText: "#6ee7b7", text: "已通过" },
  warn: { stroke: "#fbbf24", bg: "rgba(251,191,36,0.08)", badgeBg: "rgba(251,191,36,0.18)", badgeText: "#fde68a", text: "触发回退" },
  halted: { stroke: "#f43f5e", bg: "rgba(244,63,94,0.11)", badgeBg: "rgba(244,63,94,0.22)", badgeText: "#fda4af", text: "已熔断" },
};

function computeLayout(nodes, edges, entry) {
  const ids = nodes.map((n) => n.id);
  const isCanonical =
    ids.length <= 6 &&
    ids.every((id) => ["slice", "implement", "test", "fix", "review"].includes(id));

  if (isCanonical) {
    const spine = ["slice", "implement", "test", "review", "completed"].filter(
      (id) => id === "completed" || ids.includes(id)
    );
    const coords = {};
    const startX = 28;
    const gapX = 186;
    spine.forEach((id, idx) => {
      coords[id] = { x: startX + idx * gapX, y: 36 };
    });
    if (ids.includes("fix")) {
      const testX = coords.test ? coords.test.x : startX + 2 * gapX;
      const revX = coords.review ? coords.review.x : testX + gapX;
      coords.fix = { x: Math.round((testX + revX) / 2), y: 164 };
    }
    const width = Math.max(820, startX * 2 + (spine.length - 1) * gapX + 148);
    const height = ids.includes("fix") ? 256 : 138;
    return { coords, width, height };
  }

  // 自定义拓扑回退布局：按距入口最短前向距离分层
  const allIds = [...ids, "completed"];
  const dist = { [entry]: 0 };
  const forwardEdges = edges.filter((e) => e.max_retries === undefined || e.max_retries === null);
  for (let iter = 0; iter < allIds.length; iter += 1) {
    for (const e of forwardEdges) {
      if (dist[e.from] !== undefined) {
        dist[e.to] = Math.max(dist[e.to] ?? 0, dist[e.from] + 1);
      }
    }
  }
  const layers = {};
  allIds.forEach((id, i) => {
    const d = dist[id] ?? i;
    (layers[d] = layers[d] || []).push(id);
  });
  const coords = {};
  const sortedLayers = Object.keys(layers).map(Number).sort((a, b) => a - b);
  let maxRows = 1;
  sortedLayers.forEach((layerIdx, colIdx) => {
    const col = layers[layerIdx];
    maxRows = Math.max(maxRows, col.length);
    col.forEach((id, rowIdx) => {
      coords[id] = { x: 28 + colIdx * 184, y: 34 + rowIdx * 116 };
    });
  });
  return {
    coords,
    width: Math.max(760, 60 + sortedLayers.length * 184),
    height: Math.max(140, 50 + maxRows * 116),
  };
}

function resolveNodeVisual(nodeId, run, stepsByNode) {
  if (nodeId === "completed") {
    if (run.status === "completed") {
      return { ...STATE_PALETTE.finished, text: "已达成" };
    }
    return { ...STATE_PALETTE.idle, text: "终点" };
  }

  const nodeSteps = stepsByNode[nodeId] || [];
  const lastStep = nodeSteps[nodeSteps.length - 1];
  const isCurrent = run.current_node === nodeId;

  if (isCurrent) {
    if (run.status === "running") return STATE_PALETTE.running;
    if (run.status === "queued" || run.status === "initializing") return STATE_PALETTE.queued;
    if (run.status === "awaiting_handoff") return STATE_PALETTE.awaiting_handoff;
    if (run.status === "interrupted") return STATE_PALETTE.interrupted;
    if (["halted_budget", "halted_timeout", "failed", "cancelled"].includes(run.status)) {
      return {
        ...STATE_PALETTE.halted,
        text: run.status === "cancelled" ? "已取消" : run.status === "failed" ? "失败" : "已熔断",
      };
    }
  }

  if (!lastStep) {
    return STATE_PALETTE.idle;
  }
  if (lastStep.status === "running") return STATE_PALETTE.running;
  if (lastStep.status === "awaiting_handoff") return STATE_PALETTE.awaiting_handoff;
  if (lastStep.status === "interrupted") return STATE_PALETTE.interrupted;
  if (["halted_budget", "halted_timeout", "failed", "cancelled"].includes(lastStep.status)) {
    return STATE_PALETTE.halted;
  }
  if (lastStep.outcome === "failure" || lastStep.outcome === "blocked") {
    return STATE_PALETTE.warn;
  }
  return STATE_PALETTE.finished;
}

export function renderPipelineDagSvg(run, selectedNodeId = null) {
  const def = run?.definition;
  if (!def || !Array.isArray(def.nodes)) {
    return `<div class="empty-mini">暂无流水线拓扑定义</div>`;
  }

  const nodes = def.nodes;
  const edges = def.edges || [];
  const retries = run.retries || {};
  const stepsByNode = {};
  for (const s of run.steps || []) {
    (stepsByNode[s.node_id] = stepsByNode[s.node_id] || []).push(s);
  }

  const { coords, width, height } = computeLayout(nodes, edges, def.entry || "slice");
  const nodeW = 144;
  const nodeH = 66;

  // 绘制有向边与条件回退边
  const edgePaths = edges.map((edge) => {
    const a = coords[edge.from];
    const b = coords[edge.to];
    if (!a || !b) return "";

    const isRetryBackEdge = edge.max_retries !== undefined && edge.max_retries !== null;
    const isReturnFromFix = edge.from === "fix" && edge.to === "test";
    const edgeRetryUsed = retries[`${edge.from}:${edge.on}`] || 0;

    let d = "";
    let labelX = 0;
    let labelY = 0;

    if (Math.abs(a.y - b.y) < 10 && b.x > a.x) {
      // 主干水平前向边
      const x1 = a.x + nodeW;
      const y1 = a.y + nodeH / 2;
      const x2 = b.x - 6;
      const y2 = b.y + nodeH / 2;
      d = `M ${x1} ${y1} L ${x2} ${y2}`;
      labelX = (x1 + x2) / 2;
      labelY = y1 - 8;
    } else if (isRetryBackEdge) {
      // 从 test / review 向下回退到 fix
      const x1 = a.x + nodeW * 0.62;
      const y1 = a.y + nodeH;
      const x2 = b.x + (edge.from === "review" ? nodeW : nodeW * 0.35);
      const y2 = edge.from === "review" ? b.y + nodeH * 0.5 : b.y - 5;
      const cy = (y1 + y2) / 2 + 14;
      d = edge.from === "review"
        ? `M ${x1} ${y1} C ${x1} ${b.y + nodeH * 0.5}, ${x2 + 34} ${b.y + nodeH * 0.5}, ${x2 + 5} ${y2}`
        : `M ${x1} ${y1} C ${x1} ${cy}, ${x2} ${cy - 18}, ${x2} ${y2}`;
      labelX = (x1 + x2) / 2 + (edge.from === "review" ? 20 : 12);
      labelY = (y1 + y2) / 2 + 4;
    } else if (isReturnFromFix) {
      // 从 fix 左上返回 test 重新验收
      const x1 = a.x;
      const y1 = a.y + nodeH * 0.5;
      const x2 = b.x + nodeW * 0.28;
      const y2 = b.y + nodeH + 5;
      d = `M ${x1} ${y1} C ${x2} ${y1}, ${x2} ${y2 + 28}, ${x2} ${y2}`;
      labelX = x2 - 26;
      labelY = (y1 + y2) / 2 + 8;
    } else {
      const x1 = a.x + nodeW / 2;
      const y1 = a.y + nodeH;
      const x2 = b.x + nodeW / 2;
      const y2 = b.y - 6;
      d = `M ${x1} ${y1} C ${x1} ${(y1 + y2) / 2}, ${x2} ${(y1 + y2) / 2}, ${x2} ${y2}`;
      labelX = (x1 + x2) / 2;
      labelY = (y1 + y2) / 2;
    }

    const stroke = isRetryBackEdge
      ? (edgeRetryUsed > 0 ? "#fbbf24" : "rgba(251,191,36,0.42)")
      : isReturnFromFix
        ? "rgba(129,140,248,0.55)"
        : "rgba(148,163,184,0.42)";
    const dash = isRetryBackEdge ? 'stroke-dasharray="5 4"' : "";
    const marker = isRetryBackEdge ? "url(#dagArrowAmber)" : "url(#dagArrow)";

    let edgeTag = "";
    if (isRetryBackEdge) {
      const condText = edge.on === "failure" ? "失败回退" : "阻断回退";
      edgeTag = `
        <g transform="translate(${labelX}, ${labelY})">
          <rect x="-44" y="-10" width="88" height="18" rx="9" fill="#131722" stroke="${stroke}" stroke-width="1" />
          <text x="0" y="2.5" text-anchor="middle" fill="#fde68a" font-size="9.5" font-family="SF Mono, monospace">${condText} ${edgeRetryUsed}/${edge.max_retries}</text>
        </g>
      `;
    } else if (isReturnFromFix) {
      edgeTag = `<text x="${labelX}" y="${labelY}" text-anchor="middle" fill="#a5b4fc" font-size="9.5">重测</text>`;
    }

    return `
      <g>
        <path d="${d}" fill="none" stroke="${stroke}" stroke-width="1.65" ${dash} marker-end="${marker}" />
        ${edgeTag}
      </g>
    `;
  }).join("");

  // 绘制节点卡片（包含虚拟终点 completed）
  const renderList = [
    ...nodes,
    { id: "completed", kind: "completed" },
  ];

  const nodeBoxes = renderList.map((n) => {
    const pos = coords[n.id];
    if (!pos) return "";
    const vis = resolveNodeVisual(n.id, run, stepsByNode);
    const meta = NODE_LABELS[n.kind] || { title: n.id, sub: n.kind };
    const stageRetries = retries[`stage:${n.id}`] || 0;
    const stepHits = (stepsByNode[n.id] || []).length;
    const isSelected = selectedNodeId === n.id;
    const isPulsing = run.current_node === n.id && (run.status === "running" || run.status === "queued");

    const runnerCaption = n.id === "completed"
      ? (run.status === "completed" ? "全部门禁通过" : "出口门禁")
      : n.runner_type
        ? `${n.runner_type === "handoff_pack" ? "handoff" : n.runner_type === "codex_cli" ? "codex" : "ollama"} · ${(n.model_name || "").slice(0, 12)}`
        : "本机确定性执行";

    const retryPill = stageRetries > 0
      ? `<g transform="translate(${nodeW - 48}, -9)">
           <rect width="46" height="16" rx="8" fill="#451a03" stroke="#f59e0b" stroke-width="1" />
           <text x="23" y="11" text-anchor="middle" fill="#fcd34d" font-size="9.2" font-family="SF Mono, monospace">重试 ${stageRetries}</text>
         </g>`
      : "";

    const pulseHalo = isPulsing
      ? `<rect x="-3" y="-3" width="${nodeW + 6}" height="${nodeH + 6}" rx="13" fill="none" stroke="#22d3ee" stroke-opacity="0.45" stroke-width="2">
           <animate attributeName="stroke-opacity" values="0.65;0.12;0.65" dur="1.6s" repeatCount="indefinite" />
         </rect>`
      : "";

    return `
      <g class="dag-svg-node" data-action="select-dag-node" data-node-id="${escapeHtml(n.id)}"
         transform="translate(${pos.x}, ${pos.y})" style="cursor:pointer">
        ${pulseHalo}
        <rect width="${nodeW}" height="${nodeH}" rx="10"
              fill="${vis.bg}"
              stroke="${isSelected ? "#818cf8" : vis.stroke}"
              stroke-width="${isSelected ? "2.2" : "1.4"}" />
        <text x="11" y="22" fill="#f8fafc" font-size="12" font-weight="700">${escapeHtml(meta.title)}</text>
        <rect x="${nodeW - 56}" y="9" width="46" height="17" rx="8.5" fill="${vis.badgeBg}" />
        <text x="${nodeW - 33}" y="20.5" text-anchor="middle" fill="${vis.badgeText}" font-size="9.5" font-weight="600">${escapeHtml(vis.text)}</text>

        <text x="11" y="42" fill="#94a3b8" font-size="10" font-family="SF Mono, monospace">${escapeHtml(runnerCaption)}</text>
        <text x="11" y="56" fill="#64748b" font-size="9.5" font-family="SF Mono, monospace">#${escapeHtml(n.id)}${stepHits ? ` · ${stepHits}次` : ""}</text>
        ${retryPill}
      </g>
    `;
  }).join("");

  return `
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="DAG 流水线状态拓扑图">
      <defs>
        <marker id="dagArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="rgba(148,163,184,0.65)" />
        </marker>
        <marker id="dagArrowAmber" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#fbbf24" />
        </marker>
      </defs>
      ${edgePaths}
      ${nodeBoxes}
    </svg>
  `;
}
