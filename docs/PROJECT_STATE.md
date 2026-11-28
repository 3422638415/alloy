# Alloy 项目状态（PROJECT_STATE.md）

更新时间：2026-11-28

## 1. 当前版本与 Git 状态
- 当前版本：**`v0.2.0` 已封版；`v0.3` 第一阶段后端与检索核开发完成**
- 主干分支：`main`（`c97db33` / `v0.2.0`）
- 当前功能分支：`feat/v0.3-semantic-hybrid`（本机 `bge-m3:latest` 混合语义检索、SQLite 增量向量缓存、基础路由统计与 macOS 一键启动）
- 项目路径：`/Users/dream/Projects/alloy`

## 2. 已完成里程碑（v0.1.0 → v0.2.0 全闭环）
- **本机环境与零依赖基线**：适配 MacBook Air M4（Apple Silicon ARM64，16GB 统一内存，无风扇），后端纯 Python 3 标准库（实测 3.15.2 + SQLite WAL 3.54.0），前端零构建原生 ES6 + CSS + 内联 SVG（100% 离线零外网 CDN）。
- **多语言静态上下文切片器与记忆挂载（`alloy/slicer.py`、`alloy/lang_slicers.py`）**：
  - Python `ast` 精确切片 + `JS`/`TS`、`Swift`、`C`/`C++` 词法掩码与花括号平衡定位，统一提取目标源码、下游依赖签名、上游调用点（±5 行）、关联测试签名与近期提交。
  - 支持 `include_memory=True`（`--with-memory`）按关键词匹配最多 8 条活跃项目事实注入切片头部并纳入同一 Token 预算。
- **双槽盲评竞技场与胜者补丁安全三方合并（`alloy/arena.py`、`alloy/worktree.py`、`alloy/dispatcher.py`）**：
  - 支持 `codex_cli`、`ollama_http`、`handoff_pack` 异步多 Runner 派发、未揭晓阶段全链路身份脱敏与 SQLite 效能账本聚合。
  - 新增 `preview_apply_patch` 与 `apply_winner_patch(..., dry_run=True)` 两步防呆合入（脏工作区强制阻断、临时索引副本 `git apply --check --3way` 零修改预检、异常/冲突精准回滚且禁用 `git reset --hard`）。
- **声明式条件 DAG 流水线与五重硬预算熔断（`alloy/pipeline.py`、`alloy/pipeline_models.py`）**：
  - 支持 `slice → implement → test ⇄ fix → review → completed` 条件跳转与有界回退边；强制校验五重预算（`max_total_steps`、`max_retries_per_stage`、`max_wall_seconds`、`max_total_tokens`、`max_est_cost_usd`）；Codex 严预算调用前 `fail-closed` 熔断（`halted_budget`）；人工只读审查阶段强制校验前后工作区 Diff 不变性。
- **跨会话项目记忆压缩器（`alloy/memory.py`）**：
  - 七表平滑在线迁移（`project_facts`），支持从 `commit`、已揭晓盲评胜者或已完成流水线一键提炼去重、Markdown 导出，内置敏感凭证/仓库外隐私路径脱敏与中英文 Prompt 注入指令拦截。
- **高质感本地 Web 控制台 v0.2（`alloy/server.py`、`web/`）**：
  - 仅监听 `127.0.0.1:8788`，全量 `/api/*` 路由（含 `POST`、`DELETE`）强制实施回环 `Host` 与同源 `Origin` / `Sec-Fetch-Site` 防护，优雅停机自动取消并回收活跃盲评与活跃流水线任务。
  - 五大核心视图（`1`–`5` 快捷键）：多语言切片器（带语言徽章与记忆挂载）、盲评竞技场（带两步 Dry-Run 三方应用守卫）、DAG 流水线监控台（原生交互式 SVG 拓扑图、五项预算仪表、交接/审查/中断恢复工作台）、项目记忆库、模型效能账本。
- **跨模型安全终审与全量验收**：
  - 完成 `worktree.py`、`pipeline.py`、`memory.py` 与 `server.py` 跨模型边界复审与加固（非 ASCII Git 转义路径解码回滚、自动补丁符号链接祖先穿透拦截、Prompt 注入落盘阻断、`DELETE` 跨源 CSRF 拦截）。
  - 全量 **94 项自动化测试**（`python3 -m unittest discover -s tests -v`）100% 通过；Node v24 ES6 模块加载、112 项 DOM ID 绑定与 `127.0.0.1:8788` 实时全链路 E2E 核验全部通过。

## 3. v0.2 进度清单
- [x] 第一阶段：声明式条件 DAG 引擎、五重硬预算熔断、中断/交接恢复与六表迁移（`feat/v0.2-dag-engine`）
- [x] 第二阶段：跨会话项目记忆压缩器、多语言轻量切片、胜者补丁安全预检与三方应用（`feat/v0.2-memory-slicer`）
- [x] 第三阶段：v0.2 本地 HTTP API 扩展、五大视图高质感 Web 控制台、跨模型安全终审与 `v0.2.0` 封版（`feat/v0.2-studio` → `main`）

## 4. v0.3 开发进度
### 第一阶段交付（feat/v0.3-semantic-hybrid，基于 `v0.2.0` / `c97db33`）
- **本机 Ollama 嵌入客户端（`alloy/runners/ollama_http.py`）**：新增 `embed()`，仅访问 `127.0.0.1:11434/api/embed`（404 兼容回退 `/api/embeddings`），单批 ≤ 16、单条截断 2000 字符，离线/超时/异常绝不抛未捕获异常并记录可读降级原因。
- **SQLite 增量向量缓存与 RRF 混合检索核（`alloy/embeddings.py`、`alloy/storage.py`）**：事务性平滑迁移新增第 8 张表 `embedding_cache`（支持 v0.1 四表无损升八表），纯标准库 L2 归一化 + `array('f')` BLOB 存储 + 点积余弦相似度 + RRF 混合排序器，嵌入前强制脱敏密钥与隐私路径。
- **语义增强记忆与跨文件切片（`alloy/memory.py`、`alloy/slicer.py`、`alloy/models.py`）**：支持 `use_semantic` RRF 记忆召回、`SliceRequest.semantic_assist` / `query_hint` 最多补充 5 条跨文件语义符号签名（严格受同一 Token 预算控制）与 `SlicePack.retrieval_meta`。
- **基础路由统计与一键启动（`alloy/storage.py`、`alloy_cli.py`、`start.command`）**：新增 `Storage.route_stats(task_category)`（输出 `insufficient` / `preliminary` / `reliable` 三档置信度）、CLI `slice --semantic --query-hint`、`memory list --query --semantic`、`ledger stats` 及 macOS 一键启动脚本 `start.command`。
- 全量 **101 项自动化测试**（94 项既有 + 7 项新增）100% 通过；详见[架构契约第 8 节](ARCHITECTURE.md#8-v03-第一阶段契约本机-bge-m3-语义混合检索与基础路由统计)与[会话日志](SESSION_LOG.md)。

### 后续阶段规划（v0.3）
- Astra 接入基于 `route_stats` 的自适应多臂老虎机模型路由推荐；
- Carbon 映射 v0.3 HTTP API 与 Web 控制台语义检索 / 路由统计视图。
