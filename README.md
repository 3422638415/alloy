# Alloy `v1.0.0`

> **跨模型智能路由、同题盲评竞技与省 Token 工程控制平面**  
> *Cross-Model Adaptive Router, Blind Arena, Budgeted DAG Pipeline & Token-Lean Context Slicer for Apple Silicon*

**Alloy（合金）** 是一个面向 macOS / Apple Silicon 本机环境的**零第三方依赖**（Pure Python 3 标准库 + 零外网 CDN 原生 ES6）多模型软件工程调度中枢。它将不同定位的本地与桌面模型——**Gemini 4 Carbon（Antigravity 桌面交接）**、**GPT-6.2 Sol / Astra（Codex CLI 自动执行）** 以及本机离线 **Ollama（`qwen3.5:9b` 代码生成 + `bge-m3:latest` 向量嵌入）**——纳入同一套可观测、可隔离、可复盘的本地闭环工作流中，消除重复全仓读代码烧 Token、同目录并发写冲突与主观印象选型偏差。

---

## 核心能力全景（Core Capabilities）

| 核心模块 | 关键工程特性 | 对应源码模块 |
| :--- | :--- | :--- |
| **1. 多语言静态切片 + `bge-m3` 语义混合检索** | Python `ast` 精确语法树 + `JS`/`TS`/`Swift`/`C`/`C++` 词法状态机切片；增量 SQLite `float32` 向量缓存 + RRF（Reciprocal Rank Fusion）跨文件混合召回；离线无损回退词法模式。 | `alloy/slicer.py`<br>`alloy/lang_slicers.py`<br>`alloy/embeddings.py` |
| **2. 多 Runner 异步隔离盲评竞技场（Blind Arena）** | 双槽位独立 Git Worktree 物理隔离；支持 `codex_cli`、`ollama_http`、`handoff_pack` 混编并行派发；**未揭晓前全链路身份脱敏**；胜者补丁支持「`Dry-Run 预检` → `git apply --3way` 三方合入」两步防呆与异常无损回滚。 | `alloy/arena.py`<br>`alloy/worktree.py`<br>`alloy/dispatcher.py` |
| **3. 声明式条件 DAG 流水线（Pipeline Studio）** | 内置 `slice → implement → test ⇄ fix → review → completed` 条件跳转与有界重试闭环；配备**步数、阶段重试、墙钟时长、总 Token、预估成本**五重硬预算熔断器与只读人工审查门禁。 | `alloy/pipeline.py`<br>`alloy/pipeline_models.py` |
| **4. 跨会话项目记忆压缩器（Project Memory）** | 从 Git 提交、已揭晓盲评胜者或已完成流水线一键提炼架构/契约/坑点/决策事实；支持 `bge-m3` 语义检索与 Markdown 导出；内置凭证/隐私路径脱敏与 Prompt 注入阻断。 | `alloy/memory.py` |
| **5. 自适应智能模型路由器（Adaptive Model Router）** | 严格基于已揭晓盲评账本，融合 **Beta(1,1) 层级后验、Wilson 95% 胜率下界、延迟/成本对数效率** 与 **UCB1 探索奖励**，输出「主力推荐 + 探索挑战者」及 4 种策略偏好（均衡 / 质量优先 / 速度优先 / 低成本）。 | `alloy/router.py`<br>`alloy/storage.py` |
| **6. Apple iOS / iPadOS HIG 双主题本地控制台** | 默认浅色通透毛玻璃 + 深色磨砂 + 跟随系统三态无闪烁切换；零构建原生 ES6 模块化架构、零外网请求，仅绑定回环地址 `127.0.0.1`。 | `alloy/server.py`<br>`web/` |

---

## 系统架构拓扑（Architecture Overview）

```mermaid
flowchart TB
  subgraph UI["Apple iOS / iPadOS HIG 本地控制台 (web/ · 100% 离线零 CDN)"]
    V1["1. 语义上下文切片"]
    V2["2. 双槽盲评竞技场"]
    V3["3. 条件 DAG 流水线"]
    V4["4. 跨会话项目记忆"]
    V5["5. 效能账本与智能路由"]
  end

  subgraph API["本地回环安全网关 (alloy/server.py · 127.0.0.1 Only + Origin/Host 防重绑定)"]
    HTTP["REST JSON API + 静态资源托管"]
  end

  subgraph Core["零外部依赖 Python 3 标准库内核 (alloy/)"]
    Slicer["AST + 多语言切片器\n+ RRF 混合检索"]
    Arena["Git Worktree 盲评引擎\n+ 3-Way 安全补丁合入"]
    Pipe["条件 DAG 状态机\n+ 五重硬预算熔断"]
    Memory["记忆提炼与防注入清洗"]
    Router["Beta + Wilson + UCB\n自适应模型路由器"]
    DB[("SQLite WAL 八表存储\n(data/alloy.db)")]
  end

  subgraph Runners["多运行器统一适配层 (alloy/runners/)"]
    R1["codex_cli\n(GPT-6.2 Sol / Astra)"]
    R2["ollama_http\n(qwen3.5:9b + bge-m3)"]
    R3["handoff_pack\n(Gemini 4 Carbon 零 Key 交接)"]
  end

  UI <--> HTTP
  HTTP --> Slicer & Arena & Pipe & Memory & Router
  Slicer & Arena & Pipe & Memory & Router <--> DB
  Arena & Pipe --> R1 & R2 & R3
  Slicer & Memory -. "增量嵌入缓存未命中时" .-> R2
```

---

## 一键启动与快速上手（Quick Start）

> **运行环境基线**：Python `3.12+`（实测 `Python 3.15.2`）、Git `2.38+`、SQLite 3（Python 标准库内置）。**无需 `pip install` 任何第三方依赖，无需配置任何云端 API Key 即可启动全套本地能力。**

### 1. 一键启动 Apple HIG 双主题 Web 控制台（推荐）

```sh
cd alloy
./start.command          # macOS 双击或终端一键启动，自动打开 http://127.0.0.1:8788
# 或显式指定监听端口与自定义数据目录：
python3 alloy_cli.py --data-dir ./data serve --port 8788
```

打开浏览器访问 `http://127.0.0.1:8788`（支持键盘数字键 `1`–`5` 快速切换五大工作台，右上角一键切换 **浅色 / 深色 / 自动** 主题）：
1. **效能账本 → 智能模型路由推荐**：切换 `均衡` / `质量优先` / `速度优先` / `低成本` 分段控件查看当前类别的主力模型与 UCB 挑战者；样本 `< 3` 时自动展示柔和琥珀色探索提示，点击 **「⚔️ 一键用推荐组合发起盲评」** 即可将推荐组合直接带入竞技场随机洗牌盲测。
2. **上下文切片 → 最小 Token 打包**：选择目标文件/函数，按需开启「关联项目记忆」与「`bge-m3` 语义混合检索」，一键复制结构化交接 Prompt 或直接送入盲评竞技场 / DAG 流水线。
3. **盲评竞技场 → 盲选揭晓与安全合入**：并排审阅匿名 `Slot A` 与 `Slot B` 的测试通过状态与 Unified Diff，盲选定胜揭晓真实身份后，按「`1. 安全预检 (Dry-Run)` → `2. 确认三方应用`」安全合入主工作区。

### 2. CLI 速查手册（Command-Line Cheat Sheet）

```sh
# 1) 只读探测本机运行器（Codex CLI / Ollama qwen3.5:9b & bge-m3 / Handoff）
python3 alloy_cli.py health

# 2) 生成多语言最小上下文切片（可选挂载项目记忆与 bge-m3 语义混合召回）
python3 alloy_cli.py slice \
  --repo . \
  --target alloy/router.py:ModelRouter.recommend \
  --with-memory --semantic --query-hint "Wilson 胜率下界与 UCB 探索奖励" \
  --markdown /tmp/slice.md

# 3) 基于已揭晓账本执行零副作用只读智能模型路由推荐
python3 alloy_cli.py ledger recommend --category "修复" --bias balanced
python3 alloy_cli.py ledger stats --category "修复"
python3 alloy_cli.py ledger summary

# 4) 创建双槽异步隔离盲评、盲选揭晓、三方补丁预检/合入与安全清理
python3 alloy_cli.py arena create \
  --repo /path/to/target-repo \
  --target pkg/core.py:compute \
  --title "修复边界溢出" \
  --prompt "修复负数输入边界并补充单元测试" \
  --category "修复" \
  --test-cmd "python3 -m unittest discover -s tests -v" \
  --slot-spec codex_cli:gpt-6.2-sol:high \
  --slot-spec handoff_pack:Gemini-4-Carbon
python3 alloy_cli.py arena status <run_id>
python3 alloy_cli.py arena decide <run_id> slot_a
python3 alloy_cli.py arena apply <run_id> --dry-run
python3 alloy_cli.py arena apply <run_id> --confirm
python3 alloy_cli.py arena cleanup <run_id>

# 5) 创建并管理带五重硬预算熔断的条件 DAG 自动化流水线
python3 alloy_cli.py run create \
  --repo /path/to/target-repo \
  --target pkg/core.py:compute \
  --prompt "修复边界溢出并通过回归测试" \
  --test-cmd "python3 -m unittest discover -s tests -v"
python3 alloy_cli.py run status <pipe_id>
python3 alloy_cli.py run cleanup <pipe_id>

# 6) 跨会话项目记忆提炼、语义检索与 Markdown 导出
python3 alloy_cli.py memory extract --repo . --commit HEAD
python3 alloy_cli.py memory list --repo . --query "预算熔断" --semantic
python3 alloy_cli.py memory export --repo . --output /tmp/PROJECT_MEMORY.md
```

### 3. 运行全量自动化与并发混沌测试套件

```sh
python3 -m unittest discover -s tests -v
```
> 全套 **126 项自动化测试**（含八表混合读写并发、流水线竞态恢复、恶意符号链接补丁拦截与向量维度突变混沌审计 `tests/test_chaos_audit.py`）均基于 `tempfile` 隔离沙箱运行，**零外网依赖、零付费 API 消耗**。

---

## Apple Silicon 无风扇设计哲学与安全红线

- **专为 16GB 无风扇 MacBook Air 调优**：全部后端组件采用纯 Python 3 标准库按需短连接 SQLite WAL，前端零 Node/Webpack 常驻监听进程；仅当存在运行中槽位且页面处于前台可见时启动单飞轻量轮询，空闲态 CPU 占用趋近于 `0%`。
- **回环隔离与反 DNS Rebinding**：HTTP 服务硬性校验仅允许绑定 `127.0.0.1` / `::1`，全量 `/api/*` 强制校验回环 `Host` 与同源 `Origin` / `Sec-Fetch-Site`。
- **受控 Worktree 与非破坏性回滚**：所有临时分支与候选目录严格受限于 `.alloy_worktrees/` 并带 `.owner` 归属凭据与逐级符号链接拦截，绝不对用户主工作区执行 `git reset --hard`。
- **有界子进程与防死循环过热**：所有 Git、验收测试、Codex CLI 与本地 Ollama 流式请求均强制绑定进程组超时（`timeout`）、取消信号（`Cancellation`）与字节截断上限。

---

## 演进里程碑（Release History）

- [x] **`v0.1.0`**：Python AST 最小上下文切片 + Git Worktree 双槽盲评引擎 + `codex_cli` / `ollama_http` / `handoff_pack` 异步多 Runner 派发 + SQLite WAL 效能账本 + 本地 Web 控制台。
- [x] **`v0.2.0`**：声明式条件 DAG 流水线与五重硬预算熔断器（Pipeline Studio）+ 跨会话项目记忆压缩与防注入保护（Project Memory）+ 多语言静态切片（Python / JS / TS / Swift / C++）+ 胜者补丁两步安全三方合入（`git apply --3way`）。
- [x] **`v0.3.0`**：Apple iOS / iPadOS HIG 浅/深双主题毛玻璃视觉体系全面重构 + 本机 `bge-m3` RRF 语义混合检索与增量向量缓存 + 路由准备度看板 + `./start.command` 一键启动。
- [x] **`v1.0.0`（当前正式版）**：自适应智能模型路由引擎（Beta 层级后验 + Wilson 胜率下界 + UCB1 探索挑战者 + 4 策略偏好）+ iOS 智能路由推荐卡片与一键带参发起盲评闭环 + 内核八表并发与边界混沌审计加固。

## 文档索引

- 多 Agent 协作规范：[AGENTS.md](AGENTS.md)
- 系统架构与 HTTP/CLI 契约：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- 当前项目状态：[docs/PROJECT_STATE.md](docs/PROJECT_STATE.md)
- 会话研发与实测日志：[docs/SESSION_LOG.md](docs/SESSION_LOG.md)
- 初版协作提示词归档：[docs/PROMPTS_V0.1.md](docs/PROMPTS_V0.1.md)
