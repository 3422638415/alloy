# Alloy 项目状态（PROJECT_STATE.md）

更新时间：2026-11-28

## 1. 当前版本与 Git 状态
- 当前版本：**`v0.2` 第二阶段开发完成（后端引擎与 CLI 闭环）**
- 主干分支：`main`（已通过 `--ff-only` 合龙 `feat/v0.2-dag-engine` 至 `065227c`）
- 当前功能分支：`feat/v0.2-memory-slicer`（跨会话记忆压缩器、多语言轻量切片、胜者补丁安全三方应用）
- 项目路径：`/Users/dream/Projects/alloy`

## 2. 已完成里程碑（v0.1.0 全闭环）
- **本机环境与零依赖基线**：适配 MacBook Air M4（Apple Silicon ARM64，16GB 统一内存，无风扇），后端纯 Python 3 标准库（实测 3.15.2 + SQLite WAL 3.54.1），前端零构建原生 ES6 + CSS + 内联 SVG（零外网 CDN）。
- **AST 最小上下文切片器（`alloy/slicer.py`）**：支持精确提取类/方法源码、下游调用签名、上游调用点（±5 行）、关联测试签名与近 3 条提交记录，双预算优先级截断并持久化压缩率。
- **三端 Runner 与后台持久异步调度（`alloy/runners/`、`alloy/dispatcher.py`）**：
  - 原生支持 `codex_cli`（`codex exec/review` 沙箱执行与推理强度配置）、`ollama_http`（`127.0.0.1:11434` 建议产物生成与用量归一化）与 `handoff_pack`（面向 Antigravity / Carbon 的零 Key 交接包）。
  - 基于文件锁租约与双线程 `ThreadPoolExecutor` 的持久队列异步派发、自动快照验收、单轮取消及优雅停机子进程回收。
- **高质感本地 Web 控制台与 HTTP API（`alloy/server.py`、`web/`）**：
  - 仅绑定 `127.0.0.1:8788`，全量 `/api/*` 实施 DNS Rebinding 与跨站 CSRF 防护，未揭晓阶段 API 响应、只读建议抽屉与异常消息全链路零身份泄漏。
  - Web 控制台支持多 Runner 槽位配置与本机探测模型联动、5 组一键对决预设、运行中槽位按需脉冲轮询（空闲零轮询不耗电发热）、Ollama 建议只读侧滑抽屉、带行号可按文件折叠红绿 Unified Diff、仪式感揭晓与原生 SVG 效能账本。
- **跨模型安全审计与全量验收**：
  - 修复并加固跨站 CSRF / DNS Rebinding、产物抽屉未揭晓文本脱敏、符号链接重定向（`outputs/`、`handoffs/`、`patches/`）、模型参数控制字符校验、后台 Dispatcher 停机回收及异常隔离。
  - 全量 **61 项自动化测试**（`python3 -m unittest discover -s tests -v`）100% 通过；真实浏览器端到端完成异步派发轮询、只读脱敏抽屉、盲选揭晓、补丁导出与账本联动验收（控制台 0 报错）。

## 3. v0.1 进度清单
- [x] 核心后端引擎（`alloy/models.py`、`storage.py`、`slicer.py`、`worktree.py`、`alloy_cli.py`）与单元测试
- [x] 自动 Runner（`codex_cli.py`、`ollama_http.py`）、异步调度器（`dispatcher.py`）与 Mock / 并发回归测试
- [x] 本地 HTTP API 与高质感 Web 控制台（`alloy/server.py`、`web/`）多 Runner 异步升级与安全终审
- [x] `README.md` 快速开始完善、`main` 合龙与 `v0.1.0` 封版验证

## 4. v0.2 开发进度
- v0.1 基线存储层（WAL 四表 + 在线列迁移）、子进程管道（进程组超时 + ContextVar 取消信号）与 Runner 注册表边界清晰稳定，可直接在其上扩展：
  1. **DAG 流水线引擎（`alloy run`）**：串联 `CodexCliRunner.exec`（写）→ `CodexCliRunner.review` / `OllamaHttpRunner`（审）→ `Worktrees.collect`（测）→ 失败回退重试与预算熔断；
  2. **跨会话项目记忆压缩器（`alloy memory`）**：从胜者补丁与验收摘要增量提炼结构化项目事实；
  3. **多语言静态切片扩展**与胜者补丁一键安全三方合并（`git apply --3way`）。

### 第一阶段交付（feat/v0.2-dag-engine，已合龙至 main `065227c`）

基于 `v0.1.0` / `3f5879e`。流水线已支持声明式条件 DAG、五个预算字段、逐步持久化、受控回退、人工交接恢复和 CLI 生命周期。内置本地 Ollama 生成与只读审查共用 v0.1 的两线程调度器。严格预算下，当前 Codex CLI 节点在外部调用前熔断。既有竞技场的 Codex 行为沿用 v0.1 契约。

Carbon 可直接对接 `Pipeline(db)`。字段、状态与费率口径见[架构契约第 6 节](ARCHITECTURE.md#6-v02-第一阶段流水线契约)。

### 第二阶段交付（feat/v0.2-memory-slicer）

基于合龙后的 `main`（`065227c`），纯 Python 3 标准库实现：
1. **跨会话项目记忆压缩器（`alloy/memory.py` + `alloy/storage.py`）**：事务性平滑迁移新增第 7 张表 `project_facts`（支持 v0.1 四表旧库无损升级至七表），提供零外部模型规则提炼 + 可选本机有界 `ollama_http` 摘要增强、`repo_path + key` 去重覆盖、精简 Markdown 导出，以及密钥/环境变量值/仓库外绝对隐私路径防泄漏拦截。
2. **多语言轻量符号切片扩展（`alloy/lang_slicers.py` + `alloy/slicer.py`）**：保持 `.py` Python `ast` 切片零回归，新增 JS/TS（`.js/.jsx/.ts/.tsx/.mjs`）、Swift（`.swift`）、C/C++（`.c/.cc/.cpp/.h/.hpp`）词法掩码与花括号层级平衡切片，统一复用双预算截断与 `saving_ratio`；`SliceRequest` 与 `build_slice()` 新增 `include_memory: bool = False`（CLI `--with-memory`），按关键词匹配最多 8 条活跃项目记忆注入头部。
3. **胜者补丁安全预检与三方应用（`alloy/worktree.py` + `alloy/arena.py`）**：新增 `preview_apply_patch` 与 `Arena.apply_winner_patch(..., dry_run=True)`，强制检查主工作区干净度、零修改预检 `git apply --check --3way`（含 `with conflicts` 识别）、失败精准回滚不留脏状态，并统一加固 `patches/`、`outputs/`、`handoffs/` 多级及文件级符号链接拦截。
4. **新增 CLI 入口（`alloy_cli.py`）**：`slice --with-memory`、`memory extract/list/export/prune`、`arena apply <run_id> [--dry-run | --confirm]`。

Carbon 可直接对接 `MemoryStore(db)`、`build_slice(..., include_memory=True, storage=db)` 与 `Arena(db).apply_winner_patch(...)`，完整接口契约与已知边界见[架构契约第 7 节](ARCHITECTURE.md#7-v02-第二阶段契约跨会话记忆多语言切片与胜者补丁安全应用)，全量回归输出见[会话日志](SESSION_LOG.md)。HTTP 路由与 Web 面板联调留待后续前端分支。
