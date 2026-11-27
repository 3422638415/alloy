# Alloy

> 跨模型 Agent 编排、同题盲评与省 Token 调度中枢（Cross-Model Agent Orchestrator, Blind Arena & Token-Lean Control Plane）

**Alloy（合金）** 是一个面向 Apple Silicon macOS 本机环境的轻量级多模型工程调度平台。它将不同特长的模型——**Gemini 4 Carbon（Antigravity）**、**GPT-6.2 Astra / Sol（Codex CLI）** 以及本机 **Ollama（`qwen3.5:9b` / `bge-m3`）**——纳入同一套可观测、可隔离、可复盘的本地工作流中，避免重复读仓烧 Token 与同目录写冲突。

## 核心能力路线

1. **AST 级最小上下文切片器（`alloy slice`）**：基于静态依赖分析与 Git 近期改动，只提取目标函数、上下游调用签名与关联测试，大幅压缩输入 Token。
2. **Git Worktree 隔离盲评竞技场（`alloy arena`）**：同一任务并行派发给多个模型候选（独立 Worktree 零冲突），统一跑测试、隐藏模型名展示 Diff 与指标，人工盲选合并。
3. **写 → 审 → 测 → 修 DAG 流水线（`alloy run`）**：支持串/并行任务编排、自动跑单测、失败回退重试与最大重试/预算熔断。
4. **跨会话项目记忆压缩器（`alloy memory`）**：从 `git diff` 与测试输出中自动增量提炼结构化架构事实与已知坑点，降低跨对话上下文漂移。
5. **模型效能与成本账本（`alloy ledger`）**：SQLite 持久化记录各模型在各类任务中的一次通过率、返工轮次、耗时与估算成本，辅助路由决策。

## 原生支持的三种运行器（Runner）

| Runner | 驱动方式 | 典型模型 |
| :--- | :--- | :--- |
| `codex_cli` | 本机 `codex exec` / `codex review` 非交互子进程 | `gpt-6.2-sol`、`gpt-6.2-astra` |
| `ollama_http` | 本机 Ollama HTTP API（`127.0.0.1:11434`） | `qwen3.5:9b`、`bge-m3:latest` |
| `handoff_pack` | 零 API Key 结构化交接包（导出最小任务包 → Antigravity 桌面端在指定 Worktree 执行 → 一键回收 Diff 进入盲评） | **Gemini 4 Carbon**（及任意桌面端 Agent） |

*(后续 v0.2+ 按需可选接入标准 OpenAI/Gemini HTTP API Runner。)*

## 里程碑规划

- **v0.1（MVP 闭环）**：Python AST 最小上下文切片 + Git Worktree 盲评生命周期管理 + `codex_cli` / `ollama_http` / `handoff_pack` 三端 Runner + SQLite 账本 + 高质感本地 Web 控制台（仅监听 `127.0.0.1`）。
- **v0.2**：DAG 自动化「写→审→测→修」引擎、预算/重试熔断器、Tree-sitter 多语言切片扩展（TypeScript / Swift / C++）。
- **v0.3**：跨会话项目记忆压缩器、模型效能历史统计看板、智能路由推荐规则。

## 文档索引

- 协作宪法：[AGENTS.md](AGENTS.md)
- 架构与数据模型：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- 项目当前状态：[docs/PROJECT_STATE.md](docs/PROJECT_STATE.md)
- 会话变更日志：[docs/SESSION_LOG.md](docs/SESSION_LOG.md)
- v0.1 双模型开工提示词：[docs/PROMPTS_V0.1.md](docs/PROMPTS_V0.1.md)
