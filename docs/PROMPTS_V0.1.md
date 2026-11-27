# Alloy v0.1 双模型协作开工提示词

以下三份提示词可直接分别交给 **GPT-6.2 Astra（Codex）**、**Gemini 4 Carbon（Antigravity）** 和 **GPT-6.2 Sol（Codex）** 执行。建议先开 `feat/core-engine` 跑 **Prompt A**（或在确定 API 契约后与 **Prompt B** 在独立分支并行推进）。

---

## Prompt A：发给 GPT-6.2 Astra（Codex）— 构建 v0.1 核心内核、AST 切片与盲评隔离引擎

```text
你是 Alloy 项目的核心后端架构师，请在本机仓库 `/Users/dream/.gemini/antigravity/scratch/alloy` 中实现 Alloy v0.1 的核心引擎与单元测试。

【背景与当前环境】
- 设备：MacBook Air M4（macOS ARM64，16GB 统一内存，无风扇）。
- 工具链：Python 3.15.2（使用 `python3`）、Git 2.54.0、SQLite 3.54.0、`codex-cli 0.171.0`、Ollama 0.40.16（已装 `qwen3.5:9b`、`bge-m3:latest`）。
- 请先完整阅读仓库内的 `AGENTS.md`、`docs/ARCHITECTURE.md` 与 `docs/PROJECT_STATE.md`。

【任务目标】
在新建分支 `feat/core-engine` 上，仅使用 Python 3 标准库实现以下核心模块并达到全测试通过：
1. `alloy/models.py`：定义强类型 dataclass（`SliceRequest`、`SlicePack`、`ArenaRun`、`CandidateSlot`、`LedgerEntry` 等）及 JSON 序列化方法。
2. `alloy/storage.py`：实现 SQLite（WAL 模式，默认落盘 `data/alloy.db`）的初始化建表与 CRUD，严格覆盖 `slices`、`arena_runs`、`arena_candidates`、`ledger_entries` 四张表；实现盲评脱敏查询（`revealed=0` 时不返回真实 `model_name` 和 `runner_type`）。
3. `alloy/slicer.py`：实现 Python AST 级最小上下文切片器：
   - 支持按 `文件路径` 或 `文件路径:函数名/类名` 定位精确源码；
   - 自动抽取被调用的同仓函数/类签名（仅签名+docstring）、上游调用点上下文（±5 行）、关联测试文件签名、以及最近 3 条 `git log`；
   - 实现字符/Token 预算控制（按优先级截断）并计算相对全仓 `.py` 文件的压缩率（`saving_ratio`），支持导出 Markdown 切片包。
4. `alloy/worktree.py`：实现安全的 Git Worktree 盲评生命周期引擎：
   - 校验目标路径是合法 Git 仓库且目标路径安全；
   - 在 `<repo>/.alloy_worktrees/<run_id>/<slot>` 创建隔离 Worktree 与临时分支 `alloy/<run_id>/<slot>`；
   - 在指定 Worktree 中执行带超时与输出截断限制的验收测试命令，采集退出码、耗时、`git diff --stat` 与完整 Unified Diff；
   - 支持盲选胜者后安全生成 `.patch` 文件，并支持幂等清理临时 Worktree 与分支（严禁破坏目标仓库主工作区未提交文件）。
5. `alloy/runners/base.py` 与 `alloy/runners/handoff_pack.py`：定义 Runner 抽象接口，并实现 `handoff_pack` 适配器（为 Antigravity/Carbon 生成结构化交接包文件到 `data/handoffs/`，包含最小上下文切片、目标 Worktree 路径与验收命令，以及修改完成后的一键 Diff 回收逻辑）。
6. `alloy_cli.py`：提供可运行的命令行子命令 `slice`、`arena create`、`arena collect`、`arena decide`、`arena cleanup`、`ledger summary`。

【约束条件与安全边界】
- 零第三方 pip 依赖，全部代码严格兼容 Python 3.15 标准库。
- 严禁触碰或读取 `~/.gemini/USER_CONTEXT.md` 或用户仓库外的私有敏感文件。
- 所有子进程调用必须设 timeout，避免无风扇 Mac 异常死循环。
- 代码注释、CLI 提示与文档一律使用简体中文。

【测试与验收标准】
- 在 `tests/` 下编写完备的 `unittest` 用例（全部基于 `tempfile.TemporaryDirectory` 动态初始化临时 Git 仓库，不得污染真实仓库）：
  - AST 切片精度测试（含嵌套类、装饰器、预算超限截断、语法错误文件容错）；
  - Worktree 创建、改动采集、测试超时截断、盲评未揭晓脱敏、揭晓后展示、安全清理全流程测试；
  - SQLite 持久化与账本聚合统计测试。
- 运行 `python3 -m unittest discover -s tests -v` 全部通过；提供 CLI 真实端到端演示命令输出。
- 完成后更新 `docs/PROJECT_STATE.md` 与 `docs/SESSION_LOG.md`（切勿编造未运行的测试）。

【最终输出格式】
1. 变更文件清单与核心设计要点；
2. 单元测试与 CLI 实测结果原文摘要；
3. 供后续 Runner（Sol）与前端（Carbon）对接的接口注意事项。
```

---

## Prompt B：发给 Gemini 4 Carbon（Antigravity）— 构建 v0.1 高质感本地 Web 控制台与端到端联调

```text
你是 Alloy 项目的全栈架构师与交互体验负责人，请在本机仓库 `/Users/dream/.gemini/antigravity/scratch/alloy` 中构建 Alloy v0.1 的本地 HTTP API 与高质感 Web 控制台，并完成端到端实测验收。

【背景与当前环境】
- 设备：MacBook Air M4（macOS ARM64，16GB 统一内存）。
- 工具链：Python 3.15.2、Node v24.14.0、Git 2.54.0、SQLite 3.54.0、`codex-cli 0.171.0`、Ollama 0.40.16。
- 请先阅读 `AGENTS.md`、`docs/ARCHITECTURE.md`、`docs/PROJECT_STATE.md`，并检查当前 `main` / `feat/core-engine` 中已有的后端模块与接口签名。

【任务目标】
在新建分支 `feat/ui-studio` 上（若 `feat/core-engine` 尚未合并，可基于当前最新代码并严格按 `docs/ARCHITECTURE.md` 接口契约实现，必要时提供清晰适配层）：
1. `alloy/server.py`：基于 Python 标准库实现仅绑定 `127.0.0.1:8788` 的本地 HTTP API 服务与静态资源托管，严格实现 `docs/ARCHITECTURE.md` 第 3 节定义的全部端点（`/api/health`、`/api/slice`、`/api/slices`、`/api/arena/runs*`、`/api/ledger/summary`），包含参数校验、规范错误 JSON 与优雅关闭。
2. `web/` 高质感本地 Web 控制台（零构建原生 HTML + 现代精致 CSS + 模块化 ES6 JS，追求顶级开发工具如 Linear / Raycast / Prism 级别的深浅协调暗色工业美学、清晰层次与丝滑微交互）：
   - **顶部导航与本机健康状态条**：实时展示本机探测到的 `codex_cli`、`ollama_http`（含 `qwen3.5:9b` / `bge-m3`）与 `handoff_pack` 就绪状态。
   - **视图 1｜AST 上下文切片器（Token Lean Slicer）**：选择本地仓库与目标文件/函数、配置预算，实时生成可视化对比条（原始全仓 Token vs 切片后 Token 与节省百分比）、文件依赖芯片标签、语法高亮源码预览与一键复制交接 Prompt。
   - **视图 2｜多模型同题盲评竞技场（Blind Arena）**：创建盲评任务；并排双栏对比 `Slot A` vs `Slot B` 的测试通过状态、耗时、Diff 统计与带行号红绿着色 Unified Diff（支持按文件折叠）；针对 `handoff_pack` 槽位提供“一键复制任务包路径 / 一键点击回收改动”闭环；底部提供「盲选胜者 → 揭晓真实模型 → 导出 Patch / 清理 Worktree」的仪式感交互。
   - **视图 3｜模型效能与成本账本（Model Ledger）**：使用原生 SVG 图表展示不同模型的一次通过率、盲评胜率、平均耗时与累计节省的 Token 数量，支持按任务类别筛选。
3. 在 `alloy_cli.py` 补充 `serve --port 8788` 启动入口。

【约束条件与安全边界】
- 默认仅监听 `127.0.0.1`，禁止绑定 `0.0.0.0`。
- 前端禁止引入外网 CDN 阻塞依赖（字体与图标使用系统原生栈 + 内联精致 SVG），保证 100% 离线毫秒加载。
- 严格遵守盲评脱敏原则：后端未 `revealed` 前不得在 API 响应或前端 DOM/Console 中泄漏真实模型名。
- 界面文案全部使用简洁专业的简体中文。

【测试与验收标准】
- 补充 API 集成测试（`tests/test_server.py`），覆盖健康检查、切片创建、盲评脱敏校验、胜者揭晓与清理接口。
- 启动本地服务并通过真实浏览器验证三大核心视图的布局、Diff 渲染、盲评揭晓状态切换与控制台零报错。
- 运行 `python3 -m unittest discover -s tests -v` 全部通过；更新 `docs/PROJECT_STATE.md` 与 `docs/SESSION_LOG.md`。

【最终输出格式】
1. 新增/修改文件清单与 UI 架构说明；
2. 自动化测试与页面联调实测结果（附关键验证要点）；
3. 遗留优化点或下一步 v0.2 建议。
```

---

## Prompt C：发给 GPT-6.2 Sol（Codex）— 实现 `codex_cli` 与 `ollama_http` 执行适配器及回归测试

```text
你是 Alloy 项目的集成与测试工程师，请在本机仓库 `/Users/dream/.gemini/antigravity/scratch/alloy` 中实现自动化模型执行适配器（Runner）与完整 Mock 测试套件。

【背景与当前环境】
- 设备：MacBook Air M4（macOS ARM64，16GB 统一内存，无风扇）。
- 已核验本机命令：
  - `codex exec`（支持 `-c model="..."` 切换模型如 `gpt-6.2-sol` / `gpt-6.2-astra` 及从 stdin 读入 Prompt）与 `codex review`；
  - Ollama HTTP API：`http://127.0.0.1:11434/api/generate` 与 `/api/tags`（本机已安装 `qwen3.5:9b`、`bge-m3:latest`）。
- 请先阅读 `AGENTS.md`、`docs/ARCHITECTURE.md` 以及 `alloy/runners/base.py`。

【任务目标】
在新建分支 `feat/runners` 上（基于 `feat/core-engine` 或在独立分支对接 `base.py` 契约），仅用 Python 3 标准库完成：
1. `alloy/runners/codex_cli.py`：封装 `codex exec` 与 `codex review` 非交互调用，支持指定工作目录（目标 Worktree）、指定模型与推理强度参数、严格超时控制、stdout/stderr 截断捕获与耗时记录，并自动检测本机 `codex` 可执行文件是否可用。
2. `alloy/runners/ollama_http.py`：基于 `urllib.request` 封装本机 Ollama 健康探测（列出已安装模型）与非流式/流式代码建议生成调用，解析 Ollama 返回的 `prompt_eval_count` / `eval_count` / 耗时并折算回统一指标结构（未启动 Ollama 时优雅降级返回明确提示，不抛未捕获异常）。
3. `alloy/runners/__init__.py`：实现 Runner 注册表与本机可用性探测函数 `probe_local_runners()`，供 `/api/health` 与 CLI 调用。
4. `tests/test_runners.py`：使用 `unittest.mock` 覆盖正常执行、超时中止、非零退出码、Ollama 未启动、以及 `codex` 缺失时的全部边界测试（测试中不得真实发起高消耗远程 API 请求）。

【约束条件与安全边界】
- 零第三方依赖，仅使用 Python 3 标准库。
- 严禁在日志或异常输出中打印任何环境变量中的敏感 Token/Key。
- 任何真实外部进程调用必须有明确超时上限（默认 300s，可配置）。

【测试与验收标准】
- 运行 `python3 -m unittest discover -s tests -v` 全部通过；
- 提供一次本机只读探测命令输出（验证 `probe_local_runners()` 正确识别本机 `codex` 与 Ollama 状态）。
```
