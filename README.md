# Alloy

> 跨模型 Agent 编排、同题盲评与省 Token 调度中枢（Cross-Model Agent Orchestrator, Blind Arena & Token-Lean Control Plane）

**Alloy（合金）** 是一个面向 Apple Silicon macOS 本机环境的零第三方依赖、轻量级多模型工程调度平台。它将不同特长的模型——**Gemini 4 Carbon（Antigravity）**、**GPT-6.2 Astra / Sol（Codex CLI）** 以及本机 **Ollama（`qwen3.5:9b` / `bge-m3:latest`）**——纳入同一套可观测、可隔离、可复盘的本地工作流中，彻底消除重复读仓烧 Token 与同目录写冲突。

---

## 快速开始（Quick Start）

> **环境要求**：Python 3.12+（实测 Python 3.15.2）、Git 2.38+、SQLite 3（Python 标准库内置，**零 `pip install` 外部依赖**）。

### 1. 启动本地 Apple HIG 双主题 Web 控制台（推荐）

```sh
cd alloy
./start.command          # macOS 一键启动并自动打开浏览器（默认监听 127.0.0.1:8788）
# 或手动指定端口：
python3 alloy_cli.py serve --port 8788
```

浏览器打开 `http://127.0.0.1:8788`（默认 **iOS / iPadOS 浅色通透毛玻璃主题**，顶栏右上支持 **浅色 / 深色 / 自动跟随系统** 无闪烁持久化切换，支持键盘 `1`–`5` 快速切屏）：
- **视图 1｜多语言 + `bge-m3` 语义混合切片器**：索引 Python、`JS`/`TS`、`Swift` 与 `C`/`C++` 符号，支持 iOS 胶囊开关一键挂载关联项目记忆与本机 `bge-m3:latest` 增量向量 RRF 混合检索（离线自动无损降级为词法模式），实时展示向量缓存命中率与跨文件语义补充签名。
- **视图 2｜双槽盲评竞技场**：一键编排 `Codex Sol vs Carbon 桌面交接`、`Codex Sol vs Astra（双自动）` 或 `Codex vs Ollama Qwen 3.5`；盲选揭晓真实模型归属后，支持「`1. 安全预检 (Dry-Run)` → `2. 确认三方应用`」两步防呆合入主工作区或导出 `.patch`。
- **视图 3｜DAG 流水线监控台（Pipeline Studio）**：基于双主题自适应原生 SVG 拓扑图编排 `slice → implement → test ⇄ fix → review → completed` 条件闭环，实时监控五重硬预算熔断器、人工交接恢复与只读审查门禁。
- **视图 4｜跨会话项目记忆库（Project Memory）**：顶部集成 iOS 搜索栏与 `bge-m3` 语义检索开关，按架构/契约/坑点/决策分类管理事实，支持三源一键提炼去重、导出 Markdown 与移除过期条目。
- **视图 5｜模型效能与路由准备度账本**：基于双主题 SVG 矢量图表对比一次通过率、盲评胜率与累计省 Token，并分层展示各任务类别的**模型路由统计准备度**（样本 `< 3` 明确标注 `insufficient`，不作武断推荐）。

### 2. 命令行（CLI）核心工作流

```sh
# 1) 只读探测本机 Codex CLI 与 Ollama 模型就绪状态
python3 alloy_cli.py health

# 2) 生成多语言上下文切片（支持挂载关联项目记忆与 bge-m3 语义混合检索）
python3 alloy_cli.py slice --repo . --target alloy/slicer.py:build_slice --with-memory --semantic --query-hint "跨会话记忆与向量缓存" --markdown /tmp/slice.md

# 3) 发起混合多 Runner 异步盲评、盲选揭晓与安全三方应用补丁
python3 alloy_cli.py arena create \
  --repo /path/to/target-repo \
  --target pkg/core.py:compute \
  --title "修复边界溢出" \
  --prompt "修复负数输入边界并补充断言" \
  --category "修复" \
  --test-cmd "python3 -m unittest discover -s tests -v" \
  --slot-spec codex_cli:gpt-6.2-sol:medium \
  --slot-spec handoff_pack:Gemini-4-Carbon
python3 alloy_cli.py arena status <run_id>
python3 alloy_cli.py arena decide <run_id> slot_a
python3 alloy_cli.py arena apply <run_id> --dry-run
python3 alloy_cli.py arena apply <run_id> --confirm
python3 alloy_cli.py arena cleanup <run_id>

# 4) 启动带五重硬预算熔断的条件 DAG 自动化流水线
python3 alloy_cli.py pipeline run \
  --repo /path/to/target-repo \
  --target pkg/core.py:compute \
  --task "修复边界溢出并通过回归测试" \
  --test-cmd "python3 -m unittest discover -s tests -v"
python3 alloy_cli.py pipeline status <pipe_id>
python3 alloy_cli.py pipeline cleanup <pipe_id>

# 5) 跨会话项目记忆语义检索、导出与路由统计准备度汇总
python3 alloy_cli.py memory extract --repo . --commit HEAD
python3 alloy_cli.py memory list --repo . --query "预算守卫" --semantic
python3 alloy_cli.py ledger summary
python3 alloy_cli.py ledger stats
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

- [x] **v0.1.0（已封版）**：Python AST 最小上下文切片 + Git Worktree 双槽盲评引擎 + `codex_cli` / `ollama_http` / `handoff_pack` 异步多 Runner 调度 + SQLite WAL 效能账本 + 零依赖本地 Web 控制台。
- [x] **v0.2.0（已封版）**：声明式条件 DAG 流水线与五重硬预算熔断器（Pipeline Studio）+ 跨会话项目记忆压缩与防注入/防泄密保护（Project Memory）+ 多语言静态切片（Python / JS / TS / Swift / C++）+ 胜者补丁两步安全三方合并（`git apply --3way`）。
- [x] **v0.3.0（已封版）**：Apple iOS / iPadOS HIG 浅/深双主题毛玻璃视觉体系重构 + 本机 `bge-m3` RRF 语义混合检索与 SQLite 增量向量缓存 + 模型路由统计准备度分层看板 + macOS `start.command` 一键启动。

## 文档索引

- 协作规范：[AGENTS.md](AGENTS.md)
- 架构与接口契约：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- 项目当前状态：[docs/PROJECT_STATE.md](docs/PROJECT_STATE.md)
- 会话变更日志：[docs/SESSION_LOG.md](docs/SESSION_LOG.md)
- v0.1 协作提示词归档：[docs/PROMPTS_V0.1.md](docs/PROMPTS_V0.1.md)
