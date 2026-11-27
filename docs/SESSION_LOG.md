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

## 2026-11-27 — v0.1 核心引擎（feat/core-engine）

- 实现六个 CLI 操作、AST 切片、SQLite 四表、匿名候选的工作区生命周期与桌面交接 Runner。裁判端和 CLI 复用同一业务入口。核心运行及测试均使用 Python 标准库。
- `python3 -m unittest discover -s tests -v` 的一次完整输出结尾如下。覆盖精确符号及预算、语法容错、受控路径、分支变更保护、超时截断、原始字节与二进制补丁、失败回滚、并发清理、持久化、脱敏、重试、胜负/平局/放弃和幂等操作。

```text
Ran 20 tests in 5.565s

OK
```

- 独立 CLI 演示使用临时仓库，将故意写错的减法改成加法，只修改 Slot A。以下为六个实际子命令输出的 JSON 字段摘录；命令及临时仓库构建步骤见 [CLI 复现](ARCHITECTURE.md#cli-复现)。该文档的 zsh 命令块也单独执行过，退出码为 0。

```text
$ alloy slice --repo . --target calc.py:add …
{"full_repo_tokens": 283, "sliced_tokens": 19, "saving_ratio": 0.9328621908127208, "truncated": false}
$ alloy arena create …
{"id": "47c9840d942e485f88c2978919cd763d", "status": "awaiting_handoff", "revealed": false}
$ alloy arena collect 47c9840d942e485f88c2978919cd763d slot_a
{"slot_label": "slot_a", "test_exit_code": 0, "diff_stat": " calc.py | 2 +-\n 1 file changed, 1 insertion(+), 1 deletion(-)\n"}
$ alloy arena collect 47c9840d942e485f88c2978919cd763d slot_b
{"slot_label": "slot_b", "test_exit_code": 1, "diff_stat": ""}
$ alloy arena decide 47c9840d942e485f88c2978919cd763d slot_a
{"status": "decided", "winner_slot": "slot_a", "revealed": true}
补丁应用后 add(2,3) = 5
$ alloy ledger summary
{"model_name": "演示乙", "task_category": "修复", "entries": 1, "first_pass_rate": 0.0, "win_rate": 0.0, "avg_duration_ms": 29.0, "saved_tokens": 264, "total_tokens": null, "est_cost_usd": null}
{"model_name": "演示甲", "task_category": "修复", "entries": 1, "first_pass_rate": 1.0, "win_rate": 1.0, "avg_duration_ms": 14.0, "saved_tokens": 264, "total_tokens": null, "est_cost_usd": null}
$ alloy arena cleanup 47c9840d942e485f88c2978919cd763d
{"status": "cleaned", "winner_slot": "slot_a", "revealed": true}
$ git status --short
?? scratch.txt
剩余临时分支 0
```

- 胜者补丁经过 `git apply --check` 并在独立克隆实际应用。第二次清理仍返回 `cleaned`，原仓库的加法文件与未跟踪草稿均保留。两个模型名属于演示输入，本次验收覆盖人工交接协议；自动模型调用与浏览器联调留给后续分支。

## 2026-11-27 — 自动 Runner（feat/runners）

- 实现 Codex 非交互执行与审阅、Ollama 流式与非流式建议、Runner 注册表和只读 CLI 健康检查。代码执行超时复用进程组回收，提示从 stdin 传递。模型请求在测试中使用 Mock。
- 在 `feat/runners` 运行 `python3 -m unittest discover -s tests -v`，38 项通过。临时组合 `feat/ui-studio` 的代码后，44 项通过。真实 `GET /api/health` 返回 200，调用了注册表探测，并按服务配置返回交接目录。
- 在 `feat/runners` 运行 `python3 alloy_cli.py health`，字段摘录如下。

```text
codex_cli.available=true
codex_cli.version=codex-cli 0.171.0-alpha.13.2
ollama_http.available=true
ollama_http.models=["qwen3.5:9b", "bge-m3:latest"]
```

## 2026-11-27 — v0.1 本地 HTTP API 与高质感 Web 控制台（feat/ui-studio）

- **任务目标**：基于 `feat/core-engine` 新建 `feat/ui-studio` 分支，使用纯 Python 标准库与零外部依赖原生 ES6/CSS/SVG 构建 `127.0.0.1:8788` 本地 HTTP API、CLI `serve` 入口与高质感 Web 控制台，并完成自动化测试与真实浏览器端到端验收。
- **实际修改**：
  - 新增 `alloy/server.py`：实现 `ThreadingHTTPServer` 本地服务，强制校验回环地址（拒绝 `0.0.0.0` 及非回环地址），实现 `/api/health`（自动探测本机 `codex_cli`、`ollama_http` 已装模型 `qwen3.5:9b` / `bge-m3:latest` 与 `handoff_pack` 状态，并兼容后续 `probe_local_runners()`）、`/api/repo/inspect`、`/api/slice`、`/api/slices`、`/api/arena/runs*`（含 `collect`、`decide`、`cleanup`、`patch` 下载）及 `/api/ledger/summary`（支持按类别筛选与加权模型汇总），完善 HTTP/1.1 未读正文安全排空与 `SIGINT`/`SIGTERM` 优雅关闭。
  - 修改 `alloy_cli.py`：新增 `serve [--host 127.0.0.1] [--port 8788]` 启动子命令。
  - 新增 `web/` 前端静态资源（`web/index.html`、`web/styles.css`、`web/app.js`、`web/modules/highlight.js`、`web/modules/diff.js`、`web/modules/charts.js`）：实现暗色精密工业风格三视图工作台、Python 语法高亮、双栏带行号可按文件折叠红绿 Unified Diff、盲评加密遮罩到揭晓仪式状态切换、以及原生 SVG 双图表账本。
  - 新增 `tests/test_server.py`：补充回环绑定安全拦截、离线静态资源纯净度与目录穿越防御、异常 JSON 契约、切片落库、盲评全链路脱敏与揭晓补丁校验、以及 `alloy_cli.py serve` 信号优雅退出共 6 项集成测试。
- **实测验证结果**：
  - 全量单元测试与集成测试 `python3 -m unittest discover -s tests -v`：

```text
Ran 26 tests in 7.492s

OK
```

  - 真实浏览器端到端联调（访问 `http://127.0.0.1:8788`）：
    1. 顶栏实时识别 `codex-cli 0.171.0-alpha.13.2`、`ollama_http`（`qwen3.5:9b · bge-m3:latest`）与 `handoff_pack` 就绪；
    2. 切片视图对本仓 `alloy/arena.py:Arena.decide` 实测从全仓 `29,642 Tokens` 压缩至 `726 Tokens`（节省 `97.6%`），依赖芯片、Python 语法高亮与一键复制交接 Prompt 正常；
    3. 盲评竞技场在揭晓前 DOM 与接口均未出现任何真实模型名或 `handoff_pack` 字样；双槽一键回收验收、Unified Diff 文件折叠、盲选胜者后揭晓真实模型、导出 `.patch` 与安全清理临时 Worktree 闭环顺畅；
    4. 效能账本原生 SVG 图表与按任务类别筛选响应正常，全程浏览器控制台错误数为 `0`。
- **遗留问题 / 下一步**：待 `feat/runners` 分支完成 `codex_cli` 与 `ollama_http` 自动派发适配器后，与 `feat/core-engine`、`feat/ui-studio` 合并联调自动执行模式。

## 2026-11-27 — v0.1 三分支合并与健康探测整理（main）

- 依次快进合并 `feat/core-engine` 和 `feat/runners`，再通过 `f31e9fe` 合并 `feat/ui-studio`。CLI 保留 `health` 与 `serve`，逐字节核对了两分支新增的原始会话记录。
- `default_probe_runners()` 直接复用 Runner 注册表探测，按 HTTP 服务配置补充人工交接目录。集成测试覆盖 Ollama 在线、离线以及强制刷新，确认健康接口仍返回三类 Runner 的状态。
- 确认三分支提交均可由 `main` 到达后，以 `git worktree remove` 移除了 Runner 临时 Worktree，`git worktree list` 仅列出主工作区。
- 在主工作区运行 `python3 -m unittest discover -s tests -v`，结果如下。

```text
Ran 44 tests in 8.327s

OK
```

- `python3 alloy_cli.py health` 实测识别到 `codex-cli 0.171.0-alpha.13.2`、`qwen3.5:9b` 与 `bge-m3:latest`。真实 `GET /api/health` 返回 200，自动 Runner 字段与 CLI 一致，人工交接字段完整。
