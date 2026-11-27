# AGENTS.md — Alloy 项目级多 Agent 协作规范

本仓库由 **Gemini 4 Carbon（Antigravity）** 与 **GPT-6.2 Astra / Sol（Codex）** 协同构建。任何 Agent 在修改本仓库前必须先阅读本文件与 `docs/PROJECT_STATE.md`。

## 1. 本机实测环境基线（2026-11-27 核验）
- **硬件与系统**：MacBook Air M4（Apple Silicon ARM64，10 核 CPU / 10 核 GPU，16GB 统一内存，512GB SSD，无风扇被动散热），macOS。
- **已核验工具链**：
  - `python3`: Python 3.15.2（注意使用 `python3`，不要假设 `python` 可用）
  - `node`: v24.14.0，`npm`: 11.9.0
  - `git`: 2.54.0
  - `sqlite3`: 3.54.0
  - `codex`: `/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex`（`codex-cli 0.171.0-alpha.13.2`，支持 `codex exec` 与 `codex review`）
  - `ollama`: 0.40.16（已安装本地模型：`qwen3.5:9b`、`bge-m3:latest`）
  - `agy`: **未安装 CLI**（Antigravity 通过桌面 IDE 交互，不可假设存在 `agy` 命令行工具）
  - 包管理：`uv`、`/opt/homebrew/bin/pip3`

## 2. 技术与工程约束
- **v0.1 零重型依赖优先**：后端核心优先使用 **Python 3 标准库**（`ast`、`sqlite3`、`subprocess`、`http.server` / 轻量 WSGI、`json`、`pathlib`、`unittest`），确保零外部 pip 安装即可运行全部核心能力与测试；未经用户明确确认，不要擅自引入重型框架或批量安装全局软件包。
- **前端高质感与轻量并重**：本地 Web 控制台仅绑定 `127.0.0.1`；可采用零构建原生 ES Modules + 现代精致 CSS，或在用户确认后再引入轻量前端构建工具，拒绝粗糙简陋的默认样式。
- **最小可行修改**：先读后改，保持模块边界清晰，避免过度抽象。
- **中文约定**：所有文档、界面文案、代码注释与 Commit 信息默认使用**简体中文**；代码标识符、命令、路径与报错原文保留英文。

## 3. 双模型分工与防冲突规则
- **分支 / Worktree 隔离**：
  - `GPT-6.2 Astra / Sol（Codex）` 建议在 `feat/core-*` 分支开发核心后端引擎、AST 切片、Worktree 隔离逻辑、Runner 适配与单元测试。
  - `Gemini 4 Carbon（Antigravity）` 建议在 `feat/ui-*` 分支开发 Web 控制台、HTTP API 联调、盲评 Diff 渲染、Handoff 交互与端到端测试。
  - **严禁两个 Agent 同时在同一分支的同一工作区直接修改同一文件。**
- **接口契约先行**：后端与前端通过 `docs/ARCHITECTURE.md` 约定的 JSON API Schema 与 CLI 协议对接；变更接口字段前必须同步更新契约文档与测试。

## 4. 测试与验收门禁
- 任何功能合并到 `main` 前必须：
  1. 通过全部自动化测试（`python3 -m unittest discover -s tests -v`）；
  2. 提供可复现的验证命令与真实输出（严禁编造或跳过测试）；
  3. 同步更新 `docs/PROJECT_STATE.md` 与 `docs/SESSION_LOG.md`。

## 5. 安全红线
- 严禁读取、复制或泄露 `~/.gemini/USER_CONTEXT.md`、任何 API Key、环境变量凭证或私有用户文件到仓库及日志中。
- Worktree 操作必须严格限制在受控目录（如 `.alloy_worktrees/`）内，禁止对目标仓库未提交改动执行强制 `git reset --hard` 或破坏性清理。
- 所有本地服务默认仅监听 `127.0.0.1`，不向局域网或公网暴露。
- 子进程执行（`codex exec` / 测试命令）必须强制配置超时（timeout）与输出截断上限，防止无风扇 Mac 死循环过热或撑爆内存。
