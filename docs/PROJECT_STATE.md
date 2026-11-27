# Alloy 项目状态（PROJECT_STATE.md）

更新时间：2026-11-27

## 1. 当前版本与 Git 状态
- 当前阶段：`v0.1` 核心引擎已实现，自动 Runner 与 HTTP / Web 控制台待接入
- 核心实现分支：`feat/core-engine`
- 项目路径：`/Users/dream/Projects/alloy`

## 2. 已完成
- 完成本机环境与工具链实测（Python 3.15.2、Node v24.14.0、Git 2.54.0、`codex-cli 0.171.0`、Ollama 0.40.16、SQLite 3.54.0；确认无 `agy` CLI）。
- 确定项目名称 **Alloy** 与三类一等 Runner（`codex_cli` / `ollama_http` / `handoff_pack`）。
- 完成 `README.md`、`AGENTS.md`、`docs/ARCHITECTURE.md`、`docs/PROMPTS_V0.1.md` 初始化。

- 已实现 Python AST 双预算切片、WAL 四表存储、双槽 Worktree 盲评、人工交接 Runner 与六个 CLI 操作。
- 在临时仓库实测 20 项 unittest 和完整 CLI 流程。胜者补丁已在独立副本实际应用，主仓草稿保留。命令与样本输出见 [架构契约](ARCHITECTURE.md#cli-复现) 和 [会话日志](SESSION_LOG.md)。
- 核心测试使用 Python 3.15.2；其 sqlite3 模块链接 SQLite 3.54.1，本机 sqlite3 命令行版本为 3.54.0。

## 3. v0.1 进度
- [x] 核心后端引擎（`alloy/models.py`、`storage.py`、`slicer.py`、`worktree.py`、`alloy_cli.py`）与单元测试（已在 feat/core-engine 验收）
- [ ] 自动 Runner（`codex_cli.py`、`ollama_http.py`）、注册表与 Mock 测试；人工 `handoff_pack` 已完成（建议主责：GPT-6.2 Sol）
- [ ] 本地 HTTP API 与高质感 Web 控制台（`alloy/server.py`、`web/`）及端到端盲评演示（建议主责：Gemini 4 Carbon）

## 4. 已知约束与注意事项
- Antigravity 无本机 CLI，Carbon 参与盲评统一通过 `handoff_pack`（结构化交接包 + 独立 Worktree 回收）闭环。
- v0.1 后端保持 Python 3 标准库零第三方依赖，保障 Apple Silicon 极简启动与稳定性。
