# Alloy 项目状态（PROJECT_STATE.md）

更新时间：2026-11-28

## 1. 当前版本与 Git 状态
- 当前版本：**`v1.0.0` 正式封版（全链路闭环已合龙至 `main`）**
- 主干分支：`main`（`v0.1.0` → `v0.2.0` → `v0.3.0` → `feat/v1.0-router-chaos` + `feat/v1.0-release`，标记 `v1.0.0`）
- 项目路径：`/Users/dream/Projects/alloy`（`git worktree list` 仅保留主工作区）

## 2. 已完成里程碑（v0.1.0 → v1.0.0 全闭环）
- **本机环境与零依赖基线**：适配 MacBook Air M4（Apple Silicon ARM64，16GB 统一内存，无风扇），后端纯 Python 3 标准库（实测 3.15.2 + SQLite WAL 3.54.0），前端零构建原生 ES6 + CSS + 内联 SVG（100% 离线零外网 CDN），提供 `./start.command` 一键启动。
- **自适应智能模型路由器（`alloy/router.py`、`alloy/storage.py`、`alloy/server.py`、`web/`）**：
  - 严格基于已揭晓盲评账本，采用 Beta(1,1) 层级先验收缩、Wilson 95% 胜率下界、延迟/资源对数效率曲线与 UCB1 探索加成，实时输出「主力推荐（Recommended）+ UCB 探索挑战者（Challenger）」。
  - CLI `ledger recommend` 与 HTTP `GET /api/ledger/recommend`（支持 `balanced` / `quality` / `speed` / `low_cost` 四种策略偏好与类别联动）均保持**零写库副作用**（冷启动不创建 `alloy.db`，已有库以 SQLite `?mode=ro` + `PRAGMA query_only=ON` 只读打开）。
  - Web 控制台「效能账本」顶部集成 Apple HIG 分组推荐卡片、柔和琥珀探索提示条与 **「⚔️ 一键用推荐组合发起盲评」** 跨视图预填闭环（保留 Arena 随机洗牌盲测公平性）。
- **多语言静态切片与 `bge-m3` 语义混合检索（`alloy/slicer.py`、`alloy/lang_slicers.py`、`alloy/embeddings.py`）**：
  - Python `ast` 精确切片 + `JS`/`TS`、`Swift`、`C`/`C++` 词法掩码与花括号平衡定位（含超长单行降级与递归层数守卫）。
  - SQLite 八表平滑迁移（`embedding_cache`），缩放防溢出 L2 归一化、零向量拦截、维度一致写事务校验与 RRF 混合排序，离线自动无损降级为词法模式。
- **双槽盲评竞技场与胜者补丁安全三方合并（`alloy/arena.py`、`alloy/worktree.py`、`alloy/dispatcher.py`）**：
  - 原生支持 `codex_cli`、`ollama_http`、`handoff_pack` 异步多 Runner 派发、未揭晓阶段全链路身份脱敏、两步 Dry-Run 安全三方合并（`git apply --3way`）与 `shutil.copy2` 索引时间戳保留（彻底消除 macOS `NO_NSEC=1` 同秒等长修改 racy-git 漏检）。
- **声明式条件 DAG 流水线与五重硬预算熔断（`alloy/pipeline.py`、`alloy/pipeline_models.py`）**：
  - 支持 `slice → implement → test ⇄ fix → review → completed` 条件跳转与有界回退边、五重硬预算熔断、自动补丁 UTF-8/模式/路径严格校验与人工只读审查 Diff 不变性门禁。
- **跨会话项目记忆压缩器（`alloy/memory.py`）**：
  - 支持从 `commit`、已揭晓盲评胜者或已完成流水线一键提炼去重、RRF 语义混合检索、Markdown 导出，内置 Unicode 规范化、敏感凭证/大小写隐私路径脱敏与折行 Prompt 注入阻断。
- **Apple iOS / iPadOS HIG 双主题本地 Web 控制台 v1.0（`alloy/server.py`、`web/`）**：
  - 默认浅色通透毛玻璃画布 + 深色磨砂 + 自动跟随系统三态零闪烁切换；顶栏版本徽章升级至 `v1.0`（单行 `53px` 零挤压折行）。
- **内核并发混沌审计与开源合规终审**：
  - 全量 **126 项自动化测试**（`python3 -m unittest discover -s tests -v`）与 `tests/test_chaos_audit.py` 多轮八表并发混沌复跑 100% 通过；真机 Google Chrome 浅/深双主题 E2E 渲染验收通过（Console 错误数 `0`）；`README.md` 升级至 `v1.0.0` 开源展示级，仓库零密钥、零个人隐私路径与零临时数据残留。

## 3. v1.0 进度清单
- [x] 第一阶段：自适应账本智能路由引擎（`alloy/router.py`）、`ledger recommend` 只读 CLI 与八表并发/边界混沌审计加固（`feat/v1.0-router-chaos`）
- [x] 第二阶段：无损合龙与临时 Worktree 清理、`GET /api/ledger/recommend` 挂载、iOS 智能路由推荐卡片与一键发起盲评闭环、开源终审及 **`v1.0.0`** 正式封版（`feat/v1.0-release` → `main`）
