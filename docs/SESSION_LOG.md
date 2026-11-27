# Alloy 会话变更日志（SESSION_LOG.md）

## 2026-11-27 — 项目初始化（v0.0）
- **任务目标**：正式立项「跨模型 Agent 编排、盲评与省 Token 调度中枢」，定名 **Alloy**，建立项目骨架、架构契约与双模型起步提示词。
- **实际修改**：
  - 创建项目目录 `/Users/dream/Projects/alloy`（原初始化于 `.gemini/antigravity/scratch/alloy`，已迁移至常规项目目录）
  - 编写 `README.md`、`AGENTS.md`、`.gitignore`
  - 编写 `docs/ARCHITECTURE.md`、`docs/PROJECT_STATE.md`、`docs/SESSION_LOG.md`、`docs/PROMPTS_V0.1.md`
  - 初始化 Git 仓库并完成首次提交
- **重要决策**：
  - 经实测本机无 `agy` CLI 但具备 `codex exec/review` 与 Ollama HTTP，决定 v0.1 原生支持 `codex_cli`、`ollama_http`、`handoff_pack` 三类 Runner。
  - v0.1 后端采用 Python 3 标准库零外部依赖起步，先跑通 Python AST 切片 + Git Worktree 隔离盲评 + SQLite 账本 + 高质感 Web 控制台全链路。
- **遗留问题 / 下一步**：按 `docs/PROMPTS_V0.1.md` 启动 GPT-6.2 Astra / Sol 与 Gemini 4 Carbon 分支并行开发 v0.1。
