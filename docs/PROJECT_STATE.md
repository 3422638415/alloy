# Alloy 项目状态（PROJECT_STATE.md）

更新时间：2026-11-27

## 1. 当前版本与 Git 状态
- 当前阶段：`v0.1` 核心引擎、本地 HTTP API 服务与高质感 Web 控制台已实现并通过端到端验收；自动子进程 Runner 待合并接入
- 当前活跃分支：`feat/ui-studio`（基于 `feat/core-engine`）
- 项目路径：`/Users/dream/Projects/alloy`

## 2. 已完成
- 完成本机环境与工具链实测（Python 3.15.2、Node v24.14.0、Git 2.54.0、`codex-cli 0.171.0`、Ollama 0.40.16、SQLite 3.54.0；确认无 `agy` CLI）。
- 确定项目名称 **Alloy** 与三类一等 Runner（`codex_cli` / `ollama_http` / `handoff_pack`）。
- 完成 `README.md`、`AGENTS.md`、`docs/ARCHITECTURE.md`、`docs/PROMPTS_V0.1.md` 初始化。
- 已实现 Python AST 双预算切片、WAL 四表存储、双槽 Worktree 盲评、人工交接 Runner 与 CLI 操作（`slice` / `arena` / `ledger` / `serve`）。
- 已实现仅监听 `127.0.0.1:8788` 的零依赖本地 HTTP API 服务（`alloy/server.py`），完整覆盖 `/api/health`、`/api/repo/inspect`、`/api/slice`、`/api/slices*`、`/api/arena/runs*`（含 `collect` / `decide` / `cleanup` / `patch`）与 `/api/ledger/summary`，内置回环地址强制校验、路径穿越拦截、请求体上限保护与盲评未揭晓强制脱敏。
- 已构建 100% 离线零构建本地 Web 控制台（`web/index.html`、`web/styles.css`、`web/app.js` 及 `web/modules/`），覆盖顶部本机运行器实时探测状态条、AST 上下文切片器、双槽盲评竞技场（含带行号红绿着色可折叠 Unified Diff 与揭晓仪式交互）及原生 SVG 模型效能账本。
- 全量 26 项自动化测试（`python3 -m unittest discover -s tests -v`，含 `tests/test_server.py` 6 项服务端端到端集成测试）全部通过，并在真实浏览器完成三大视图联调验收（控制台 0 报错）。

## 3. v0.1 进度
- [x] 核心后端引擎（`alloy/models.py`、`storage.py`、`slicer.py`、`worktree.py`、`alloy_cli.py`）与单元测试（已在 `feat/core-engine` 验收）
- [ ] 自动 Runner（`codex_cli.py`、`ollama_http.py`）、注册表与 Mock 测试；人工 `handoff_pack` 及 `server.py` 本机健康探测兼容层已完成（建议主责：GPT-6.2 Sol）
- [x] 本地 HTTP API 与高质感 Web 控制台（`alloy/server.py`、`web/`、`tests/test_server.py`）及真实浏览器端到端盲评验收（已在 `feat/ui-studio` 完成）

## 4. 已知约束与注意事项
- Antigravity 无本机 CLI，Carbon 参与盲评统一通过 `handoff_pack`（结构化交接包 + 独立 Worktree 回收）闭环。
- `alloy/server.py` 已预留 `alloy.runners.probe_local_runners()` 动态兼容入口，后续 `feat/runners` 分支合入时无需修改 HTTP 层即可无缝切换。
- v0.1 后端保持 Python 3 标准库零第三方依赖，前端零外网 CDN 依赖，保障 Apple Silicon 本机毫秒级离线启动与稳定性。
