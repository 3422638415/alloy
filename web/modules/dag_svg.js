// 原生 SVG 交互式条件 DAG 渲染组件（基于 CSS 自定义变量自适应 Apple iOS 浅色 / 深色双主题）

import { escapeHtml } from "./highlight.js";

const NODE_LABELS = {
  slice: { title: "1. 切片", sub: "AST / 多语言" },
  implement: { title: "2. 改码", sub: "生成补丁" },
  test: { title: "3. 验收", sub: "运行测试" },
  fix: { title: "4. 修复", sub: "回退消错" },
  review: { title: "5. 审查", sub: "只读门禁" },
  completed: { title: "完成", sub: "闭环通过" },
};

const STATE_PALETTE = {
  idle: {
    bg: "var(--dag-idle-bg)",
    stroke: "var(--dag-idle-stroke)",
    badgeBg: "var(--dag-idle-badge-bg)",
    badgeText: "var(--dag-idle-badge-text)",
    text: "待命",
  },
  queued: {
    bg: "var(--dag-queued-bg)",
    stroke: "var(--dag-queued-stroke)",
    badgeBg: "var(--dag-queued-badge-bg)",
    badgeText: "var(--dag-queued-badge-text)",
    text: "排队中",
  },
  running: {
    bg: "var(--dag-running-bg)",
    stroke: "var(--dag-running-stroke)",
    badgeBg: "var(--dag-running-badge-bg)",
    badgeText: "var(--dag-running-badge-text)",
    text: "执行中",
  },
  awaiting_handoff: {
    bg: "var(--dag-handoff-bg)",
    stroke: "var(--dag-handoff-stroke)",
    badgeBg: "var(--dag-handoff-badge-bg)",
    badgeText: "var(--dag-handoff-badge-text)",
    text: "待交接",
  },
  interrupted: {
    bg: "var(--dag-warn-bg)",
    stroke: "var(--dag-warn-stroke)",
    badgeBg: "var(--dag-warn-badge-bg)",
    badgeText: "var(--dag-warn-badge-text)",
    text: "已中断",
  },
  finished: {
    bg: "var(--dag-done-bg)",
    stroke: "var(--dag-done-stroke)",
    badgeBg: "var(--dag-done-badge-bg)",
    badgeText: "var(--dag-done-badge-text)",
    text: "已通过",
  },
  warn: {
    bg: "var(--dag-warn-bg)",
    stroke: "var(--dag-warn-stroke)",
    badgeBg: "var(--dag-warn-badge-bg)",
    badgeText: "var(--dag-warn-badge-text)",
    text: "触发回退",
  },
  halted: {
    bg: "var(--dag-halted-bg)",
    stroke: "var(--dag-halted-stroke)",
    badgeBg: "var(--dag-halted-badge-bg)",
    badgeText: "var(--dag-halted-badge-text)",
    text: "已熔断",
  },
};

function computeLayout(nodes, edges, entryId) {
  const ids = nodes.map((n) => n.id);
  const canonical = ["slice", "implement", "test", "fix", "review"];
  const isDefaultTopology = canonical.every((k) => ids.includes(k)) && ids.length === 5;

  if (isDefaultTopology) {
    return {
      coords: {
        slice: { x: 24, y: 34 },
        implement: { x: 250, y: 34 },
        test: { x: 476, y: 34 },
        review: { x: 702, y: 34 },
        completed: { x: 928, y: 34 },
        fix: { x: 476, y: 180 },
      },
      width: 1108,
      height: 274,
    };
  }

  const forwardAdj = new Map(ids.map((id) => [id, []]));
  for (const e of edges) {
    if (e.max_retries === undefined || e.max_retries === null) {
      if (forwardAdj.has(e.from)) forwardAdj.get(e.from).push(e.to);
    }
  }
  const rank = new Map([[entryId, 0]]);
  const queue = [entryId];
  while (queue.length) {
    const cur = queue.shift();
    const r = rank.get(cur) || 0;
    for (const nxt of forwardAdj.get(cur) || []) {
      if ((rank.get(nxt) ?? -1) < r + 1 && r < 12) {
        rank.set(nxt, r + 1);
        queue.push(nxt);
      }
    }
  }
  const columns = new Map();
  for (const id of [...ids, "completed"]) {
    const col = id === "completed" ? Math.max(1, ...rank.values()) + 1 : (rank.get(id) ?? 1);
    if (!columns.has(col)) columns.set(col, []);
    columns.get(col).push(id);
  }
  const coords = {};
  const maxCol = Math.max(...columns.keys());
  let maxRows = 1;
  for (const [col, list] of columns.entries()) {
    maxRows = Math.max(maxRows, list.length);
    list.forEach((id, rowIdx) => {
      coords[id] = { x: 24 + col * 226, y: 34 + rowIdx * 136 };
    });
  }
  return {
    coords,
    width: Math.max(820, (maxCol + 1) * 226 + 40),
    height: Math.max(160, 60 + maxRows * 136),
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
  const nodeW = 156;
  const nodeH = 70;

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
    let labelAnchor = "middle";

    if (Math.abs(a.y - b.y) < 10 && b.x > a.x) {
      const x1 = a.x + nodeW;
      const y1 = a.y + nodeH / 2;
      const x2 = b.x - 6;
      const y2 = b.y + nodeH / 2;
      d = `M ${x1} ${y1} L ${x2} ${y2}`;
      labelX = (x1 + x2) / 2;
      labelY = y1 - 10;
    } else if (isRetryBackEdge && edge.from === "review") {
      const x1 = a.x + nodeW * 0.5;
      const y1 = a.y + nodeH;
      const x2 = b.x + nodeW + 6;
      const y2 = b.y + nodeH * 0.5;
      d = `M ${x1} ${y1} C ${x1} ${y2}, ${x2 + 86} ${y2}, ${x2} ${y2}`;
      labelX = (x1 + x2) / 2 + 26;
      labelY = y2 + 17;
    } else if (isRetryBackEdge) {
      // 右侧独立回退通道（与左侧 fix -> test 返回弧线彻底分离）
      const x1 = a.x + nodeW * 0.76;
      const y1 = a.y + nodeH;
      const x2 = b.x + nodeW * 0.76;
      const y2 = b.y - 6;
      const midY = (y1 + y2) / 2;
      const ctrlX = Math.max(x1, x2) + 18;
      d = `M ${x1} ${y1} C ${ctrlX} ${midY - 8}, ${ctrlX} ${midY + 8}, ${x2} ${y2}`;
      labelX = ctrlX + 7;
      labelY = midY + 4;
      labelAnchor = "start";
    } else if (isReturnFromFix) {
      // 左侧独立返回通道，标签右对齐置于弧线外侧空白区
      const x1 = a.x + nodeW * 0.24;
      const y1 = a.y;
      const x2 = b.x + nodeW * 0.24;
      const y2 = b.y + nodeH + 6;
      const midY = (y1 + y2) / 2;
      const ctrlX = Math.min(x1, x2) - 18;
      d = `M ${x1} ${y1} C ${ctrlX} ${midY + 8}, ${ctrlX} ${midY - 8}, ${x2} ${y2}`;
      labelX = ctrlX - 7;
      labelY = midY + 4;
      labelAnchor = "end";
    } else {
      const x1 = a.x + nodeW;
      const y1 = a.y + nodeH / 2;
      const x2 = b.x - 6;
      const y2 = b.y + nodeH / 2;
      const mx = (x1 + x2) / 2;
      d = `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`;
      labelX = mx;
      labelY = (y1 + y2) / 2 - 9;
    }

    const stroke = isRetryBackEdge
      ? (edgeRetryUsed > 0 ? "var(--ios-orange)" : "var(--dag-edge-retry)")
      : "var(--dag-edge-line)";
    const dash = isRetryBackEdge ? 'stroke-dasharray="4 3"' : "";
    const marker = isRetryBackEdge ? "url(#dagArrowAmber)" : "url(#dagArrow)";
    const caption = isRetryBackEdge
      ? `${edge.on} (${edgeRetryUsed}/${edge.max_retries})`
      : edge.on;

    return `
      <g>
        <path d="${d}" fill="none" stroke="${stroke}" stroke-width="${edgeRetryUsed > 0 ? 1.9 : 1.45}" ${dash} marker-end="${marker}" />
        <text x="${labelX}" y="${labelY}" text-anchor="${labelAnchor}" fill="${isRetryBackEdge ? "var(--ios-orange)" : "var(--dag-edge-label)"}" font-size="9.5" font-weight="500" font-family="SF Mono, ui-monospace, monospace">${escapeHtml(caption)}</text>
      </g>
    `;
  }).join("");

  const allNodes = [
    ...nodes,
    { id: "completed", kind: "completed", runner_type: null, model_name: null },
  ];

  const nodeBoxes = allNodes.map((n) => {
    const pos = coords[n.id];
    if (!pos) return "";
    const vis = resolveNodeVisual(n.id, run, stepsByNode);
    const meta = NODE_LABELS[n.id] || { title: n.id, sub: n.kind };
    const stageRetries = retries[`stage:${n.id}`] || 0;
    const stepHits = (stepsByNode[n.id] || []).length;
    const isSelected = selectedNodeId === n.id;
    const isCurrent = run.current_node === n.id;
    const isPulsing = isCurrent && (run.status === "running" || run.status === "queued");

    const modelShort = (n.model_name || "").length > 15
      ? `${(n.model_name || "").slice(0, 14)}…`
      : (n.model_name || "");
    const runnerCaption = n.id === "completed"
      ? "目标达成"
      : n.runner_type
        ? `${n.runner_type === "handoff_pack" ? "交接" : n.runner_type === "ollama_http" ? "Ollama" : "Codex"} · ${modelShort}`
        : meta.sub;

    const retryPill = stageRetries > 0
      ? `<g transform="translate(${nodeW - 48}, ${nodeH - 20})">
           <rect width="42" height="15" rx="7.5" fill="var(--dag-warn-badge-bg)" stroke="var(--dag-warn-stroke)" />
           <text x="21" y="10.8" text-anchor="middle" fill="var(--dag-warn-badge-text)" font-size="9" font-weight="600" font-family="SF Mono, ui-monospace, monospace">重试 ${stageRetries}</text>
         </g>`
      : "";

    const pulseHalo = isPulsing
      ? `<rect x="-3" y="-3" width="${nodeW + 6}" height="${nodeH + 6}" rx="17" fill="none" stroke="var(--ios-blue)" stroke-opacity="0.5" stroke-width="2">
           <animate attributeName="stroke-opacity" values="0.7;0.15;0.7" dur="1.6s" repeatCount="indefinite" />
         </rect>`
      : "";

    return `
      <g class="dag-svg-node" data-action="select-dag-node" data-node-id="${escapeHtml(n.id)}"
         transform="translate(${pos.x}, ${pos.y})" style="cursor:pointer">
        ${pulseHalo}
        <rect width="${nodeW}" height="${nodeH}" rx="14"
              fill="${vis.bg}"
              stroke="${isSelected ? "var(--ios-blue)" : vis.stroke}"
              stroke-width="${isSelected ? "2.2" : "1.35"}" />
        <text x="12" y="23" fill="var(--dag-node-title)" font-size="12" font-weight="700">${escapeHtml(meta.title)}</text>
        <rect x="${nodeW - 56}" y="9" width="46" height="18" rx="9" fill="${vis.badgeBg}" />
        <text x="${nodeW - 33}" y="21" text-anchor="middle" fill="${vis.badgeText}" font-size="9.5" font-weight="600">${escapeHtml(vis.text)}</text>

        <text x="12" y="43" fill="var(--dag-node-sub)" font-size="10" font-family="SF Mono, ui-monospace, monospace">${escapeHtml(runnerCaption)}</text>
        <text x="12" y="57" fill="var(--dag-node-foot)" font-size="9.5" font-family="SF Mono, ui-monospace, monospace">#${escapeHtml(n.id)}${stepHits ? ` · ${stepHits}次` : ""}</text>
        ${retryPill}
      </g>
    `;
  }).join("");

  return `
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="DAG 流水线状态拓扑图">
      <defs>
        <marker id="dagArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="var(--dag-arrow-fill)" />
        </marker>
        <marker id="dagArrowAmber" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="var(--ios-orange)" />
        </marker>
      </defs>
      ${edgePaths}
      ${nodeBoxes}
    </svg>
  `;
}
