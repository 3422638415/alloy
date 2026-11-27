# Alloy 项目状态（PROJECT_STATE.md）

更新时间：2026-11-27

## 1. 当前版本与 Git 状态
- 当前阶段：`v0.0`（项目立项与架构规范初始化）
- 分支：`main`（以 `git log -1 --oneline` 实时输出为准）
- 项目路径：`/Users/dream/.gemini/antigravity/scratch/alloy`

## 2. 已完成
- 完成本机环境与工具链实测（Python 3.15.2、Node v24.14.0、Git 2.54.0、`codex-cli 0.171.0`、Ollama 0.40.16、SQLite 3.54.0；确认无 `agy` CLI）。
- 确定项目名称 **Alloy** 与三类一等 Runner（`codex_cli` / `ollama_http` / `handoff_pack`）。
- 完成 `README.md`、`AGENTS.md`、`docs/ARCHITECTURE.md`、`docs/PROMPTS_V0.1.md` 初始化。

## 3. 待完成（v0.1 目标）
- [ ] 核心后端引擎（`alloy/models.py`、`storage.py`、`slicer.py`、`worktree.py`、`alloy_cli.py`）与单元测试（建议主责：GPT-6.2 Astra）
- [ ] Runner 适配层（`codex_cli.py`、`ollama_http.py`、`handoff_pack.py`）与 Mock 测试（建议主责：GPT-6.2 Sol）
- [ ] 本地 HTTP API 与高质感 Web 控制台（`alloy/server.py`、`web/`）及端到端盲评演示（建议主责：Gemini 4 Carbon）

## 4. 已知约束与注意事项
- Antigravity 无本机 CLI，Carbon 参与盲评统一通过 `handoff_pack`（结构化交接包 + 独立 Worktree 回收）闭环。
- v0.1 后端保持 Python 3 标准库零第三方依赖，保障 Apple Silicon 极简启动与稳定性。
