# Alloy

> 跨模型 Agent 编排、同题盲评与省 Token 调度中枢（Cross-Model Agent Orchestrator, Blind Arena & Token-Lean Control Plane）

**Alloy（合金）** 是一个面向 Apple Silicon macOS 本机环境的零第三方依赖、轻量级多模型工程调度平台。它将不同特长的模型——**Gemini 4 Carbon（Antigravity）**、**GPT-6.2 Astra / Sol（Codex CLI）** 以及本机 **Ollama（`qwen3.5:9b` / `bge-m3:latest`）**——纳入同一套可观测、可隔离、可复盘的本地工作流中，彻底消除重复读仓烧 Token 与同目录写冲突。

---

## 快速开始（Quick Start）

> **环境要求**：Python 3.12+（实测 Python 3.15.2）、Git 2.38+、SQLite 3（Python 标准库内置，**零 `pip install` 外部依赖**）。

### 1. 启动本地高质感 Web 控制台（推荐）

```sh
cd /Users/dream/Projects/alloy
python3 alloy_cli.py serve --port 8788
```

浏览器打开 `http://127.0.0.1:8788`（支持键盘 `1` / `2` / `3` 快速切屏）：
- **视图 1｜AST 上下文切片器**：扫描本地 Git 仓库 Python 符号，按字符与 Token 双预算精准提取目标函数、下游调用签名、上游调用点（±5 行）与关联单测，一键复制交接 Prompt 或带入竞技场。
- **视图 2｜双槽盲评竞技场**：一键编排 `Codex Sol vs Carbon 桌面交接`、`Codex Sol vs Astra（双自动）` 或 `Codex vs Ollama Qwen 3.5`；自动槽位在后台双线程持久队列中异步改码并跑验收，实时流光轮询自动更新带行号红绿 Unified Diff，盲选胜者后揭晓真实模型归属并导出 `.patch`。
- **视图 3｜模型效能与成本账本**：基于已揭晓对局的原生 SVG 矢量看板，按任务类别筛选对比各模型一次通过率、盲评胜率、平均耗时与累计省下的 Token。

### 2. 命令行（CLI）核心工作流

```sh
# 1) 只读探测本机 Codex CLI 与 Ollama 模型就绪状态
python3 alloy_cli.py health

# 2) 生成 AST 最小上下文切片并导出 Markdown
python3 alloy_cli.py slice --repo . --target alloy/arena.py:Arena.decide --markdown /tmp/slice.md

# 3) 发起混合多 Runner 异步盲评（Codex 自动执行 vs Carbon 零 Key 桌面交接）
python3 alloy_cli.py arena create \
  --repo /path/to/target-repo \
  --target pkg/core.py:compute \
  --title "修复边界溢出" \
  --prompt "修复负数输入边界并补充断言" \
  --category "修复" \
  --test-cmd "python3 -m unittest discover -s tests -v" \
  --slot-spec codex_cli:gpt-6.2-sol:medium \
  --slot-spec handoff_pack:Gemini-4-Carbon

# 4) 查询实时进度、手动槽位回收、盲选揭晓、查看账本与安全清理
python3 alloy_cli.py arena status <run_id>
python3 alloy_cli.py arena collect <run_id> slot_b
python3 alloy_cli.py arena decide <run_id> slot_a
python3 alloy_cli.py ledger summary
python3 alloy_cli.py arena cleanup <run_id>
```

### 3. 运行全量自动化测试套件

```sh
python3 -m unittest discover -s tests -v
```
*(全部测试基于 `tempfile` 隔离 Git 仓库与本地替身运行，零外网请求、零付费 API 消耗。)*

---

## 原生支持的三种运行器（Runner）

| Runner | 驱动方式 | 典型模型 | 验收流转 |
| :--- | :--- | :--- | :--- |
| `codex_cli` | 本机 `codex exec` / `codex review` 沙箱子进程（支持 `low/medium/high/xhigh` 推理强度） | `gpt-6.2-sol`、`gpt-6.2-astra` | 后台自动执行 → 自动快照 Diff 并跑验收测试 (`evaluated`) |
| `ollama_http` | 本机 Ollama HTTP API（`127.0.0.1:11434`）生成代码建议产物 | `qwen3.5:9b` | 后台生成只读脱敏建议 `outputs/<id>/<slot>.md` → 审阅应用后回收 (`awaiting_handoff`) |
| `handoff_pack` | 零 API Key 结构化交接包 `handoffs/<id>/<slot>.json` | **Gemini 4 Carbon**（及任意桌面端 Agent） | 桌面端在隔离 Worktree 修改 → 一键点击回收改动 (`awaiting_handoff`) |

---

## 安全与工程基线

- **严格回环与反重绑定**：HTTP 服务强制校验仅绑定 `127.0.0.1`，全量 `/api/*` 校验回环 `Host` 与同源 `Origin` / `Sec-Fetch-Site`，拦截 DNS Rebinding 与跨站 CSRF。
- **全链路盲评零泄漏**：未执行 `decide` 揭晓前，SQLite 公开视图、产物预览接口与错误响应均剥离并正则遮盖模型名、Runner 类型及推理强度。
- **受控隔离与防过热**：候选分支与工作区严格受限于 `.alloy_worktrees/` 并带归属校验（禁止符号链接越界，绝不触碰主工作区未提交草稿）；全部子进程与本地请求均强制设置超时、进程组清理与输出上限，适配无风扇 MacBook Air M4。

---

## 里程碑路线图

- [x] **v0.1.0（已封版）**：Python AST 最小上下文切片 + Git Worktree 双槽盲评引擎 + `codex_cli` / `ollama_http` / `handoff_pack` 异步多 Runner 调度 + SQLite WAL 效能账本 + 零依赖高质感本地 Web 控制台。
- [ ] **v0.2**：DAG 自动化「写 → 审 → 测 → 修」闭环流水线、重试/Token 预算熔断器、补丁一键三方合并（`git apply --3way`）及多语言 AST 切片扩展（TypeScript / Swift / C++）。
- [ ] **v0.3**：跨会话项目记忆增量压缩器（`alloy memory`）与基于历史账本胜率的智能路由推荐。

## 文档索引

- 协作规范：[AGENTS.md](AGENTS.md)
- 架构与接口契约：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- 项目当前状态：[docs/PROJECT_STATE.md](docs/PROJECT_STATE.md)
- 会话变更日志：[docs/SESSION_LOG.md](docs/SESSION_LOG.md)
- v0.1 协作提示词归档：[docs/PROMPTS_V0.1.md](docs/PROMPTS_V0.1.md)
