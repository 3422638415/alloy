# Alloy 项目状态（PROJECT_STATE.md）

更新时间：2026-11-28

## 1. 当前版本与 Git 状态
- 当前阶段：`v0.1` 核心引擎、自动 Runner、本地 HTTP API 和 Web 控制台已集成
- 本次交付分支：`feat/auto-dispatch`，基于已集成三个功能分支的 `main`（6359a7c）
- 项目路径：`/Users/dream/Projects/alloy`

## 2. 已完成
- 完成本机环境与工具链实测（Python 3.15.2、Node v24.14.0、Git 2.54.0、`codex-cli 0.171.0`、Ollama 0.40.16、SQLite 3.54.0；确认无 `agy` CLI）。
- 确定项目名称 **Alloy** 与三类一等 Runner（`codex_cli` / `ollama_http` / `handoff_pack`）。
- 完成 `README.md`、`AGENTS.md`、`docs/ARCHITECTURE.md`、`docs/PROMPTS_V0.1.md` 初始化。
- 已实现 Python AST 双预算切片、WAL 四表存储、双槽 Worktree 盲评、人工交接 Runner 与 CLI 操作（`slice` / `arena` / `ledger` / `health` / `serve`）。
- 已实现仅监听 `127.0.0.1:8788` 的零依赖本地 HTTP API 服务（`alloy/server.py`），完整覆盖 `/api/health`、`/api/repo/inspect`、`/api/slice`、`/api/slices*`、`/api/arena/runs*`（含 `collect` / `decide` / `cleanup` / `patch`）与 `/api/ledger/summary`，内置回环地址强制校验、路径穿越拦截、请求体上限保护与盲评未揭晓强制脱敏。
- 已构建 100% 离线零构建本地 Web 控制台（`web/index.html`、`web/styles.css`、`web/app.js` 及 `web/modules/`），覆盖顶部本机运行器实时探测状态条、AST 上下文切片器、双槽盲评竞技场（含带行号红绿着色可折叠 Unified Diff 与揭晓仪式交互）及原生 SVG 模型效能账本。
- `feat/core-engine` 在临时仓库通过 20 项测试及完整 CLI 流程。胜者补丁已在独立副本实际应用，主仓草稿保留。命令与样本输出见 [架构契约](ARCHITECTURE.md#cli-复现) 和 [会话日志](SESSION_LOG.md)。核心测试使用 Python 3.15.2，其 SQLite 模块链接 3.54.1，本机 SQLite 命令行版本为 3.54.0。
- `feat/runners` 通过 38 项测试，包含 Codex 非交互执行与审阅、Ollama 流式与非流式建议、统一换算用量、异常降级及注册表。临时组合 UI 代码后通过 44 项测试，真实 `GET /api/health` 返回 200。
- `feat/ui-studio` 的全量 26 项自动化测试（`python3 -m unittest discover -s tests -v`，含 `tests/test_server.py` 6 项服务端端到端集成测试）全部通过，并在真实浏览器完成三大视图联调验收（控制台 0 报错）。
- `main` 合并验收通过全部 44 项测试。实测 `health` 及 `GET /api/health` 识别到 Codex 与两个 Ollama 模型，HTTP 保留人工交接状态及数据目录。已通过普通 `git worktree remove` 移除 Runner 临时 Worktree。

- `feat/auto-dispatch` 已接通槽位级配置、双线程后台派发、统一验收、单轮取消、建议文件与 CLI 进度查询。旧库按缺失列原地升级。全量 59 项测试通过，包含独立 CLI 进程间的排队与脱敏验证。

## 3. v0.1 进度
- [x] 核心后端引擎（`alloy/models.py`、`storage.py`、`slicer.py`、`worktree.py`、`alloy_cli.py`）与单元测试（已在 `feat/core-engine` 验收）
- [x] 自动 Runner（`codex_cli.py`、`ollama_http.py`）、注册表、只读探测与 Mock 测试（已在 `feat/runners` 验收）
- [x] 本地 HTTP API 与高质感 Web 控制台（`alloy/server.py`、`web/`、`tests/test_server.py`）及真实浏览器端到端盲评验收（已在 `feat/ui-studio` 完成）

## 4. 已知约束与注意事项
- Antigravity 无本机 CLI，Carbon 参与盲评统一通过 `handoff_pack`（结构化交接包 + 独立 Worktree 回收）闭环。
- `alloy/server.py` 通过 `alloy.runners.probe_local_runners()` 获取自动 Runner 状态，按服务的数据目录补充人工交接信息。HTTP 创建接口已支持 `slot_specs`；现有 Web 创建表单继续使用兼容的模型列表，Carbon 可按架构文档第 5 节接入槽位配置和状态轮询。
- v0.1 后端保持 Python 3 标准库零第三方依赖，前端零外网 CDN 依赖，保障 Apple Silicon 本机毫秒级离线启动与稳定性。
