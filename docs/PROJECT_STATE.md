# Alloy 项目状态（PROJECT_STATE.md）

更新时间：2026-11-28

## 1. 当前版本与 Git 状态
- 当前版本：**`v0.3.0` 正式封版（全链路闭环已合龙至 `main`）**
- 主干分支：`main`（`v0.1.0` → `v0.2.0` → `feat/v0.3-semantic-hybrid` → `feat/v0.3-ios-studio`，标记 `v0.3.0`）
- 项目路径：`/Users/dream/Projects/alloy`

## 2. 已完成里程碑（v0.1.0 → v0.3.0 全闭环）
- **本机环境与零依赖基线**：适配 MacBook Air M4（Apple Silicon ARM64，16GB 统一内存，无风扇），后端纯 Python 3 标准库（实测 3.15.2 + SQLite WAL 3.54.0），前端零构建原生 ES6 + CSS + 内联 SVG（100% 离线零外网 CDN），提供 `./start.command` 一键启动。
- **多语言静态切片与 `bge-m3` 语义混合检索（`alloy/slicer.py`、`alloy/lang_slicers.py`、`alloy/embeddings.py`）**：
  - Python `ast` 精确切片 + `JS`/`TS`、`Swift`、`C`/`C++` 词法掩码与花括号平衡定位，提取目标源码、依赖签名、上游调用点（±5 行）、关联测试与近期提交。
  - SQLite 八表平滑在线迁移（`embedding_cache`），纯标准库 L2 归一化 + `array('f')` BLOB 缓存 + RRF 混合排序，支持 `semantic_assist` 跨文件补充高相关符号签名与 `include_memory` 混合记忆召回，离线自动无损降级为词法模式。
- **双槽盲评竞技场与胜者补丁安全三方合并（`alloy/arena.py`、`alloy/worktree.py`、`alloy/dispatcher.py`）**：
  - 原生支持 `codex_cli`、`ollama_http`、`handoff_pack` 异步多 Runner 派发、未揭晓阶段全链路身份脱敏与两步 Dry-Run 安全三方合并（`git apply --3way`）。
- **声明式条件 DAG 流水线与五重硬预算熔断（`alloy/pipeline.py`、`alloy/pipeline_models.py`）**：
  - 支持 `slice → implement → test ⇄ fix → review → completed` 条件跳转与有界回退边、五重硬预算熔断、Codex 严预算 `fail-closed` 预熔断与人工只读审查 Diff 不变性门禁。
- **跨会话项目记忆压缩器（`alloy/memory.py`）**：
  - 支持从 `commit`、已揭晓盲评胜者或已完成流水线一键提炼去重、RRF 语义混合检索、Markdown 导出，内置敏感凭证/仓库外隐私路径脱敏与 Prompt 注入阻断。
- **Apple iOS / iPadOS HIG 双主题本地 Web 控制台 v0.3（`alloy/server.py`、`web/`）**：
  - 默认浅色通透毛玻璃画布（`#EEF1F7` + `rgba(255,255,255,0.88)` 毛玻璃卡片 + Apple System Tints）+ 一键深色磨砂 / 自动跟随系统三态切换（`localStorage` 首屏零闪烁恢复）。
  - iOS Segmented Control 顶栏（单行 53px 零挤压折行）、标准 iOS 胶囊拨动开关、iOS Sheet 毛玻璃侧滑浮层；代码高亮、Unified Diff、SVG 条件 DAG 与账本图表全量响应浅/深双主题切换。
  - 完整对接 `/api/slice` 语义混合检索反馈条、`/api/memory` 语义搜索徽章、`/api/ledger/stats` 模型路由统计准备度分层看板（`insufficient` / `preliminary` / `reliable`）与 `/api/health` 的 `bge-m3` 就绪提示。
- **跨模型安全与开源合规终审**：
  - 完成 `embeddings.py`（超长文本预截断防正则卡顿 + 8192 最大向量维度保护）、`ollama_http.py`、`slicer.py`（语义扫描取消检查）、`server.py`（查询参数长度与控制字符边界）与 `start.command`（端口纯整数校验 + 回环直连防代理劫持）安全加固，仓库零密钥/零隐私路径/零临时数据残留。
  - 全量 **102 项自动化测试**（`python3 -m unittest discover -s tests -v`）100% 通过；真机 Chrome 双主题渲染验收（8 张高清截图、Console 错误数 `0`）与本机 `bge-m3:latest` 实时混合检索 E2E 验证全部通过。

## 3. v0.3 进度清单
- [x] 第一阶段：本机 `bge-m3` 嵌入客户端、SQLite 八表增量向量缓存、RRF 混合检索核、基础路由统计与 `start.command`（`feat/v0.3-semantic-hybrid`）
- [x] 第二阶段：v0.3 HTTP API 对接、Apple iOS / iPadOS HIG 浅/深双主题重构、跨模型安全与开源预检及 `v0.3.0` 封版（`feat/v0.3-ios-studio` → `main`）
