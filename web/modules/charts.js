// 原生 SVG 矢量效能图表（零外部依赖，高分屏自适应）

import { escapeHtml } from "./highlight.js";

function truncateLabel(text, maxLen = 18) {
  const s = String(text ?? "");
  return s.length > maxLen ? `${s.slice(0, maxLen - 1)}…` : s;
}

export function renderRateComparisonSvg(models) {
  if (!Array.isArray(models) || models.length === 0) {
    return `<div class="empty-mini">暂无已揭晓的盲评账本数据</div>`;
  }

  const width = 560;
  const topPad = 24;
  const bottomPad = 48;
  const leftPad = 46;
  const rightPad = 18;
  const plotW = width - leftPad - rightPad;
  const plotH = 168;
  const height = topPad + plotH + bottomPad;

  const ticks = [0, 0.25, 0.5, 0.75, 1.0];
  const gridLines = ticks.map((t) => {
    const y = topPad + plotH * (1 - t);
    return `
      <line x1="${leftPad}" y1="${y}" x2="${width - rightPad}" y2="${y}" stroke="rgba(255,255,255,0.07)" stroke-dasharray="3 3" />
      <text x="${leftPad - 8}" y="${y + 4}" text-anchor="end" fill="#64748b" font-size="10.5" font-family="SF Mono, monospace">${Math.round(t * 100)}%</text>
    `;
  }).join("");

  const groupW = plotW / models.length;
  const barW = Math.min(28, Math.max(12, groupW * 0.26));
  const gap = 6;

  const bars = models.map((m, idx) => {
    const cx = leftPad + groupW * (idx + 0.5);
    const passRate = Math.max(0, Math.min(1, Number(m.first_pass_rate) || 0));
    const winRate = Math.max(0, Math.min(1, Number(m.win_rate) || 0));

    const passH = Math.max(2, passRate * plotH);
    const winH = Math.max(2, winRate * plotH);
    const passX = cx - barW - gap / 2;
    const winX = cx + gap / 2;
    const passY = topPad + plotH - passH;
    const winY = topPad + plotH - winH;

    return `
      <g>
        <rect x="${passX}" y="${passY}" width="${barW}" height="${passH}" rx="4" fill="url(#gradPass)" />
        <text x="${passX + barW / 2}" y="${passY - 6}" text-anchor="middle" fill="#a5b4fc" font-size="10" font-family="SF Mono, monospace">${(passRate * 100).toFixed(0)}%</text>

        <rect x="${winX}" y="${winY}" width="${barW}" height="${winH}" rx="4" fill="url(#gradWin)" />
        <text x="${winX + barW / 2}" y="${winY - 6}" text-anchor="middle" fill="#6ee7b7" font-size="10" font-family="SF Mono, monospace">${(winRate * 100).toFixed(0)}%</text>

        <text x="${cx}" y="${topPad + plotH + 19}" text-anchor="middle" fill="#e2e8f0" font-size="11.5" font-weight="600">${escapeHtml(truncateLabel(m.model_name, 16))}</text>
        <text x="${cx}" y="${topPad + plotH + 34}" text-anchor="middle" fill="#64748b" font-size="10" font-family="SF Mono, monospace">n=${m.entries}</text>
      </g>
    `;
  }).join("");

  return `
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="模型一次通过率与盲评胜率对比图">
      <defs>
        <linearGradient id="gradPass" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#818cf8" />
          <stop offset="100%" stop-color="#4f46e5" />
        </linearGradient>
        <linearGradient id="gradWin" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#34d399" />
          <stop offset="100%" stop-color="#059669" />
        </linearGradient>
      </defs>
      ${gridLines}
      <line x1="${leftPad}" y1="${topPad + plotH}" x2="${width - rightPad}" y2="${topPad + plotH}" stroke="rgba(255,255,255,0.16)" />
      ${bars}
    </svg>
  `;
}

export function renderEfficiencySvg(models) {
  if (!Array.isArray(models) || models.length === 0) {
    return `<div class="empty-mini">暂无已揭晓的耗时与省 Token 统计</div>`;
  }

  const width = 560;
  const rowH = 54;
  const topPad = 14;
  const bottomPad = 14;
  const labelW = 138;
  const barAreaW = width - labelW - 110;
  const height = Math.max(210, topPad + bottomPad + models.length * rowH);

  const maxSaved = Math.max(1, ...models.map((m) => Number(m.saved_tokens) || 0));
  const maxDur = Math.max(1, ...models.map((m) => Number(m.avg_duration_ms) || 0));

  const rows = models.map((m, idx) => {
    const y = topPad + idx * rowH;
    const saved = Number(m.saved_tokens) || 0;
    const dur = Number(m.avg_duration_ms) || 0;
    const savedW = Math.max(4, (saved / maxSaved) * barAreaW);
    const durW = Math.max(4, (dur / maxDur) * barAreaW);

    return `
      <g transform="translate(0, ${y})">
        <text x="${labelW - 12}" y="19" text-anchor="end" fill="#e2e8f0" font-size="11.5" font-weight="600">${escapeHtml(truncateLabel(m.model_name, 17))}</text>
        <text x="${labelW - 12}" y="35" text-anchor="end" fill="#64748b" font-size="10">${escapeHtml((m.categories || []).join(" / "))}</text>

        <rect x="${labelW}" y="8" width="${barAreaW}" height="11" rx="5.5" fill="rgba(255,255,255,0.045)" />
        <rect x="${labelW}" y="8" width="${savedW}" height="11" rx="5.5" fill="url(#gradSaved)" />
        <text x="${labelW + barAreaW + 8}" y="17.5" fill="#67e8f9" font-size="10.5" font-family="SF Mono, monospace">-${saved.toLocaleString()} tok</text>

        <rect x="${labelW}" y="25" width="${barAreaW}" height="11" rx="5.5" fill="rgba(255,255,255,0.045)" />
        <rect x="${labelW}" y="25" width="${durW}" height="11" rx="5.5" fill="url(#gradDur)" />
        <text x="${labelW + barAreaW + 8}" y="34.5" fill="#fcd34d" font-size="10.5" font-family="SF Mono, monospace">${Math.round(dur).toLocaleString()} ms</text>
      </g>
    `;
  }).join("");

  return `
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="模型累计节省 Token 与平均耗时对比图">
      <defs>
        <linearGradient id="gradSaved" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stop-color="#6366f1" />
          <stop offset="100%" stop-color="#22d3ee" />
        </linearGradient>
        <linearGradient id="gradDur" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stop-color="#f59e0b" />
          <stop offset="100%" stop-color="#fbbf24" />
        </linearGradient>
      </defs>
      ${rows}
    </svg>
  `;
}
