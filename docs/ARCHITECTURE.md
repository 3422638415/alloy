# Alloy 架构与契约设计（v0.1 基线）

## 1. 目标目录结构

```text
alloy/
├── AGENTS.md                 # 多 Agent 协作规范
├── README.md                 # 项目说明与快速开始
├── alloy_cli.py              # CLI 统一入口（slice / arena / ledger / serve）
├── alloy/
│   ├── __init__.py
│   ├── models.py             # 核心数据类（SlicePack / ArenaRun / Candidate / LedgerEntry）
│   ├── storage.py            # SQLite 持久化层（data/alloy.db，WAL 模式）
│   ├── slicer.py             # AST 级最小上下文切片器（v0.1 支持 Python，含预算控制与 Token 估算）
│   ├── worktree.py           # Git Worktree 安全创建、Diff 采集、测试执行、盲选合并与清理
│   ├── runners/
│   │   ├── __init__.py
│   │   ├── base.py           # Runner 抽象基类（统一超时、退出码、耗时与 Token 统计）
│   │   ├── codex_cli.py      # 本机 codex exec / codex review 适配器
│   │   ├── ollama_http.py    # 本机 Ollama HTTP API（127.0.0.1:11434）适配器
│   │   └── handoff_pack.py   # 面向 Antigravity (Carbon) 等桌面端 Agent 的零 Key 交接包适配器
│   └── server.py             # 本地 127.0.0.1 HTTP API 与静态资源托管
├── web/                      # 高质感本地 Web 控制台（静态资源，零构建或轻量构建）
│   ├── index.html
│   ├── styles.css
│   └── app.js
├── tests/                    # 单元测试与端到端集成测试（全部基于临时 Git 仓库隔离运行）
├── docs/
│   ├── ARCHITECTURE.md
│   ├── PROJECT_STATE.md
│   ├── SESSION_LOG.md
│   └── PROMPTS_V0.1.md
└── data/                     # 运行时本地数据库与导出交接包（已加入 .gitignore）
```

## 2. 核心子系统设计

### 2.1 AST 最小上下文切片器（`alloy/slicer.py`）
- **输入**：`repo_path`、目标符号/文件路径列表（如 `alloy/worktree.py:create_worktree`）、可选报错堆栈文本、`max_chars` / `token_budget`。
- **处理流程**：
  1. 使用 Python 标准库 `ast` 解析目标文件与仓库内 `.py` 索引，定位目标函数/类的精确起止行号与源码；
  2. 提取目标代码调用的同仓符号签名（仅保留 `def`/`class` 签名与 docstring，不展开无关实现体），以及直接引用目标符号的上游调用点上下文（±5 行）；
  3. 自动附带与目标文件匹配的 `tests/test_*.py` 签名或最近失败用例，以及近 N 条 `git log -n 3 --oneline` 关联提交摘要；
  4. 按优先级（目标源码 > 报错堆栈 > 上下游签名 > 关联测试 > Git 历史）做预算截断，计算**“原始全仓字符/估算 Token vs 切片后字符/估算 Token”的压缩率**。
- **输出**：结构化 JSON + 一键可读 Markdown 切片包。

### 2.2 Git Worktree 盲评竞技场（`alloy/worktree.py`）
- **状态机**：`created` → `running` → `awaiting_handoff`（仅 `handoff_pack`）→ `evaluated` → `decided` → `cleaned`。
- **隔离原则**：
  - 所有候选 Worktree 统一建于 `<target_repo>/.alloy_worktrees/<run_id>/<blind_label>`（如 `slot_a`、`slot_b`，严格检查目标仓库干净状态或仅基于 `HEAD` 分出临时分支 `alloy/<run_id>/<slot>`）；
  - 盲评阶段前端与裁判视图**仅暴露 `Slot A` / `Slot B` 匿名标签**，隐藏真实模型名与 Runner 类型；用户做出胜负选择后才执行「揭晓（Reveal）」。
- **统一验收**：对每个候选 Worktree 独立运行用户配置的验收命令（如 `python3 -m unittest`），采集退出码、耗时、标准输出摘要、变更文件数、`git diff --stat` 与完整 Unified Diff。
- **安全合并与清理**：用户确认胜者后，支持生成 `.patch` 或安全快进/合并到指定目标分支，并清理临时 Worktree 与临时分支。

### 2.3 SQLite 持久化表结构草案（`alloy/storage.py`）
1. `slices`：`id, created_at, repo_path, query_json, full_repo_tokens, sliced_tokens, saving_ratio, payload_json`
2. `arena_runs`：`id, created_at, repo_path, base_commit, task_title, task_prompt, test_cmd, slice_id, status, winner_slot, revealed`
3. `arena_candidates`：`id, run_id, slot_label, runner_type, model_name, branch_name, worktree_path, status, duration_ms, input_tokens, output_tokens, est_cost_usd, test_exit_code, test_output, diff_stat, diff_patch, notes`
4. `ledger_entries`：`id, created_at, run_id, candidate_id, task_category, runner_type, model_name, first_pass_ok, retries, duration_ms, total_tokens, est_cost_usd, verdict`

## 3. 前后端 HTTP API 契约（v0.1 最小集）

服务默认监听 `http://127.0.0.1:8788`：

- `GET /api/health`：返回服务状态、本机工具链探测结果（`codex_cli`、`ollama_http`、已安装 Ollama 模型列表）。
- `POST /api/slice`：执行 AST 切片，返回切片内容、文件清单、Token 压缩比并落库。
- `GET /api/slices`：历史切片列表。
- `POST /api/arena/runs`：新建盲评任务（自动建 Worktree、按 Runner 类型触发自动执行或生成 `handoff_pack`）。
- `GET /api/arena/runs` / `GET /api/arena/runs/{run_id}`：查询盲评任务详情（未揭晓时强制脱敏 `model_name` 与 `runner_type`）。
- `POST /api/arena/runs/{run_id}/candidates/{slot}/collect`：针对 `handoff_pack` 槽位回收 Worktree 改动并跑统一验收测试。
- `POST /api/arena/runs/{run_id}/decide`：提交盲选胜者（或平局/均放弃）、写入账本并揭晓真实模型归属。
- `POST /api/arena/runs/{run_id}/cleanup`：安全清理该轮临时 Worktree 与分支。
- `GET /api/ledger/summary`：按模型与任务类别聚合一次通过率、胜率、平均耗时、累计省下的 Token 与估算成本。
