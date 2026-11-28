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
- **状态机**：轮次聚合两个候选的进度。自动候选排队执行，人工候选等待交接，具体状态与裁决条件见第 5 节。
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

- `GET /api/health`：返回服务状态、本机工具链探测结果（`codex_cli`、`ollama_http`、已安装 Ollama 模型列表与 `handoff_pack` 目录）。
- `GET /api/repo/inspect?repo=...`：只读扫描指定 Git 仓库内 Python 文件与 AST 类/函数符号列表。
- `POST /api/slice`：执行 AST 切片，返回切片内容、文件清单、Token 压缩比并落库。
- `GET /api/slices` / `GET /api/slices/{slice_id}`：查询历史切片列表与单条切片详情。
- `POST /api/arena/runs`：新建盲评任务（支持 `models` 或 `slot_specs` 双槽位配置，异步非阻塞入队并返回 `201`）。
- `GET /api/arena/runs` / `GET /api/arena/runs/{run_id}`（及 `/status` 别名）：查询盲评任务列表与实时进度（未揭晓时强制脱敏 `model_name`、`runner_type` 与 `reasoning_effort`）。
- `GET /api/arena/runs/{run_id}/candidates/{slot}/artifact`：只读预览候选生成的建议产物（如 `ollama_http` 输出）与验收摘要；未揭晓时自动遮盖产物文本中的身份字样并隐藏原始 `runner_stdout/stderr`，揭晓后返回完整执行报告。
- `POST /api/arena/runs/{run_id}/candidates/{slot}/collect`：针对 `awaiting_handoff` / `evaluated` 槽位回收 Worktree 改动并跑统一验收测试。
- `POST /api/arena/runs/{run_id}/cancel`：停止单轮后台自动任务，保留临时 Worktree 与已生成结果。
- `POST /api/arena/runs/{run_id}/decide`：提交盲选胜者（或平局/均放弃）、写入账本并揭晓真实模型归属。
- `GET /api/arena/runs/{run_id}/patch`：揭晓后下载胜者 Unified Diff `.patch` 补丁文件。
- `POST /api/arena/runs/{run_id}/cleanup`：安全清理该轮临时 Worktree 与分支。
- `GET /api/ledger/summary`：按模型与任务类别聚合一次通过率、胜率、平均耗时、累计省下的 Token 与估算成本。
- **全路由安全门禁**：所有 `/api/*` 请求校验回环 `Host` 头（防御 DNS Rebinding），所有 `POST` 写操作校验同源 `Origin` 与 `Sec-Fetch-Site`（防御跨站 CSRF），未揭晓轮次的错误响应同步执行身份词脱敏。

## 4. 核心引擎已实现的对接契约（feat/core-engine）

### 切片与存储

- `build_slice(SliceRequest(repo_path, targets, error_stack="", max_chars=32000, token_budget=8000))` 返回 `SlicePack`。`to_dict()` / `to_json()` 用于数据交换，`to_markdown()` 为实际投递文本。独立切片读取工作区当前文件，竞技场创建时读取两个槽位共享的开赛提交。
- `sections` 按优先级排列。每项含 `kind, source, text, start_line, end_line`，行号为原始源码的一基闭区间。文件或限定符号如 `pkg/core.py:Outer.Inner.method` 均可定位。依赖解析覆盖直接调用、静态导入与别名、类构造、可解析的方法和装饰器。动态分派与运行时注入可能缺失。语法错误文件可按整文件提取，按符号定位会报错。
- Token 估算为字符数除以 4 向上取整。预算覆盖整个 Markdown（含标题和分隔符），JSON 查询元数据另计。全仓基线统计可读的 Python 源文件，跳过符号链接、嵌套仓库、隔离工作区、虚拟环境与缓存。`saving_ratio = 1 - sliced_tokens/full_repo_tokens`，基线为零时取 0；在很小的仓库中，标题与上下文开销可使压缩率为负。
- 每个本地请求独立使用 `with Storage() as db`，默认数据库为 Alloy 项目下的 `data/alloy.db`，可传入其他路径。切片通过 `save_slice/get_slice/list_slices` 存取。数据库启用 WAL 与外键；`db.transaction()` 用于需要一起提交的多表写入。

### 竞技场、Runner 与账本

| 调用入口 | 行为与返回值 |
| --- | --- |
| `Arena(db).create(repo_path, targets, title, prompt, test_cmd, models, *, category="通用", max_chars=32000, token_budget=8000)` | `test_cmd` 是 argv 数组，`models` 是两个候选名。随机分配到 `slot_a/slot_b`，返回公开轮次详情和候选数组。 |
| `db.list_runs() / db.get_run(id) / db.get_candidate(id, slot)` | 分别返回轮次摘要、含候选的详情和单个候选。揭晓前身份字段和内部备注均省略，用户文案、验收输出和展示 Diff 中匹配的身份字样也会遮盖。页面可将槽位显示为 Slot A / Slot B。 |
| `Arena(db).collect(id, slot, *, timeout=60, output_limit=65536)` | 返回公开候选快照。默认合并捕获验收输出至 64 KiB，超时结束进程组并记退出码 124，命令无法启动记 127。验收非零仍属于有效回收。两槽均已回收后轮次进入 `evaluated`。自动执行失败的处理见第 5 节。 |
| `Arena(db).decide(id, winner)` | `winner` 接受 `slot_a / slot_b / tie / discard`。原子写入两条账本记录并揭晓。选中槽位时返回 `patch_path`，平局和均放弃返回 `null`。重复相同决策可以重新导出。 |
| `Arena(db).cleanup(id)` | 删除已验证归属的临时 Worktree、分支和交接文件。返回 `cleaned`，保留采集记录、补丁和原揭晓状态。相同轮次的并发写操作会返回可重试错误。 |
| `db.ledger_summary()` | 按 `model_name, task_category` 汇总已揭晓候选。返回 `entries, first_pass_rate, win_rate, avg_duration_ms, saved_tokens, total_tokens, est_cost_usd`。胜率分母是该组全部候选记录。 |

- 存储草案的扩展字段为 `arena_runs.task_category`、`arena_candidates.first_pass_ok/retries`、`ledger_entries.saved_tokens`。人工槽位的 `duration_ms` 记录最后一次验收耗时，自动槽位的耗时口径见第 5 节，首次验收结果在重试时保留。节省量按每个候选收到的一份切片估算，取 `max(0, full_repo_tokens - sliced_tokens)`。人工交接的模型实耗与费用为 `null`。
- `Runner.dispatch(RunnerTask) -> RunnerResult` 是适配入口。任务含内部轮次、候选、切片、数据目录及回收 argv。`alloy.runners.RUNNERS` 按类型名注册三个适配器。竞技场按随机分槽后的完整配置选择适配器。人工交接文件位于 `data/handoffs/<id>/<slot>.json`，含接收模型、任务、最小上下文、目标路径、验收命令和 `collect_command / collect_argv`。
- `CodexCliRunner` 支持在指定目录调用 `exec(prompt, cwd, model=..., reasoning_effort=...)` 或 `review(cwd, prompt=..., model=..., reasoning_effort=...)`。执行模式使用 Worktree 写入沙箱，审阅模式默认检查未提交改动。自定义提示通过 stdin 传递。超时默认 300 秒，stdout 和 stderr 各默认保留 64 KiB，超时结束进程组并返回 124，无法启动返回 127。
- `OllamaHttpRunner.generate(prompt, model, stream=False)` 向回环接口请求建议，结果写入 `stdout`。流式可选 `on_chunk` 回调并通过最终记录读取用量。`prompt_eval_count` 和 `eval_count` 对应输入与输出 Token，`total_duration` 由纳秒折算为毫秒。Ollama 未报告耗时时使用本地计时。建议文本由调用方消费。
- 自动派发成功时 `RunnerResult.status` 为 `running`，等待调用方执行验收。失败时返回 `created`、退出码和固定诊断。结果含 `duration_ms`、`exit_code`、`stdout`、`stderr`、`timed_out`、`truncated`。缺失的用量和费用取 `None`。
- `python3 alloy_cli.py health` 与 HTTP 健康检查可共用 `probe_local_runners()`。探测仅读取 Codex 版本和 Ollama `/api/tags`，交接目录由 HTTP 服务按其数据目录配置。
- 补丁来自验收开始前的文件快照，相对开赛提交采集已提交、已暂存、未暂存和未跟踪的非忽略文件，支持二进制。临时索引保护候选原暂存区。原始补丁以 BLOB 保存，展示文本按 UTF-8 解码，无法解码的字节在显示时替换。完整补丁超过 16 MiB 时回收报错，避免产生无法应用的截断文件。补丁默认导出到 `data/patches/<id>/<slot>.patch`。
- 验收仅适用于可信的本地命令及仓库代码。Worktree 隔离 Git 工作目录；进程仍以当前系统用户身份运行。Git 操作设 30 秒超时，验收使用独立进程组和受限环境，CLI 的 `--test-cmd` 通过 `shlex.split` 解析，直接执行 argv。

### CLI 复现

在项目根目录执行 `python3 alloy_cli.py --help` 查看入口。`--data-dir` 是全局参数，置于子命令之前。成功的 CLI 操作将 JSON 写入标准输出，操作错误写入标准错误并返回非零。

以下片段可在同一个 zsh 会话中复现整轮验收，模型槽位按轮随机。所有生成的仓库、账本和补丁都位于打印出的临时目录。

```sh
cli="$PWD/alloy_cli.py"
demo=$(mktemp -d)
repo="$demo/repo"
echo "$demo"
git init -q "$repo"
printf 'def add(a, b):\n    return a - b\n' > "$repo/calc.py"
python3 -c 'from pathlib import Path; import sys; Path(sys.argv[1]).write_text("# 与目标无关的代码\n"*100)' "$repo/other.py"
git -C "$repo" add calc.py other.py
git -C "$repo" -c user.name=Alloy -c user.email=alloy@localhost commit -qm 演示基线
printf '保留我的草稿\n' > "$repo/scratch.txt"
alloy() { python3 "$cli" --data-dir "$demo/data" "$@"; }
alloy slice --repo "$repo" --target calc.py:add --markdown "$demo/slice.md"
alloy arena create --repo "$repo" --target calc.py:add --title 修复加法 \
  --prompt '令 add(2,3) 返回 5' --model 演示甲 --model 演示乙 --category 修复 \
  --test-cmd 'python3 -c "from calc import add; assert add(2,3)==5"' > "$demo/run.json"
rid=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["id"])' "$demo/run.json")
printf 'def add(a, b):\n    return a + b\n' > "$repo/.alloy_worktrees/$rid/slot_a/calc.py"
alloy arena collect "$rid" slot_a
alloy arena collect "$rid" slot_b
alloy arena decide "$rid" slot_a
git clone -q --local "$repo" "$demo/verify"
git -C "$demo/verify" apply --check "$demo/data/patches/$rid/slot_a.patch"
git -C "$demo/verify" apply "$demo/data/patches/$rid/slot_a.patch"
(cd "$demo/verify" && python3 -c 'from calc import add; print(add(2,3)); assert add(2,3)==5')
alloy ledger summary
alloy arena cleanup "$rid"
git -C "$repo" status --short
```

## 5. 多 Runner 异步派发与前端契约

### 创建与查询

`Arena(db).create(..., models=None, *, slot_specs=None, ...)` 接受两个 `SlotSpec` 或两个同结构字典。`models=["甲", "乙"]` 继续创建双人工交接轮次。每次创建只能选择一种输入。随机洗牌以整份配置为单位，返回数组按匿名槽位排序。

`POST /api/arena/runs` 沿用原任务字段，支持以下 JSON。浏览器从本机控制台同源发送，使用 `Content-Type: application/json`。收到 201 时两个 Worktree 和共享切片已准备好，自动任务已入队。

```json
{
  "repo_path": "/path/to/repo",
  "targets": ["calc.py:add"],
  "title": "修复加法",
  "prompt": "使 add(2, 3) 返回 5",
  "test_cmd": ["python3", "-m", "unittest"],
  "slot_specs": [
    {"runner_type": "codex_cli", "model_name": "gpt-6.2-sol", "reasoning_effort": "medium"},
    {"runner_type": "handoff_pack", "model_name": "gemini-4-carbon"}
  ]
}
```

`reasoning_effort` 可省略，接受 `minimal / low / medium / high / xhigh`。Codex 将此参数传给 CLI；人工交接包记录给执行者；Ollama 保留槽位配置，其生成请求使用模型默认推理设置。CLI 支持含冒号的模型标签，例如 `--slot-spec ollama_http:qwen3.5:9b`。

```sh
python3 alloy_cli.py arena create --repo . --target calc.py:add --title 修复加法 \
  --prompt '使 add(2, 3) 返回 5' --test-cmd 'python3 -m unittest' \
  --slot-spec codex_cli:gpt-6.2-sol:medium --slot-spec handoff_pack:gemini-4-carbon
python3 alloy_cli.py arena status "$run_id"
```

旧写法 `--model 甲 --model 乙` 与 `--models 甲 乙` 均可用。前端轮询 `GET /api/arena/runs/{id}`，以本次响应中的两个 `candidates[].status` 渲染各槽位。轮次和槽位在同一 SQLite 读快照中查询。

### 状态与按钮

| 槽位状态 | 已发生的操作 | 前端动作 |
| --- | --- | --- |
| `queued` / `executing` | 等待执行名额，或正在调用模型、采集 Diff、执行自动验收 | 显示进度，禁用该槽手动回收 |
| `awaiting_handoff` | 人工包已生成，或本地建议已经写入 Markdown | 执行人员在本槽 Worktree 完成或应用修改后点回收 |
| `evaluated` | 已采集 Diff 与验收结果 | 展示 `test_exit_code`、验收摘要和 Diff；非零退出码代表此次验收未通过 |
| `failed` | 模型退出非零、超时、取消，或执行/采集异常 | 展示 `error_message`；该槽不可选为胜者 |
| `decided` / `cleaned` | 已裁决或已清理 | 按 `revealed` 判断是否可展示身份；清理本身不会揭晓 |

轮次同时有自动和人工槽时，仍在派发的自动槽使 `run.status` 为 `running`，另一槽可独立回收。自动工作结束后，有待人工回收的槽则为 `awaiting_handoff`；其余槽均结束后，只要有执行失败就是 `failed`，全部完成验收则为 `evaluated`。这两个终态允许平局或均放弃，也可以选已验收的槽。清理期间可能读到 `cancelling`。

### 候选字段

| 字段 | 内容与可见性 |
| --- | --- |
| `execution_summary`、`error_message` | 公共状态摘要、固定中文诊断。揭晓前隐藏身份关键词；原始异常文本不会进入公共摘要。 |
| `runner_exit_code`、`test_exit_code` | 模型执行与验收分别记录，尚无结果时为 `null`。 |
| `runner_duration_ms`、`test_duration_ms` | 模型执行与最近一次验收耗时。兼容字段 `duration_ms` 优先保留 Runner 实测耗时，缺失时在验收后取验收耗时。 |
| `input_tokens`、`output_tokens`、`runner_truncated` | 透传适配器实际报告的用量，未知为 `null`。布尔标记说明 Runner 是否截断了输出，尤其适用于人工审阅建议。 |
| `artifact_path`、`pack_path` | Ollama 建议位于 `data/outputs/<run_id>/<slot>.md`，缺失为 `null`。HTTP 的 `pack_path` 继续指向人工交接 JSON。建议文件供执行者查看与应用，服务不会把建议写入候选源码。 |
| `model_name`、`runner_type`、`reasoning_effort`、`runner_stdout`、`runner_stderr`、`notes` | 揭晓前从候选对象中省略；揭晓后可读取配置和适配器保留的原始执行报告。 |

### 生命周期与恢复

- 每个数据目录使用同一个 `alloy.db` 和后台执行器租约。CLI 与 HTTP 提交的轮次共享两个线程名额。后台进程独立于发起创建的 CLI，队列排空后退出。持久状态更新使用线程自己的 SQLite 连接和短事务。
- `Arena.cancel(id)` 取消单轮自动任务并保留 Worktree。`Arena.cleanup(id)` 先发出停止请求，等待槽位释放后再删除受控 Worktree 和临时分支。取消会中断正在执行的子进程组或阻塞的本地 HTTP 读取。等待释放超时时可重复清理。
- HTTP 服务优雅关闭时取消本服务创建且仍在执行的轮次。独立调度进程收到 SIGINT/SIGTERM 时停止领新任务并终止活动任务。如果调度进程异常中断，重新查询活跃轮次状态或提交新任务会唤醒执行器。遗留的 `executing` 槽位记为中断失败，避免重复执行可能已计费的调用；已入队且未领取的任务继续派发。
- 打开已有数据库时在初始化锁内检查实际列名，用事务性 `ALTER TABLE ADD COLUMN` 补齐缺失字段。旧补丁、账本、主键和外键保留。

## 6. v0.2 第一阶段流水线契约

### 声明与执行

`alloy.pipeline_models.template()` 返回可直接序列化、修改和再次校验的内置定义。下面的命令导出默认配置；省略 `--definition` 时使用同一模板。

```sh
python3 -c 'import json; from alloy.pipeline_models import template; print(json.dumps(template(), ensure_ascii=False, indent=2))' > /tmp/alloy-pipeline.json
python3 alloy_cli.py run create --repo . --target alloy/models.py:SliceRequest \
  --prompt '为切片请求补充参数校验' --test-cmd 'python3 -m unittest discover -s tests -v' \
  --definition /tmp/alloy-pipeline.json
python3 alloy_cli.py run status "$run_id"
python3 alloy_cli.py run status "$run_id" --step 2
python3 alloy_cli.py run resume "$run_id" --step 2
python3 alloy_cli.py run cancel "$run_id"
python3 alloy_cli.py run cleanup "$run_id"
```

定义顶层字段为 `entry, budget, nodes, edges`。节点 ID 唯一；每条边包含 `from, on, to`，`completed` 为保留的完成出口。引擎按实际结果选择一条边，每条流水线同时最多执行一个节点。不同流水线与竞技场共享每个数据目录的两个执行名额。

| 节点 kind | 结果与行为 |
| --- | --- |
| `slice` | 在开赛提交创建的 Worktree 中切片，成功走 `success`。 |
| `implement` / `fix` | 内置配置要求本机模型返回含 `patch` 的 JSON。先用 Git 检查补丁，再应用到本流水线工作区；修复提示包含原切片、当前 Diff 和最近失败摘要。 |
| `test` | 直接执行用户提供的 argv。退出 0 走 `success`，验收失败走 `failure`。分别保留 stdout/stderr 尾部，优先保留诊断；回喂最多 2048 字符。超时直接熔断。 |
| `review` | 本地模型只接收切片与 Diff，返回 `{"blocking":false,"comments":"审查意见"}`。阻断走 `blocked`，其他有效结论走 `success`。格式错误或截断均停止。 |

所有节点支持独立 `timeout`（秒）。模型节点还支持 `runner_type, model_name, reasoning_effort, max_output_tokens, usd_per_million_tokens`。本地验收与切片节点拒绝模型参数。模型的推理强度取决于选定后端的支持情况。

默认路径为 `slice → implement → test → review → completed`。测试失败可回到 `fix → test`，默认最多两次；审查阻断可回到同一修复路径，默认一次。自定义定义移除对应失败出口即可在该结果处直接失败。存在回路时，必须在从测试失败或审查阻断到修复节点的边上声明整数 `max_retries`；审查回退最多一次。移除这些边后的图须通过拓扑排序。解析器还检查可达性、成功出口、重复条件、回退目的地及参数白名单。

### 预算与恢复

| 配置项 | 内置值 | 执行语义 |
| --- | ---: | --- |
| `max_total_steps` | 16 | 领取时记账；失败、人工交接及中断尝试均占一个序号。 |
| `max_retries_per_stage` | 3 | 按节点跨边累计，并同时检查当前回退边上限。手动重放中断节点也消耗其重试额度。 |
| `max_wall_seconds` | 900 | 从创建计时，包含排队、执行和人工等待。执行中的节点还受单节点超时约束，先到期的限制生效。 |
| `max_total_tokens` | 32000 | 每次生成前，在事务内预留本次完整上下文与最大生成量；完成后按输入和输出实测数结算。失败、计量缺失或中断时保守保留已预留额度。 |
| `max_est_cost_usd` | 0 | 按节点配置的每百万 Token 估算单价计算，单次费用向上取整到微美元。零费用预算允许执行配置为零单价的本地节点。 |

以上字段在 JSON 声明中全部必填。达到上限仍可记录刚完成节点的结果，后续节点会熔断。预算或重试用尽记作 `halted_budget`，超时记作 `halted_timeout`。执行器的取消信号作用于子进程组和阻塞中的本地 HTTP 读取。无活动调度器时，暂停节点的过期状态在下一次查询或恢复时落库。

内置模型为本机 `qwen3.5:9b`。生成前检查本地权重信息并拒绝远程转发模型；请求设置 `num_ctx` 和 `num_predict`。上下文预留包含提示的 UTF-8 字节数、模板余量及生成空间，单次上下文最多 32768。费用为配置费率下的估算。v0.1 的 Codex CLI 适配器能限制进程时间和输出字节，但缺少可强制执行的调用级 Token 总量上限；在该流水线声明 `codex_cli` 会在启动进程前触发 `halted_budget`。[Ollama 官方 API 定义](https://github.com/ollama/ollama/blob/main/docs/openapi.yaml)

`handoff_pack` 将上下文、任务、Worktree 路径和验收 argv 写入 `data/pipelines/<id>/<seq>.json`，进入 `awaiting_handoff`。引擎预算覆盖其自动发起的推理；桌面 Agent 自行发起的调用由桌面端计量。恢复人工审查时传入 `--review-result '{"blocking":false,"comments":"已检查"}'`；审查前后 Diff 必须一致。建议同时传 `--step` 校验待确认的节点序号。

每一步的结果、路由、重试计数与下一游标在同一事务提交。已完成节点不会被自动重放。调度器重启时把遗留的运行中节点标为 `interrupted`，保留额度和工作区；用户检查现状后调用 `resume` 才重新领取该节点。外部进程或用户在强制中断前已经产生的文件改动会保留。清理先取消活动任务并等待执行租约，再核对 Git 归属后删除本轮 Worktree 和临时分支。清理保留审计记录及终态。

### Carbon 服务与面板

本阶段提供 Python 服务入口；HTTP 路由由后续 Carbon 分支映射。每次请求独立打开 `Storage`，通过 `Pipeline(db)` 调用下表方法。

| Python 方法 | 面板用途 |
| --- | --- |
| `create(repo, targets, task, test_cmd, definition=None)` | 异步创建；返回记录 ID、固定基准提交和 `.alloy_worktrees/pipe_<id>` 路径。 |
| `status(id)` | 获取一致读快照。用 `definition.nodes/edges` 画图，用 `current_node` 定位游标，用 `steps[].seq` 区分同一节点的不同尝试。 |
| `status(id, step=seq)` | 额外返回该步的 `step_diff`。普通轮询只含 `diff_stat/diff_bytes`，二进制补丁按原始字节存库。 |
| `resume(id, review=None, expected_step=None)` | 完成人工交接、重试中断节点，或恢复初始化中断。过期、已终止或序号过时的确认不能推进节点。 |
| `cancel(id)` / `cleanup(id)` | 前者停止单条流水线并保留改动，后者移除其受控工作区并设置 `cleaned=true`。 |

轮次字段包括 `id, status, reason, created_at, deadline, base_commit, worktree_path, current_node, step_count, total_tokens, cost_micros, est_cost_usd, retries, cleaned`。存储状态依次使用 `initializing, queued, running`，交接使用 `awaiting_handoff`，崩溃恢复使用 `interrupted`；终态为 `completed, failed, cancelled, halted_budget, halted_timeout`。

`pipeline_steps` 的主键为 `(run_id, seq)`。步骤提供 `node_id, status, started_at, duration_ms, input_summary, exit_code, input_tokens, output_tokens, charged_tokens, cost_micros, outcome, output, review_comments, diff_stat, diff_bytes, artifact_path`。`input_summary` 为包含目标、任务摘要、切片长度和反馈摘录的 JSON 文本。`charged_tokens` 是预算占用，可能包含中断调用的预留；实测用量缺失时返回 `null`。

## 7. v0.2 第二阶段契约：跨会话记忆、多语言切片与胜者补丁安全应用

### 7.1 跨会话项目记忆压缩器（`alloy/memory.py` + `alloy/storage.py`）

SQLite 在初始化文件锁与显式事务内无损迁移新增第 7 张表 `project_facts`（v0.1 四表与 v0.2 第一阶段六表库自动升级，不修改旧表结构或外键）：

- **表字段**：`id, repo_path, category, key, summary, source_ref, confidence, updated_at, active`
- **分类枚举**：`architecture | contract | pitfall | decision`
- **去重与幂等**：`UNIQUE(repo_path, key)`，重复提炼同一事实键时覆盖更新 `category, summary, source_ref, confidence, updated_at, active` 并保持既有 `id`。
- **安全防泄漏红线**：所有写入与提炼链路均经过 `sanitize_fact_text()`：
  - 拦截/脱敏私钥块、常见 Token 前缀（`sk-*`/`ghp_*`/`AKIA*`/`AIza*`/`Bearer ...`/JWT）、凭据赋值（`API_KEY=...` 等）、带凭据 URL 以及当前进程敏感环境变量值；
  - 将仓库内绝对路径归一化为相对路径，拦截仓库外绝对隐私路径（如 `/Users/...`、`~/.ssh/`、`~/.gemini/USER_CONTEXT.md`）替换为 `[已脱敏路径]`；
  - 纯敏感键值片段或含密钥的 `key` 直接拦截不落库。

供 Carbon 映射 HTTP API 的 Python 服务入口（每次请求独立 `with Storage() as db`，实例化 `MemoryStore(db)`）：

| Python 方法 | 行为与返回值 |
| --- | --- |
| `MemoryStore(db).extract(repo_path, *, commit=None, from_run=None, from_pipeline=None, diff_text=None, use_ollama=False, ollama_model="qwen3.5:9b")` | 默认零外部模型规则提炼；`from_run` 仅允许已揭晓且存在胜者的轮次，`from_pipeline` 仅允许 `completed` 流水线。`use_ollama=True` 时先脱敏再调用本机有界 `OllamaHttpRunner.generate_bounded`，不可用时自动回退规则结果并写入 `warnings`。返回 `{repo_path, source_ref, extracted_count, facts, redacted_count, skipped_sensitive, ollama_used, warnings}`。 |
| `MemoryStore(db).save_fact(repo_path, category, key, summary, source_ref="manual", *, confidence=0.85)` | 经脱敏与防泄漏校验后手动写入/更新单条项目事实，返回事实字典。 |
| `MemoryStore(db).list(repo_path, *, category=None, include_inactive=False)` | 按 `updated_at DESC` 返回仓库项目事实列表（默认仅 `active=true`）。 |
| `MemoryStore(db).export(repo_path, *, max_facts=50)` | 按四类分组导出精简 Markdown，返回 `{repo_path, count, markdown}`。 |
| `MemoryStore(db).prune(fact_id, *, hard=False)` | 默认软停用（`active=false`），返回更新后的事实记录。 |

### 7.2 多语言轻量符号切片与记忆注入（`alloy/lang_slicers.py` + `alloy/slicer.py`）

- **支持语言与零回归**：
  - `.py` 继续走原有 Python `ast` 精确解析路径，纯 `.py` 目标的全仓基线统计与切片行为 100% 保持不变；
  - 新增支持 JS/TS（`.js/.jsx/.ts/.tsx/.mjs`）、Swift（`.swift`）、C/C++（`.c/.cc/.cpp/.h/.hpp`），目标限定符兼容 `.` 与 C++ `::`（如 `src/vec2.hpp:geo::math::Vec2::lengthSq`）。
- **核心处理**：先执行保行号、保偏移词法掩码（剥离单/多行注释、Swift 嵌套块注释、普通/原始字符串、JS 模板字面量含嵌套 `${...}` 插值与正则字面量、C++ `R"delim(...)delim"`），再用花括号层级平衡定位起止行，提取同仓下游符号签名、上游调用点（±5 行）与关联测试签名，统一复用双预算优先级截断与 `saving_ratio` 计算。
- **项目记忆头部注入**：
  - `SliceRequest` 与 `build_slice(request, *, include_memory=None, storage=None, db_path=None)` 新增可选 `include_memory: bool = False`；
  - 开启后按目标路径、文件名与符号关键词匹配最多 8 条活跃 `project_facts`，以 `Section(kind="memory", source="项目记忆", ...)` 置于切片头部，并统一计入 `max_chars` / `token_budget` 预算。
- **多语言轻量切片已知边界限制**：
  - 属于无外部编译器/Tree-sitter 的词法 + 花括号平衡引擎，不做完整类型推断、模板实例化或宏展开；
  - C/C++ 中依赖预处理宏生成函数头/花括号（如复杂 `#ifdef` 不对称分支）或复杂运算符重载签名时可能退化为整文件切片；
  - JS/TS 中未写显式声明的动态对象属性挂载、CommonJS 复杂解构重导出、或极少数与除法歧义的正则字面量可能漏检依赖或调用点；
  - 同名短符号在无显式 `import`/`#include` 关系时按保守策略减少误报，可能省略部分隐式跨文件调用点；
  - 未闭合花括号的损坏源码按尽力模式并附告警，不保证精确符号定位。

### 7.3 胜者补丁安全预检与三方应用（`alloy/worktree.py` + `alloy/arena.py`）

| Python 方法 | 行为与返回值 |
| --- | --- |
| `preview_apply_patch(repo_path, patch_bytes)` | 静态拦截越界路径与符号链接补丁（mode `120000`）；强制检查主工作区是否干净（忽略未跟踪 `.alloy_worktrees/`），脏工作区直接拒绝并返回中文诊断；主工作区干净时基于临时 `GIT_INDEX_FILE` 副本执行 `git apply --check --3way`（零修改工作区与原索引），结合退出码与 `with conflicts` 输出返回 `{repo_path, clean_worktree, applicable, dirty_files, files, conflicts, diagnostic, message}`。 |
| `Arena(db).apply_winner_patch(run_id, *, dry_run=True)` | 仅允许 `revealed=true` 且 `winner_slot in ('slot_a','slot_b')` 的轮次调用；默认 `dry_run=True` 仅返回预检结果（附加 `run_id, winner_slot, dry_run, applied, patch_path`）；`dry_run=False` 时拒绝脏工作区或冲突并抛错，干净通过时执行 `git apply --3way`，若执行期异常或产生未合并项则精准恢复索引与受影响文件（绝不执行 `git reset --hard`）。 |
| `safe_child_path(base, *parts, label=...)` | 逐级校验 `patches/`、`outputs/`、`handoffs/` 的目录与最终文件本身均非符号链接且严格位于受控目录内。 |

### 7.4 v0.2 第二阶段新增 CLI 入口

```sh
python3 alloy_cli.py slice --repo . --target alloy/slicer.py:build_slice --with-memory
python3 alloy_cli.py memory extract --repo . --commit HEAD
python3 alloy_cli.py memory extract --repo . --from-run "$run_id"
python3 alloy_cli.py memory extract --repo . --from-pipeline "$pipe_id"
python3 alloy_cli.py memory list --repo . [--category architecture|contract|pitfall|decision] [--all]
python3 alloy_cli.py memory export --repo . [--output /tmp/memory.md]
python3 alloy_cli.py memory prune "$fact_id"
python3 alloy_cli.py arena apply "$run_id" --dry-run
python3 alloy_cli.py arena apply "$run_id" --confirm
```

### 7.5 v0.2 HTTP API 扩展契约（`alloy/server.py`）

全量 `/api/*` 端点统一强制校验回环 `Host` 头、非 `GET`/`HEAD` 写操作（含 `POST`、`DELETE`）同源 `Origin` / `Sec-Fetch-Site` 防 CSRF，以及 1 MiB 请求体上限：

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/repo/inspect?repo=...` | 返回仓库分支、HEAD 及多语言符号树（`Py` / `JS` / `TS` / `Swift` / `C++`）与 `language_counts`。 |
| `POST /api/slice` | 支持 `include_memory: bool` 与多语言目标切片，返回 `memory_hits` 及每文件语言徽章。 |
| `POST /api/arena/runs/{id}/apply` | 胜者补丁预检与三方应用，默认 `dry_run: true`（零修改预检），显式传 `dry_run: false` 执行 `git apply --3way`。 |
| `GET /api/pipelines/template` | 返回默认五阶段条件 DAG 模板与五重硬预算基线。 |
| `GET /api/pipelines` / `POST /api/pipelines` | 查询流水线列表或创建异步 DAG 流水线（`201 Created`）。 |
| `GET /api/pipelines/{id}[?step=<seq>]` | 查询流水线状态、五项预算消耗、步骤列表及可选单步 `step_diff`。 |
| `POST /api/pipelines/{id}/resume` | 恢复 `awaiting_handoff` / `interrupted` 流水线，支持 `step` 乐观校验与人工审查 `review_result: {blocking, comments}`。 |
| `POST /api/pipelines/{id}/cancel` / `cleanup` | 单线安全取消或回收隔离 `.alloy_worktrees/pipe_<id>` 工作区。 |
| `GET /api/memory?repo=...` / `POST /api/memory` | 按分类查询活跃记忆与 Markdown 导出，或手动写入经脱敏与防注入校验的事实。 |
| `POST /api/memory/extract` | 从 `commit`、`from_run`（已揭晓胜者）或 `from_pipeline`（已完成流水线）一键提炼去重入库。 |
| `DELETE /api/memory/{fact_id}` | 停用或移除指定过期记忆条目。 |

## 8. v0.3 第一阶段契约：本机 `bge-m3` 语义混合检索与基础路由统计

### 8.1 本机 Ollama 嵌入客户端（`alloy/runners/ollama_http.py`）

- `OllamaHttpRunner.embed(texts: list[str], model: str = "bge-m3:latest", *, timeout: float = 15.0) -> list[list[float]] | None`
- **回环与安全约束**：仅访问 `http://127.0.0.1:11434/api/embed`，禁用代理与重定向；遇到 HTTP `404` 自动兼容回退 `/api/embeddings` 逐条获取。单批上限 `EMBED_BATCH_SIZE = 16`，单条输入截断至 `EMBED_MAX_TEXT_CHARS = 2000`（适配无风扇 16GB Apple Silicon）。
- **无损降级**：离线、超时、模型未安装、响应异常或维度不一致时绝不抛出未捕获异常，将可读中文诊断写入 `runner.last_embed_error` 并返回 `None`。

### 8.2 SQLite 增量向量缓存与 RRF 混合检索核（`alloy/storage.py` + `alloy/embeddings.py`）

SQLite 在初始化文件锁与显式事务内平滑迁移新增第 8 张表 `embedding_cache`（v0.1 四表旧库可无损升级至八表并保留历史数据与外键）：

- **表结构**：`embedding_cache(content_hash TEXT, model_name TEXT, dim INTEGER, vector_blob BLOB, updated_at TEXT, PRIMARY KEY(content_hash, model_name))`
- **编码与计算**：纯 Python 标准库（零 `numpy`）。文本经 `sanitize_for_embedding()` 脱敏密钥、环境变量值与 `~/.gemini/USER_CONTEXT.md` 等隐私路径后计算 SHA-256；向量 L2 归一化后以小端 `array('f')` 写入 `vector_blob`，余弦相似度以 `sum(map(operator.mul, a, b))` 毫秒级点积求解。全命中缓存时零 HTTP 请求。
- **RRF 混合排序器（`hybrid_rank`）**：融合词法排名与语义余弦排名（默认常数 $k = 60$，语义阈值 $0.25$），每条命中项返回 `{id, match_mode, lexical_score, semantic_score, rrf_score}`，并附带汇总 `meta()`：`{match_mode, model, cache_hits, cache_misses, fallback_reason}`（`match_mode` 取值 `hybrid` / `lexical_fallback` / `lexical`）。

### 8.3 跨会话记忆与跨文件语义切片扩展（`alloy/memory.py` + `alloy/slicer.py`）

| Python 方法 / 数据字段 | 契约说明（供 Carbon HTTP 层直接映射） |
| --- | --- |
| `MemoryStore(db).list(repo_path, *, category=None, include_inactive=False, query=None, use_semantic=False, limit=50)` | 传入 `query` 时按词法或 RRF 混合检索返回匹配事实列表，每条附带 `match_mode, lexical_score, semantic_score, rrf_score`。 |
| `MemoryStore(db).search(repo_path, query, *, category=None, limit=8, use_semantic=False)` | 返回 `{repo_path, query, count, facts, retrieval_meta}`。 |
| `SliceRequest(..., semantic_assist=False, query_hint="")` 与 `build_slice(request, *, include_memory=None, semantic_assist=None, query_hint=None, storage=None, ...)` | 开启 `semantic_assist=True` 时对同仓非直接依赖的函数/类签名做增量向量缓存与 RRF 检索，最多补充 5 条 `Section(kind="semantic", source="<path>:<scope>", ...)`（严格受同一 `max_chars`/`token_budget` 截断）；若同时开启 `include_memory=True`，项目记忆召回同步启用混合检索。 |
| `SlicePack.retrieval_meta` | 字典字段：`{mode, model, cache_hits, cache_misses, semantic_added, memory_hits, memory_mode, fallback_reason}`。 |

### 8.4 基础路由统计汇总与一键启动（`alloy/storage.py` + `alloy_cli.py` + `start.command`）

- `Storage.route_stats(task_category: str | None = None) -> list[dict]`：仅统计已揭晓轮次（`arena_runs.revealed = 1`），按 `(task_category, runner_type, model_name)` 聚合返回：
  `{task_category, runner_type, model_name, sample_count, first_pass_rate, win_rate, avg_duration_ms, avg_tokens, confidence_tier}`
- `confidence_tier` 规则：`sample_count < 3` → `insufficient`；`3 <= sample_count <= 9` → `preliminary`；`sample_count >= 10` → `reliable`。
- 新增 CLI 与一键启动：
  ```sh
  python3 alloy_cli.py slice --repo . --target alloy/slicer.py:build_slice --semantic --query-hint "跨会话记忆与向量缓存"
  python3 alloy_cli.py memory list --repo . --query "鉴权" --semantic
  python3 alloy_cli.py ledger stats [--category 修复]
  ./start.command   # 仅监听 127.0.0.1:8788，自动探测端口并在浏览器打开控制台
  ```

### 8.5 v0.3 HTTP API 与 Apple HIG 双主题控制台契约（`alloy/server.py` + `web/`）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/health` | 版本 `1.0.0`；新增 `semantic_search: {ready, model, endpoint, detail, cache}` 实时反馈本机 `bge-m3:latest` 就绪状态与 SQLite 向量缓存统计。 |
| `POST /api/slice` | 新增布尔字段 `semantic_assist` 与有界文本 `query_hint`（≤ 1000 字符），返回标准化 `retrieval_meta: {mode, model, cache_hits, cache_misses, semantic_added, memory_hits, memory_mode, fallback_reason}`。 |
| `GET /api/memory` | 新增查询参数 `query`（≤ 1000 字符）与 `semantic=1`，支持 RRF 混合语义检索并返回 `retrieval_meta` 及每条事实的 `match_mode / semantic_score / rrf_score`。 |
| `GET /api/ledger/stats[?category=...]` | 映射 `Storage.route_stats()`，返回各路由 `confidence_tier`（`insufficient` / `preliminary` / `reliable`）及三档统计汇总。 |
| `web/` 双主题架构 | 默认采用 iOS / iPadOS 浅色毛玻璃（`:root`，`#EEF1F7` 画布 + `rgba(255,255,255,0.88)` 毛玻璃卡片），支持 `html[data-theme="dark"]` 深空磨砂与系统跟随，`localStorage` 首屏零闪烁恢复；代码高亮、Unified Diff、DAG SVG 与账本图表全量由双主题 CSS 自定义变量驱动。 |

## 9. v1.0 自适应模型与推理强度路由

### 9.1 观测范围与评分

`ModelRouter(db).recommend(task_category=None, *, bias="balanced", available_runners=None)` 用一条只读 SQL 获取一致的已揭晓账本快照。轮次必须满足 `revealed=1`。用 `(run_id, candidate_id)` 关联到真实槽位，按 `(runner_type, model_name, reasoning_effort)` 推荐。旧记录的空强度表示运行器默认值。类别空缺时统计全部任务，指定类别时保留同模型跨类别的历史作为先验。

每个候选每轮贡献一个观测。胜、平、负、丢弃的奖励分别为 **1、0.5、0、0**，丢弃按一次完整失败计入分母。令当前格子有 `n` 条、奖励和为 `s`。同运行器同模型的其他记录划为两个互斥集合，同强度其他类别有 `h` 条、奖励和为 `u`，其余强度所有类别有 `g` 条、奖励和为 `v`。

```text
a = 8 / (8 + h)                  b = 4 / (4 + g)
P = (4 + s + a·u + b·v) / (8 + n + a·h + b·g)
p = s / n                        z = 1.96
L = (p + z²/(2n) − z·√((p(1−p) + z²/(4n))/n)) / (1 + z²/n)
Q = 0.8·P + 0.2·L
```

`P` 是采用折扣历史计数的 Beta 后验均值。对称基础先验为 Beta(4,4)，两个历史层分别最多贡献 8 和 4 个等效观测。一次通过率 `F` 用同一公式，以首次通过标记替换胜负奖励。Wilson 下界 `L` 只用当前格子的观测，空格子取 0。平局采用半分奖励，Wilson 值在此用于保守排序；历史配对、任务难度和人工选择都会影响结果，界面应以样本数说明证据强弱。仅有一胜且没有其他历史时，`P=5/9`。

延迟、Token 和估算美元费用分别使用锚点 **10000 ms、2000 token、0.02 USD**。一项指标有 `m` 个实测值、均值为 `x`、锚点为 `k` 时，效率为 `(3·prior + m/(1+x/k))/(3+m)`。未知值不进入均值；缺失时效率取先验，默认先验为 0.5，本机 Ollama 的费用先验为 1。账本中未知时长的占位 0 不参与延迟统计。零费用和零 Token 属于有效测量。令 `D` 为延迟效率，`R` 为 Token 效率与费用效率的算术平均。

| bias | Q 胜率 | F 首次通过 | D 延迟 | R 资源 |
| --- | ---: | ---: | ---: | ---: |
| balanced | 0.38 | 0.24 | 0.20 | 0.18 |
| quality | 0.65 | 0.31 | 0.02 | 0.02 |
| speed | 0.04 | 0.03 | 0.92 | 0.01 |
| low_cost | 0.04 | 0.03 | 0.01 | 0.92 |

主力取四项加权和 `score` 最大者。同分优先当前样本数，再按运行器、模型名和强度字典序。令 `N` 为当前任务范围内所有可用候选样本数之和。挑战者从其余候选中取 `score + sqrt(2·ln(2+N)/(1+n))` 最大者。该 UCB 式探索奖励只用于选择下一轮对手。置信分档沿用第 8 节的计数阈值 3 与 10；主力或挑战者少于 3 条，或没有可用候选时，提示探索。

### 9.2 可用性、降级与只读 CLI

默认探测只读 Codex 版本和本机 Ollama 模型目录。Codex 目录提供初始候选，已揭晓的自定义 Codex 模型也可参与。Ollama 候选须在已安装目录中；优先使用模型能力信息，能力缺失时过滤常见嵌入模型名。人工交接从已揭晓账本取名，冷启动提供项目示例配置 `gemini-4-carbon`，实际桌面模型由操作者确认。

调用方可注入 `available_runners` 探测快照，如 `{"ollama_http":{"available":true,"models":["qwen3.5:9b"]},"handoff_pack":{"available":false}}`。缺省后端在显式快照中视为不可用。也接受可用后端名称集合或布尔映射，这两种形式用历史候选；提供 Ollama 的空 `models` 列表则表示没有已安装模型。未提供快照时，自动后端离线可回退到人工交接；显式空快照返回空推荐。

```sh
python3 alloy_cli.py ledger recommend --category 修复 --bias quality
```

CLI 对已有数据库使用 SQLite 只读连接，缺少数据库时直接生成冷启动结果。本查询不创建轮次、不启动测试、不调用推理。

### 9.3 Carbon 的 HTTP 挂载契约

建议将 `GET /api/ledger/recommend?category=修复&bias=quality` 映射到上述 Python 方法。HTTP 挂载由 Carbon 负责。缺省偏好为 `balanced`；无候选仍应返回 200，非法偏好映射为 400。每个请求使用独立数据库连接，可复用已取得的探测快照。

| JSON 字段 | 类型和含义 |
| --- | --- |
| `task_category`, `bias` | 请求范围（字符串或 null）和实际偏好 |
| `recommended`, `challenger` | 完整候选对象或 null；最多一个候选时挑战者为空 |
| `candidates`, `exploration_recommended`, `rationale` | 全部可用候选按主力分降序、探索提示布尔值、中文说明 |
| `runner_type`, `model_name`, `reasoning_effort` | 可复制为 Arena 的一个 `slot_specs` 元素。保留空强度 null |
| `score`, `win_rate`, `wilson_win_low`, `first_pass_rate` | 综合分、平滑奖励胜率、当前格子 Wilson 下界、平滑首次通过率，均在 [0,1] |
| `ucb_bonus`, `latency_efficiency`, `resource_efficiency` | 探索加分（可超过 1）、用于评分的延迟和资源效率 |
| `avg_duration_ms`, `avg_tokens`, `avg_est_cost_usd` | 当前格子的实测算术均值，无有效测量为 null |
| `duration_samples`, `token_samples`, `cost_samples` | 上述各项均值的有效观测数 |
| `sample_count`, `global_model_count`, `confidence_tier` | 当前格子数、同运行器同模型全部强度与类别的记录数、计数分档 `insufficient / preliminary / reliable` |

卡片可直接显示主力、挑战者及各自样本数；无观测的均值显示“暂无实测”。发起盲评时仅发送两个候选的运行器、模型名和推理强度，由 Arena 再次洗牌分配匿名槽位。
