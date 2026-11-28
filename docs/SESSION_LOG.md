# Alloy 会话变更日志（SESSION_LOG.md）

## 2026-11-27 — 项目初始化（v0.0）
- **任务目标**：正式立项「跨模型 Agent 编排、盲评与省 Token 调度中枢」，定名 **Alloy**，建立项目骨架、架构契约与双模型起步提示词。
- **实际修改**：
  - 创建项目目录 `~/Projects/alloy`（原初始化于 `.gemini/antigravity/scratch/alloy`，已迁移至常规项目目录）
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

## 2026-11-28 — 多 Runner 异步派发与自动验收（feat/auto-dispatch）

- 从合龙后的 main（6359a7c）创建功能分支。槽位配置、异步状态、执行用量、建议文件与盲评查询已接入 Python、CLI 和 HTTP 入口。Carbon 的创建表单仍沿用原来的交接模型列表。
- 两个独立 CLI 创建的双自动轮次通过本地替身可执行文件验证了后台续跑、两槽并行、跨轮限流、自动验收、揭晓及清理。另用本机临时 HTTP 服务验证了读取响应头期间可以取消。模型生成均由测试替身提供，未调用真实付费模型。
- 并发首次切换 WAL 的压力检查发现 SQLite 可能返回 database is locked。串行化建库/迁移后重新运行，20 个全新临时数据库均通过六路同时打开；该场景已加入回归测试。
- 以下为最终全量测试标准输出与标准错误的合并原文。

```text
$ python3 -m unittest discover -s tests -v
test_blind_collect_retry_decide_patch_cleanup_and_ledger (test_arena.ArenaTests.test_blind_collect_retry_decide_patch_cleanup_and_ledger) ... ok
test_blind_run_metadata_matching_candidate_names (test_arena.ArenaTests.test_blind_run_metadata_matching_candidate_names) ... ok
test_cli_slice_markdown_and_storage (test_arena.ArenaTests.test_cli_slice_markdown_and_storage) ... ok
test_early_decision_fails_cleanup_does_not_reveal (test_arena.ArenaTests.test_early_decision_fails_cleanup_does_not_reveal) ... ok
test_run_lock_keeps_concurrent_cleanup_out (test_arena.ArenaTests.test_run_lock_keeps_concurrent_cleanup_out) ... ok
test_setup_failure_rolls_back_worktrees (test_arena.ArenaTests.test_setup_failure_rolls_back_worktrees) ... ok
test_tie_and_discard_and_freeform_identity_redaction (test_arena.ArenaTests.test_tie_and_discard_and_freeform_identity_redaction) ... ok
test_cancel_blocking_local_http_request (test_dispatcher.DispatchTests.test_cancel_blocking_local_http_request) ... ok
test_cli_models_alias_and_status (test_dispatcher.DispatchTests.test_cli_models_alias_and_status) ... ok
test_concurrent_first_open_migrates_in_wal (test_dispatcher.DispatchTests.test_concurrent_first_open_migrates_in_wal) ... ok
test_detached_cli_pool_is_shared_across_rounds (test_dispatcher.DispatchTests.test_detached_cli_pool_is_shared_across_rounds) ... ok
test_failure_and_timeout_do_not_leak_or_block_reveal (test_dispatcher.DispatchTests.test_failure_and_timeout_do_not_leak_or_block_reveal) ... ok
test_legacy_database_migrates_without_losing_patch (test_dispatcher.DispatchTests.test_legacy_database_migrates_without_losing_patch) ... ok
test_mixed_manual_collect_during_execution_and_cleanup (test_dispatcher.DispatchTests.test_mixed_manual_collect_during_execution_and_cleanup) ... ok
test_ollama_artifact_and_metrics_survive_manual_collection (test_dispatcher.DispatchTests.test_ollama_artifact_and_metrics_survive_manual_collection) ... ok
test_recovery_never_redispatches_previously_claimed_slot (test_dispatcher.DispatchTests.test_recovery_never_redispatches_previously_claimed_slot) ... ok
test_rejected_specs_and_tagged_model (test_dispatcher.DispatchTests.test_rejected_specs_and_tagged_model) ... ok
test_second_executor_cannot_recover_a_live_claim (test_dispatcher.DispatchTests.test_second_executor_cannot_recover_a_live_claim) ... ok
test_stop_worker_cancels_inflight_tasks (test_dispatcher.DispatchTests.test_stop_worker_cancels_inflight_tasks) ... ok
test_suggestion_rejects_redirected_output_directory (test_dispatcher.DispatchTests.test_suggestion_rejects_redirected_output_directory) ... ok
test_two_codex_slots_overlap_and_collect_once (test_dispatcher.DispatchTests.test_two_codex_slots_overlap_and_collect_once) ... ok
test_exec_dispatch_uses_worktree_model_and_stdin (test_runners.CodexTests.test_exec_dispatch_uses_worktree_model_and_stdin) ... ok
test_exec_reports_timeout_and_nonzero_exit (test_runners.CodexTests.test_exec_reports_timeout_and_nonzero_exit) ... ok
test_missing_codex_skips_process (test_runners.CodexTests.test_missing_codex_skips_process) ... ok
test_probe_mac_app_fallback_runs_version_with_limits (test_runners.CodexTests.test_probe_mac_app_fallback_runs_version_with_limits) ... ok
test_review_defaults_to_uncommitted_and_supports_custom_stdin (test_runners.CodexTests.test_review_defaults_to_uncommitted_and_supports_custom_stdin) ... ok
test_spawn_error_uses_fixed_diagnostic (test_runners.CodexTests.test_spawn_error_uses_fixed_diagnostic) ... ok
test_unusable_executable_is_reported_as_unavailable (test_runners.CodexTests.test_unusable_executable_is_reported_as_unavailable) ... ok
test_generate_dispatch_uses_model_prompt_and_reports_usage (test_runners.OllamaTests.test_generate_dispatch_uses_model_prompt_and_reports_usage) ... ok
test_http_error_closes_body_and_keeps_raw_error_private (test_runners.OllamaTests.test_http_error_closes_body_and_keeps_raw_error_private) ... ok
test_offline_probe_and_generate_return_sanitized_diagnostics (test_runners.OllamaTests.test_offline_probe_and_generate_return_sanitized_diagnostics) ... ok
test_ollama_timeout_is_reported (test_runners.OllamaTests.test_ollama_timeout_is_reported) ... ok
test_probe_lists_models_and_preserves_health_fields (test_runners.OllamaTests.test_probe_lists_models_and_preserves_health_fields) ... ok
test_stream_reads_chunks_and_final_metrics (test_runners.OllamaTests.test_stream_reads_chunks_and_final_metrics) ... ok
test_truncated_stream_or_protocol_error_is_a_failure (test_runners.OllamaTests.test_truncated_stream_or_protocol_error_is_a_failure) ... ok
test_stdin_and_each_output_limit (test_runners.ProcessInputTests.test_stdin_and_each_output_limit) ... ok
test_timeout_kills_group_and_keeps_partial_output (test_runners.ProcessInputTests.test_timeout_kills_group_and_keeps_partial_output) ... ok
test_cli_health_is_read_only (test_runners.RegistryTests.test_cli_health_is_read_only) ... ok
test_registry_exposes_all_runner_types_and_probes_automated_backends (test_runners.RegistryTests.test_registry_exposes_all_runner_types_and_probes_automated_backends) ... ok
test_blind_arena_redaction_reveal_patch_ledger_and_cleanup (test_server.ServerIntegrationTests.test_blind_arena_redaction_reveal_patch_ledger_and_cleanup) ... ok
test_cli_serve_graceful_sigint_shutdown (test_server.ServerIntegrationTests.test_cli_serve_graceful_sigint_shutdown) ... ok
test_health_static_offline_purity_and_traversal_defense (test_server.ServerIntegrationTests.test_health_static_offline_purity_and_traversal_defense) ... ok
test_loopback_host_security_enforcement (test_server.ServerIntegrationTests.test_loopback_host_security_enforcement) ... ok
test_repo_inspect_and_slice_lifecycle (test_server.ServerIntegrationTests.test_repo_inspect_and_slice_lifecycle) ... ok
test_slot_specs_poll_and_server_shutdown_cancels_its_run (test_server.ServerIntegrationTests.test_slot_specs_poll_and_server_shutdown_cancels_its_run) ... ok
test_validation_and_error_json_contract (test_server.ServerIntegrationTests.test_validation_and_error_json_contract) ... ok
test_budget_counts_headers_and_stack_priority (test_slicer.SliceTests.test_budget_counts_headers_and_stack_priority) ... ok
test_constructor_method_and_decorator_dependencies (test_slicer.SliceTests.test_constructor_method_and_decorator_dependencies) ... ok
test_nested_decorated_target_alias_callers_and_tests (test_slicer.SliceTests.test_nested_decorated_target_alias_callers_and_tests) ... ok
test_reject_escape_and_skip_symlink (test_slicer.SliceTests.test_reject_escape_and_skip_symlink) ... ok
test_syntax_error_file_and_invalid_symbol (test_slicer.SliceTests.test_syntax_error_file_and_invalid_symbol) ... ok
test_transaction_rollback_and_reopen_aggregate (test_storage.StorageTests.test_transaction_rollback_and_reopen_aggregate) ... ok
test_changed_checkout_is_never_force_removed (test_worktree.TreeTests.test_changed_checkout_is_never_force_removed) ... ok
test_child_environment_and_separate_git_diagnostics (test_worktree.TreeTests.test_child_environment_and_separate_git_diagnostics) ... ok
test_diff_includes_committed_staged_untracked_and_preserves_index (test_worktree.TreeTests.test_diff_includes_committed_staged_untracked_and_preserves_index) ... ok
test_patch_over_limit_rejects_partial_result (test_worktree.TreeTests.test_patch_over_limit_rejects_partial_result) ... ok
test_patch_uses_pretest_files_and_no_lossy_decoding (test_worktree.TreeTests.test_patch_uses_pretest_files_and_no_lossy_decoding) ... ok
test_path_guards_and_foreign_worktree (test_worktree.TreeTests.test_path_guards_and_foreign_worktree) ... ok
test_timeout_and_output_cap (test_worktree.TreeTests.test_timeout_and_output_cap) ... ok

----------------------------------------------------------------------
Ran 59 tests in 13.700s

OK
```

## 2026-11-28 — Web 控制台对接异步多 Runner、跨模型安全终审与 v0.1.0 封版（feat/v0.1-release → main）

- **任务目标**：将本地 HTTP API 与高质感 Web 控制台升级对接 `feat/auto-dispatch` 多 Runner 异步派发能力，执行全链路跨模型安全与脱敏复审，完成真机浏览器闭环验收并封版 `v0.1.0`。
- **交叉安全审计发现与最小化修复**：
  1. **全路由 DNS Rebinding 与跨站 CSRF 防护加固（`alloy/server.py`）**：原实现仅在传入 `slot_specs` 时校验 `Host` 与 `Origin`，使用传统 `models` 创建任务或触发空体 `POST .../collect` 仍可能被恶意网页跨站伪造。现升级为 `_verify_api_origin()` 覆盖全部 `/api/*` 路由，强制校验回环 `Host` 头及所有 `POST` 请求的同源 `Origin` / `Sec-Fetch-Site`。
  2. **只读建议产物与错误响应盲评防泄漏（`alloy/server.py`、`alloy/storage.py`）**：新增 `GET /api/arena/runs/{id}/candidates/{slot}/artifact` 接口时，针对模型在建议正文中自报家门（如输出“我是 Qwen / Ollama”）的场景，未揭晓前强制经过 `_identity_pattern` 正则遮盖，并隐藏原始 `runner_stdout/stderr`；同时对未揭晓轮次的错误消息执行身份词擦除，隐去原始 `sqlite3.Error` / `OSError` 内部路径细节。
  3. **受控目录符号链接与越界参数硬化（`alloy/models.py`、`codex_cli.py`、`handoff_pack.py`、`arena.py`）**：为 `handoffs/` 与 `patches/` 补齐与 `outputs/` 一致的符号链接重定向拦截；校验 `SlotSpec` 与 `CodexCliRunner` 模型名禁止控制字符（`\x00-\x1f`）与超长输入；`Arena.create` 显式拦截超出仓库根目录的绝对路径目标。
  4. **后台 Dispatcher 停机回收与单槽异常隔离（`alloy/dispatcher.py`、`alloy/server.py`）**：新增 `stop_workers(db_path)` 跟踪并优雅终止 `serve` 进程派生的后台 `Dispatcher` 子进程及线程池；为 `_execute` 外层锁与 `future.result()` 增加异常隔离，防止单槽锁竞争异常中断另一并行槽位。
- **HTTP API 与 Web 控制台升级**：
  - `alloy/server.py`：完善 `POST /api/arena/runs` 的 `slot_specs` 严格校验与异步 `201` 返回；新增 `/status` 别名、`POST .../cancel` 与 `GET .../candidates/{slot}/artifact`。
  - `web/`：升级双候选 Runner/模型/推理强度联动选择器与 5 组一键对决预设；实现仅在存在 `queued`/`executing` 槽位且页面可见时运行的 1.2s 单飞轻量轮询（完成后立即休眠归零）；新增流光脉冲进度条、单轮取消按钮、以及只读建议产物/揭晓后执行报告侧滑抽屉。
- **全量测试与真机浏览器验收结果**：
  - 运行 `python3 -m unittest discover -s tests -v`（新增 DNS Rebinding/CSRF、控制字符注入拦截、未揭晓产物脱敏与取消接口回归测试），**61 项测试全部通过**：

```text
Ran 61 tests in 14.907s

OK
```

  - 启动 `127.0.0.1:8788`（配合本地零付费沙箱替身验证真实异步进程流转）并在内置浏览器完成端到端实测：
    1. 顶栏单行完整展示 `Alloy v0.1`、`127.0.0.1` 与三类在线 Runner 状态，无截断折行；
    2. 未揭晓状态下打开「预览生成建议（只读）」侧滑抽屉，模型自述中的 `Qwen`、`qwen3.5:9b`、`Ollama` 均被精准遮盖为 `〔已隐藏〕`；
    3. 通过「⚔️ Codex Sol vs Astra（双自动）」预设提交任务后立即非阻塞返回 `后台派发执行中` 与 `实时追踪进度中` 脉冲徽章，无需手动刷新自动轮询进入 `待盲评裁决` 并自动停止轮询；
    4. 盲选胜出槽位后揭晓真实模型与推理强度（`codex_cli · high`），查看揭晓后执行报告、导出 `.patch`、安全清理临时 Worktree 及 SVG 效能账本更新全部正常，全程浏览器 Console 错误数为 `0`。

## 2026-11-28 — v0.2 第一阶段：条件 DAG、预算熔断与恢复

- 起点为 `main` 与 `v0.1.0` 共同指向的 `3f5879e`，功能分支为 `feat/v0.2-dag-engine`。
- 模板、声明校验、持久节点执行、准入预留与结算、单线取消/清理、CLI 均已接通。回退预算同时检查边、源阶段与修复阶段。内置自动路径使用有硬上限的本机 Ollama，Codex CLI 当前缺少对应配额能力，在调用前熔断。
- 使用发布版本的四表 DDL 及带外键的测试记录验证在线迁移，逐项核对旧表结构、历史账本及原始补丁。v0.1 对数据库表名的精确断言已同步更新为六张表。
- 回归包括 61 项既有测试与 17 项新增测试。测试使用临时仓库、模型替身及模拟 HTTP 响应。独立 CLI 实测了真实 SQLite、Worktree、验收子进程、人工交接恢复与清理。未发送真实付费推理请求，未做模型输出质量评测。
- 最终执行的完整输出如下。

```text
$ python3 -m unittest discover -s tests -v
test_blind_collect_retry_decide_patch_cleanup_and_ledger (test_arena.ArenaTests.test_blind_collect_retry_decide_patch_cleanup_and_ledger) ... ok
test_blind_run_metadata_matching_candidate_names (test_arena.ArenaTests.test_blind_run_metadata_matching_candidate_names) ... ok
test_cli_slice_markdown_and_storage (test_arena.ArenaTests.test_cli_slice_markdown_and_storage) ... ok
test_early_decision_fails_cleanup_does_not_reveal (test_arena.ArenaTests.test_early_decision_fails_cleanup_does_not_reveal) ... ok
test_run_lock_keeps_concurrent_cleanup_out (test_arena.ArenaTests.test_run_lock_keeps_concurrent_cleanup_out) ... ok
test_setup_failure_rolls_back_worktrees (test_arena.ArenaTests.test_setup_failure_rolls_back_worktrees) ... ok
test_tie_and_discard_and_freeform_identity_redaction (test_arena.ArenaTests.test_tie_and_discard_and_freeform_identity_redaction) ... ok
test_cancel_blocking_local_http_request (test_dispatcher.DispatchTests.test_cancel_blocking_local_http_request) ... ok
test_cli_models_alias_and_status (test_dispatcher.DispatchTests.test_cli_models_alias_and_status) ... ok
test_concurrent_first_open_migrates_in_wal (test_dispatcher.DispatchTests.test_concurrent_first_open_migrates_in_wal) ... ok
test_detached_cli_pool_is_shared_across_rounds (test_dispatcher.DispatchTests.test_detached_cli_pool_is_shared_across_rounds) ... ok
test_failure_and_timeout_do_not_leak_or_block_reveal (test_dispatcher.DispatchTests.test_failure_and_timeout_do_not_leak_or_block_reveal) ... ok
test_legacy_database_migrates_without_losing_patch (test_dispatcher.DispatchTests.test_legacy_database_migrates_without_losing_patch) ... ok
test_mixed_manual_collect_during_execution_and_cleanup (test_dispatcher.DispatchTests.test_mixed_manual_collect_during_execution_and_cleanup) ... ok
test_ollama_artifact_and_metrics_survive_manual_collection (test_dispatcher.DispatchTests.test_ollama_artifact_and_metrics_survive_manual_collection) ... ok
test_recovery_never_redispatches_previously_claimed_slot (test_dispatcher.DispatchTests.test_recovery_never_redispatches_previously_claimed_slot) ... ok
test_rejected_specs_and_tagged_model (test_dispatcher.DispatchTests.test_rejected_specs_and_tagged_model) ... ok
test_second_executor_cannot_recover_a_live_claim (test_dispatcher.DispatchTests.test_second_executor_cannot_recover_a_live_claim) ... ok
test_stop_worker_cancels_inflight_tasks (test_dispatcher.DispatchTests.test_stop_worker_cancels_inflight_tasks) ... ok
test_suggestion_rejects_redirected_output_directory (test_dispatcher.DispatchTests.test_suggestion_rejects_redirected_output_directory) ... ok
test_two_codex_slots_overlap_and_collect_once (test_dispatcher.DispatchTests.test_two_codex_slots_overlap_and_collect_once) ... ok
test_provider_limits_and_local_weight_check (test_pipeline.BoundedRunnerTests.test_provider_limits_and_local_weight_check) ... ok
test_cancel_running_test_and_wall_timeout (test_pipeline.PipelineTests.test_cancel_running_test_and_wall_timeout) ... ok
test_cli_handoff_review_and_cleanup (test_pipeline.PipelineTests.test_cli_handoff_review_and_cleanup) ... ok
test_cost_metering_and_exact_exhaustion_skips_next_node (test_pipeline.PipelineTests.test_cost_metering_and_exact_exhaustion_skips_next_node) ... ok
test_declaration_rejects_cycles_and_unknown_parameters (test_pipeline.PipelineTests.test_declaration_rejects_cycles_and_unknown_parameters) ... ok
test_failed_test_feedback_and_fix (test_pipeline.PipelineTests.test_failed_test_feedback_and_fix) ... ok
test_first_pass_and_owned_cleanup (test_pipeline.PipelineTests.test_first_pass_and_owned_cleanup) ... ok
test_handoff_resume_after_reopen (test_pipeline.PipelineTests.test_handoff_resume_after_reopen) ... ok
test_long_failure_log_keeps_final_error_for_fix (test_pipeline.PipelineTests.test_long_failure_log_keeps_final_error_for_fix) ... ok
test_manual_wait_counts_toward_wall_deadline (test_pipeline.PipelineTests.test_manual_wait_counts_toward_wall_deadline) ... ok
test_node_timeout_halts_without_retry (test_pipeline.PipelineTests.test_node_timeout_halts_without_retry) ... ok
test_only_explicit_resume_replays_interrupted_work (test_pipeline.PipelineTests.test_only_explicit_resume_replays_interrupted_work) ... ok
test_preflight_token_cost_steps_and_retry_guards (test_pipeline.PipelineTests.test_preflight_token_cost_steps_and_retry_guards) ... ok
test_read_only_review_blocks_invalid_or_changed_handoff (test_pipeline.PipelineTests.test_read_only_review_blocks_invalid_or_changed_handoff) ... ok
test_review_backedge_once (test_pipeline.PipelineTests.test_review_backedge_once) ... ok
test_unmetered_provider_and_missing_usage_fail_closed (test_pipeline.PipelineTests.test_unmetered_provider_and_missing_usage_fail_closed) ... ok
test_v01_migration_preserves_history_and_foreign_keys (test_pipeline.PipelineTests.test_v01_migration_preserves_history_and_foreign_keys) ... ok
test_exec_dispatch_uses_worktree_model_and_stdin (test_runners.CodexTests.test_exec_dispatch_uses_worktree_model_and_stdin) ... ok
test_exec_reports_timeout_and_nonzero_exit (test_runners.CodexTests.test_exec_reports_timeout_and_nonzero_exit) ... ok
test_missing_codex_skips_process (test_runners.CodexTests.test_missing_codex_skips_process) ... ok
test_probe_mac_app_fallback_runs_version_with_limits (test_runners.CodexTests.test_probe_mac_app_fallback_runs_version_with_limits) ... ok
test_review_defaults_to_uncommitted_and_supports_custom_stdin (test_runners.CodexTests.test_review_defaults_to_uncommitted_and_supports_custom_stdin) ... ok
test_spawn_error_uses_fixed_diagnostic (test_runners.CodexTests.test_spawn_error_uses_fixed_diagnostic) ... ok
test_unusable_executable_is_reported_as_unavailable (test_runners.CodexTests.test_unusable_executable_is_reported_as_unavailable) ... ok
test_generate_dispatch_uses_model_prompt_and_reports_usage (test_runners.OllamaTests.test_generate_dispatch_uses_model_prompt_and_reports_usage) ... ok
test_http_error_closes_body_and_keeps_raw_error_private (test_runners.OllamaTests.test_http_error_closes_body_and_keeps_raw_error_private) ... ok
test_offline_probe_and_generate_return_sanitized_diagnostics (test_runners.OllamaTests.test_offline_probe_and_generate_return_sanitized_diagnostics) ... ok
test_ollama_timeout_is_reported (test_runners.OllamaTests.test_ollama_timeout_is_reported) ... ok
test_probe_lists_models_and_preserves_health_fields (test_runners.OllamaTests.test_probe_lists_models_and_preserves_health_fields) ... ok
test_stream_reads_chunks_and_final_metrics (test_runners.OllamaTests.test_stream_reads_chunks_and_final_metrics) ... ok
test_truncated_stream_or_protocol_error_is_a_failure (test_runners.OllamaTests.test_truncated_stream_or_protocol_error_is_a_failure) ... ok
test_stdin_and_each_output_limit (test_runners.ProcessInputTests.test_stdin_and_each_output_limit) ... ok
test_timeout_kills_group_and_keeps_partial_output (test_runners.ProcessInputTests.test_timeout_kills_group_and_keeps_partial_output) ... ok
test_cli_health_is_read_only (test_runners.RegistryTests.test_cli_health_is_read_only) ... ok
test_registry_exposes_all_runner_types_and_probes_automated_backends (test_runners.RegistryTests.test_registry_exposes_all_runner_types_and_probes_automated_backends) ... ok
test_artifact_endpoint_redacts_before_reveal_and_cancel_endpoint (test_server.ServerIntegrationTests.test_artifact_endpoint_redacts_before_reveal_and_cancel_endpoint) ... ok
test_blind_arena_redaction_reveal_patch_ledger_and_cleanup (test_server.ServerIntegrationTests.test_blind_arena_redaction_reveal_patch_ledger_and_cleanup) ... ok
test_cli_serve_graceful_sigint_shutdown (test_server.ServerIntegrationTests.test_cli_serve_graceful_sigint_shutdown) ... ok
test_dns_rebinding_csrf_and_input_hardening (test_server.ServerIntegrationTests.test_dns_rebinding_csrf_and_input_hardening) ... ok
test_health_static_offline_purity_and_traversal_defense (test_server.ServerIntegrationTests.test_health_static_offline_purity_and_traversal_defense) ... ok
test_loopback_host_security_enforcement (test_server.ServerIntegrationTests.test_loopback_host_security_enforcement) ... ok
test_repo_inspect_and_slice_lifecycle (test_server.ServerIntegrationTests.test_repo_inspect_and_slice_lifecycle) ... ok
test_slot_specs_poll_and_server_shutdown_cancels_its_run (test_server.ServerIntegrationTests.test_slot_specs_poll_and_server_shutdown_cancels_its_run) ... ok
test_validation_and_error_json_contract (test_server.ServerIntegrationTests.test_validation_and_error_json_contract) ... ok
test_budget_counts_headers_and_stack_priority (test_slicer.SliceTests.test_budget_counts_headers_and_stack_priority) ... ok
test_constructor_method_and_decorator_dependencies (test_slicer.SliceTests.test_constructor_method_and_decorator_dependencies) ... ok
test_nested_decorated_target_alias_callers_and_tests (test_slicer.SliceTests.test_nested_decorated_target_alias_callers_and_tests) ... ok
test_reject_escape_and_skip_symlink (test_slicer.SliceTests.test_reject_escape_and_skip_symlink) ... ok
test_syntax_error_file_and_invalid_symbol (test_slicer.SliceTests.test_syntax_error_file_and_invalid_symbol) ... ok
test_transaction_rollback_and_reopen_aggregate (test_storage.StorageTests.test_transaction_rollback_and_reopen_aggregate) ... ok
test_changed_checkout_is_never_force_removed (test_worktree.TreeTests.test_changed_checkout_is_never_force_removed) ... ok
test_child_environment_and_separate_git_diagnostics (test_worktree.TreeTests.test_child_environment_and_separate_git_diagnostics) ... ok
test_diff_includes_committed_staged_untracked_and_preserves_index (test_worktree.TreeTests.test_diff_includes_committed_staged_untracked_and_preserves_index) ... ok
test_patch_over_limit_rejects_partial_result (test_worktree.TreeTests.test_patch_over_limit_rejects_partial_result) ... ok
test_patch_uses_pretest_files_and_no_lossy_decoding (test_worktree.TreeTests.test_patch_uses_pretest_files_and_no_lossy_decoding) ... ok
test_path_guards_and_foreign_worktree (test_worktree.TreeTests.test_path_guards_and_foreign_worktree) ... ok
test_timeout_and_output_cap (test_worktree.TreeTests.test_timeout_and_output_cap) ... ok

----------------------------------------------------------------------
Ran 78 tests in 23.951s

OK
```

## 2026-11-28 — v0.2 第二阶段：跨会话记忆、多语言轻量切片与胜者补丁安全应用（feat/v0.2-memory-slicer）

- **前置合龙**：核验 `feat/v0.2-dag-engine`（`065227c`）工作区干净后，切回 `main` 执行 `git merge --ff-only feat/v0.2-dag-engine`，并从更新后的 `main` 切出功能分支 `feat/v0.2-memory-slicer`。
- **核心变更**：
  1. **跨会话项目记忆压缩器（`alloy/memory.py`、`alloy/storage.py`、`alloy/models.py`）**：在事务与初始化锁内无损迁移新增第 7 张表 `project_facts`（支持 v0.1 四表旧库升级至七表并保留历史数据与外键），实现确定性规则提炼（`commit` / `diff` / 已揭晓盲评胜者 / 已完成流水线）+ 可选有界 `ollama_http` 摘要增强、`repo_path + key` 去重覆盖、精简 Markdown 导出，以及密钥/环境变量凭据/仓库外绝对隐私路径防泄漏拦截。
  2. **多语言轻量符号切片与记忆注入（`alloy/lang_slicers.py`、`alloy/slicer.py`）**：保持 `.py` Python `ast` 精确切片零回归，新增 JS/TS（`.js/.jsx/.ts/.tsx/.mjs`）、Swift（`.swift`）、C/C++（`.c/.cc/.cpp/.h/.hpp`）词法掩码（注释/字符串/模板字面量含嵌套 `${...}`/Swift 嵌套块注释与原始字符串/C++ Raw String）与花括号平衡定位，提取同仓依赖签名、上游调用点 ±5 行与关联测试签名，统一复用双预算截断与压缩率计算；`SliceRequest` 与 `build_slice()` 新增 `include_memory: bool = False`，按关键词匹配最多 8 条活跃项目记忆注入切片头部并计入同一 Token 预算。
  3. **胜者补丁安全预检与三方应用（`alloy/worktree.py`、`alloy/arena.py`、`alloy/dispatcher.py`、`alloy/runners/handoff_pack.py`）**：新增 `preview_apply_patch`（强制脏工作区拦截 + 临时索引副本 `git apply --check --3way` 零修改预检 + `with conflicts` 冲突识别）、`apply_patch_3way`（失败/冲突精准回滚，禁用 `git reset --hard`）与 `Arena.apply_winner_patch(run_id, dry_run=True)`；通过 `safe_child_path` 加固 `patches/`、`outputs/`、`handoffs/` 多级目录及最终文件的符号链接拦截。
  4. **CLI 与文档契约（`alloy_cli.py`、`docs/ARCHITECTURE.md`、`docs/PROJECT_STATE.md`）**：新增 `slice --with-memory`、`memory extract/list/export/prune`、`arena apply <run_id> [--dry-run | --confirm]`，并在 `docs/ARCHITECTURE.md` 追加第 7 节接口契约与多语言切片已知边界说明。
- **测试验证**：新增 `tests/test_memory.py`（5 项）、`tests/test_multilang_slicer.py`（4 项），并在 `tests/test_arena.py`（+2 项）、`tests/test_worktree.py`（+1 项）补充补丁预检/三方应用/自动回滚/符号链接拦截回归，同步更新七表迁移断言。全部测试均在临时 Git 仓库与 Mock Runner 隔离执行，零真实付费模型调用。
- **全量实测输出**（Python 3.15.2，90 项全部通过）：

```text
$ PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v
test_arena_apply_blocks_symlinked_patch_file_and_tie_runs (test_arena.ArenaTests.test_arena_apply_blocks_symlinked_patch_file_and_tie_runs) ... ok
test_arena_apply_winner_patch_dirty_guard_dry_run_and_confirm (test_arena.ArenaTests.test_arena_apply_winner_patch_dirty_guard_dry_run_and_confirm) ... ok
test_blind_collect_retry_decide_patch_cleanup_and_ledger (test_arena.ArenaTests.test_blind_collect_retry_decide_patch_cleanup_and_ledger) ... ok
test_blind_run_metadata_matching_candidate_names (test_arena.ArenaTests.test_blind_run_metadata_matching_candidate_names) ... ok
test_cli_slice_markdown_and_storage (test_arena.ArenaTests.test_cli_slice_markdown_and_storage) ... ok
test_early_decision_fails_cleanup_does_not_reveal (test_arena.ArenaTests.test_early_decision_fails_cleanup_does_not_reveal) ... ok
test_run_lock_keeps_concurrent_cleanup_out (test_arena.ArenaTests.test_run_lock_keeps_concurrent_cleanup_out) ... ok
test_setup_failure_rolls_back_worktrees (test_arena.ArenaTests.test_setup_failure_rolls_back_worktrees) ... ok
test_tie_and_discard_and_freeform_identity_redaction (test_arena.ArenaTests.test_tie_and_discard_and_freeform_identity_redaction) ... ok
test_cancel_blocking_local_http_request (test_dispatcher.DispatchTests.test_cancel_blocking_local_http_request) ... ok
test_cli_models_alias_and_status (test_dispatcher.DispatchTests.test_cli_models_alias_and_status) ... ok
test_concurrent_first_open_migrates_in_wal (test_dispatcher.DispatchTests.test_concurrent_first_open_migrates_in_wal) ... ok
test_detached_cli_pool_is_shared_across_rounds (test_dispatcher.DispatchTests.test_detached_cli_pool_is_shared_across_rounds) ... ok
test_failure_and_timeout_do_not_leak_or_block_reveal (test_dispatcher.DispatchTests.test_failure_and_timeout_do_not_leak_or_block_reveal) ... ok
test_legacy_database_migrates_without_losing_patch (test_dispatcher.DispatchTests.test_legacy_database_migrates_without_losing_patch) ... ok
test_mixed_manual_collect_during_execution_and_cleanup (test_dispatcher.DispatchTests.test_mixed_manual_collect_during_execution_and_cleanup) ... ok
test_ollama_artifact_and_metrics_survive_manual_collection (test_dispatcher.DispatchTests.test_ollama_artifact_and_metrics_survive_manual_collection) ... ok
test_recovery_never_redispatches_previously_claimed_slot (test_dispatcher.DispatchTests.test_recovery_never_redispatches_previously_claimed_slot) ... ok
test_rejected_specs_and_tagged_model (test_dispatcher.DispatchTests.test_rejected_specs_and_tagged_model) ... ok
test_second_executor_cannot_recover_a_live_claim (test_dispatcher.DispatchTests.test_second_executor_cannot_recover_a_live_claim) ... ok
test_stop_worker_cancels_inflight_tasks (test_dispatcher.DispatchTests.test_stop_worker_cancels_inflight_tasks) ... ok
test_suggestion_rejects_redirected_output_directory (test_dispatcher.DispatchTests.test_suggestion_rejects_redirected_output_directory) ... ok
test_two_codex_slots_overlap_and_collect_once (test_dispatcher.DispatchTests.test_two_codex_slots_overlap_and_collect_once) ... ok
test_commit_extract_dedup_overwrite_and_cli_lifecycle (test_memory.MemoryTests.test_commit_extract_dedup_overwrite_and_cli_lifecycle) ... ok
test_extract_from_arena_winner_pipeline_and_optional_ollama (test_memory.MemoryTests.test_extract_from_arena_winner_pipeline_and_optional_ollama) ... ok
test_sensitive_redaction_and_privacy_path_blocking (test_memory.MemoryTests.test_sensitive_redaction_and_privacy_path_blocking) ... ok
test_slice_with_memory_matches_max_8_active_facts_within_budget (test_memory.MemoryTests.test_slice_with_memory_matches_max_8_active_facts_within_budget) ... ok
test_v01_four_table_upgrade_to_seven_tables_lossless (test_memory.MemoryTests.test_v01_four_table_upgrade_to_seven_tables_lossless) ... ok
test_asi_jsx_out_of_line_cpp_method_unbalanced_and_symlink_guards (test_multilang_slicer.MultiLangSlicerTests.test_asi_jsx_out_of_line_cpp_method_unbalanced_and_symlink_guards) ... ok
test_cpp_namespace_class_raw_string_and_double_colon_target (test_multilang_slicer.MultiLangSlicerTests.test_cpp_namespace_class_raw_string_and_double_colon_target) ... ok
test_js_ts_arrow_function_template_braces_dependencies_callers_and_tests (test_multilang_slicer.MultiLangSlicerTests.test_js_ts_arrow_function_template_braces_dependencies_callers_and_tests) ... ok
test_swift_struct_extension_nested_comments_raw_string_and_callers (test_multilang_slicer.MultiLangSlicerTests.test_swift_struct_extension_nested_comments_raw_string_and_callers) ... ok
test_provider_limits_and_local_weight_check (test_pipeline.BoundedRunnerTests.test_provider_limits_and_local_weight_check) ... ok
test_cancel_running_test_and_wall_timeout (test_pipeline.PipelineTests.test_cancel_running_test_and_wall_timeout) ... ok
test_cli_handoff_review_and_cleanup (test_pipeline.PipelineTests.test_cli_handoff_review_and_cleanup) ... ok
test_cost_metering_and_exact_exhaustion_skips_next_node (test_pipeline.PipelineTests.test_cost_metering_and_exact_exhaustion_skips_next_node) ... ok
test_declaration_rejects_cycles_and_unknown_parameters (test_pipeline.PipelineTests.test_declaration_rejects_cycles_and_unknown_parameters) ... ok
test_failed_test_feedback_and_fix (test_pipeline.PipelineTests.test_failed_test_feedback_and_fix) ... ok
test_first_pass_and_owned_cleanup (test_pipeline.PipelineTests.test_first_pass_and_owned_cleanup) ... ok
test_handoff_resume_after_reopen (test_pipeline.PipelineTests.test_handoff_resume_after_reopen) ... ok
test_long_failure_log_keeps_final_error_for_fix (test_pipeline.PipelineTests.test_long_failure_log_keeps_final_error_for_fix) ... ok
test_manual_wait_counts_toward_wall_deadline (test_pipeline.PipelineTests.test_manual_wait_counts_toward_wall_deadline) ... ok
test_node_timeout_halts_without_retry (test_pipeline.PipelineTests.test_node_timeout_halts_without_retry) ... ok
test_only_explicit_resume_replays_interrupted_work (test_pipeline.PipelineTests.test_only_explicit_resume_replays_interrupted_work) ... ok
test_preflight_token_cost_steps_and_retry_guards (test_pipeline.PipelineTests.test_preflight_token_cost_steps_and_retry_guards) ... ok
test_read_only_review_blocks_invalid_or_changed_handoff (test_pipeline.PipelineTests.test_read_only_review_blocks_invalid_or_changed_handoff) ... ok
test_review_backedge_once (test_pipeline.PipelineTests.test_review_backedge_once) ... ok
test_unmetered_provider_and_missing_usage_fail_closed (test_pipeline.PipelineTests.test_unmetered_provider_and_missing_usage_fail_closed) ... ok
test_v01_migration_preserves_history_and_foreign_keys (test_pipeline.PipelineTests.test_v01_migration_preserves_history_and_foreign_keys) ... ok
test_exec_dispatch_uses_worktree_model_and_stdin (test_runners.CodexTests.test_exec_dispatch_uses_worktree_model_and_stdin) ... ok
test_exec_reports_timeout_and_nonzero_exit (test_runners.CodexTests.test_exec_reports_timeout_and_nonzero_exit) ... ok
test_missing_codex_skips_process (test_runners.CodexTests.test_missing_codex_skips_process) ... ok
test_probe_mac_app_fallback_runs_version_with_limits (test_runners.CodexTests.test_probe_mac_app_fallback_runs_version_with_limits) ... ok
test_review_defaults_to_uncommitted_and_supports_custom_stdin (test_runners.CodexTests.test_review_defaults_to_uncommitted_and_supports_custom_stdin) ... ok
test_spawn_error_uses_fixed_diagnostic (test_runners.CodexTests.test_spawn_error_uses_fixed_diagnostic) ... ok
test_unusable_executable_is_reported_as_unavailable (test_runners.CodexTests.test_unusable_executable_is_reported_as_unavailable) ... ok
test_generate_dispatch_uses_model_prompt_and_reports_usage (test_runners.OllamaTests.test_generate_dispatch_uses_model_prompt_and_reports_usage) ... ok
test_http_error_closes_body_and_keeps_raw_error_private (test_runners.OllamaTests.test_http_error_closes_body_and_keeps_raw_error_private) ... ok
test_offline_probe_and_generate_return_sanitized_diagnostics (test_runners.OllamaTests.test_offline_probe_and_generate_return_sanitized_diagnostics) ... ok
test_ollama_timeout_is_reported (test_runners.OllamaTests.test_ollama_timeout_is_reported) ... ok
test_probe_lists_models_and_preserves_health_fields (test_runners.OllamaTests.test_probe_lists_models_and_preserves_health_fields) ... ok
test_stream_reads_chunks_and_final_metrics (test_runners.OllamaTests.test_stream_reads_chunks_and_final_metrics) ... ok
test_truncated_stream_or_protocol_error_is_a_failure (test_runners.OllamaTests.test_truncated_stream_or_protocol_error_is_a_failure) ... ok
test_stdin_and_each_output_limit (test_runners.ProcessInputTests.test_stdin_and_each_output_limit) ... ok
test_timeout_kills_group_and_keeps_partial_output (test_runners.ProcessInputTests.test_timeout_kills_group_and_keeps_partial_output) ... ok
test_cli_health_is_read_only (test_runners.RegistryTests.test_cli_health_is_read_only) ... ok
test_registry_exposes_all_runner_types_and_probes_automated_backends (test_runners.RegistryTests.test_registry_exposes_all_runner_types_and_probes_automated_backends) ... ok
test_artifact_endpoint_redacts_before_reveal_and_cancel_endpoint (test_server.ServerIntegrationTests.test_artifact_endpoint_redacts_before_reveal_and_cancel_endpoint) ... ok
test_blind_arena_redaction_reveal_patch_ledger_and_cleanup (test_server.ServerIntegrationTests.test_blind_arena_redaction_reveal_patch_ledger_and_cleanup) ... ok
test_cli_serve_graceful_sigint_shutdown (test_server.ServerIntegrationTests.test_cli_serve_graceful_sigint_shutdown) ... ok
test_dns_rebinding_csrf_and_input_hardening (test_server.ServerIntegrationTests.test_dns_rebinding_csrf_and_input_hardening) ... ok
test_health_static_offline_purity_and_traversal_defense (test_server.ServerIntegrationTests.test_health_static_offline_purity_and_traversal_defense) ... ok
test_loopback_host_security_enforcement (test_server.ServerIntegrationTests.test_loopback_host_security_enforcement) ... ok
test_repo_inspect_and_slice_lifecycle (test_server.ServerIntegrationTests.test_repo_inspect_and_slice_lifecycle) ... ok
test_slot_specs_poll_and_server_shutdown_cancels_its_run (test_server.ServerIntegrationTests.test_slot_specs_poll_and_server_shutdown_cancels_its_run) ... ok
test_validation_and_error_json_contract (test_server.ServerIntegrationTests.test_validation_and_error_json_contract) ... ok
test_budget_counts_headers_and_stack_priority (test_slicer.SliceTests.test_budget_counts_headers_and_stack_priority) ... ok
test_constructor_method_and_decorator_dependencies (test_slicer.SliceTests.test_constructor_method_and_decorator_dependencies) ... ok
test_nested_decorated_target_alias_callers_and_tests (test_slicer.SliceTests.test_nested_decorated_target_alias_callers_and_tests) ... ok
test_reject_escape_and_skip_symlink (test_slicer.SliceTests.test_reject_escape_and_skip_symlink) ... ok
test_syntax_error_file_and_invalid_symbol (test_slicer.SliceTests.test_syntax_error_file_and_invalid_symbol) ... ok
test_transaction_rollback_and_reopen_aggregate (test_storage.StorageTests.test_transaction_rollback_and_reopen_aggregate) ... ok
test_changed_checkout_is_never_force_removed (test_worktree.TreeTests.test_changed_checkout_is_never_force_removed) ... ok
test_child_environment_and_separate_git_diagnostics (test_worktree.TreeTests.test_child_environment_and_separate_git_diagnostics) ... ok
test_diff_includes_committed_staged_untracked_and_preserves_index (test_worktree.TreeTests.test_diff_includes_committed_staged_untracked_and_preserves_index) ... ok
test_patch_over_limit_rejects_partial_result (test_worktree.TreeTests.test_patch_over_limit_rejects_partial_result) ... ok
test_patch_uses_pretest_files_and_no_lossy_decoding (test_worktree.TreeTests.test_patch_uses_pretest_files_and_no_lossy_decoding) ... ok
test_path_guards_and_foreign_worktree (test_worktree.TreeTests.test_path_guards_and_foreign_worktree) ... ok
test_preview_and_3way_apply_handles_merge_conflict_rollback_and_security (test_worktree.TreeTests.test_preview_and_3way_apply_handles_merge_conflict_rollback_and_security) ... ok
test_timeout_and_output_cap (test_worktree.TreeTests.test_timeout_and_output_cap) ... ok

----------------------------------------------------------------------
Ran 90 tests in 33.304s

OK
```

## 2026-11-28 — v0.2 Web 控制台与 HTTP API 升级、跨模型安全终审及 v0.2.0 封版（feat/v0.2-studio → main）

- **前置合龙与分支**：确认 `feat/v0.2-dag-engine`（`065227c`）与 `feat/v0.2-memory-slicer`（`2f34109`）均通过 `--ff-only` 快进合入 `main`，并从 `main` 切出 `feat/v0.2-studio`。
- **跨模型安全终审发现与最小化修复**：
  1. **流水线自动补丁符号链接穿透与非法模式拦截（`alloy/pipeline.py`、`alloy/worktree.py`）**：原 `Pipeline._execute` 对模型自动生成的 JSON `patch` 仅使用正则检查部分 mode 行便直接调用 `git apply`，存在模型伪造 `../`、`.git/` 或借由仓库内已有符号链接目录改写外部文件的风险。现统一接入强化后的 `_inspect_patch(data)`（阻断任意层 `.git`、`.alloy_worktrees`、`120000`/`160000` 模式及 `copy from`）与 `_ensure_no_symlink_ancestors(path, touched)`（逐级校验受影响路径祖先均非符号链接）。
  2. **非 ASCII 引用路径回滚解码修正（`alloy/worktree.py`）**：修正 `_decode_git_path` 使用 `codecs.escape_decode` + UTF-8 解码 Git 八进制转义引号路径，避免含中文文件名的补丁在三方应用冲突回滚时因 Latin-1 误解码漏删未跟踪文件。
  3. **跨会话记忆 Prompt 注入阻断（`alloy/memory.py`）**：新增 `has_prompt_injection()` 覆盖 `save_fact`、规则提炼、Ollama 增强解析与 `format_slice_memory`，拦截中英文越狱指令（如 `ignore previous instructions`、`忽略之前的所有指令`、`<|im_start|>`、`<system>` 等）与控制字符写入 `project_facts` 污染后续切片提示词。
  4. **全站写接口 CSRF 与停机回收覆盖（`alloy/server.py`）**：将 `_verify_api_origin()` 的同源 `Origin` / `Sec-Fetch-Site` 校验从仅 `POST` 扩展至全部非 `GET`/`HEAD` 方法（含 `DELETE /api/memory/{fact_id}`）；同时在 `AlloyHTTPServer.server_close()` 中同步取消本实例派生的活跃 `pipeline_runs` 并停止后台 `Dispatcher`。
- **HTTP API 与高质感 Web 控制台 v0.2 交付**：
  - `alloy/server.py`：完整映射 `/api/pipelines/template`、`/api/pipelines*`（含 `?step=` 单步 Diff、`resume` 审查门禁、`cancel`、`cleanup`）、`/api/memory*`（列表/导出、手动创建、多源提炼、删除）、多语言 `/api/repo/inspect` 与带 `include_memory` 的 `/api/slice`、以及默认 `dry_run: true` 的 `/api/arena/runs/{id}/apply`。
  - `web/`（新增 `web/modules/dag_svg.js`，升级 `index.html`、`styles.css`、`app.js`、`modules/highlight.js`）：构建五大视图（`1`–`5` 快捷键），包括原生交互式 SVG 条件 DAG 拓扑图、五重预算进度仪表、Codex 严预算 `fail-closed` 预警、人工交接/只读审查/中断恢复工作台、多语言徽章与记忆命中展示、盲评胜者两步 Dry-Run 三方应用面板及跨会话项目记忆管理台。
- **测试与端到端实测结果**：
  - 在 `tests/test_server.py` 新增 4 组综合集成与安全回归测试（覆盖多语言切片+记忆命中、Prompt 注入与跨源 `DELETE` 拦截、胜者补丁脏工作区阻断与两步三方应用、DAG 流水线 Codex 熔断 / Handoff 恢复 / 审查期间篡改 `409` 拦截 / 恶意符号链接补丁防御 / 优雅停机取消活跃流水线），全量 **94 项自动化测试 100% 通过**：

```text
$ PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v
Ran 94 tests in 34.997s

OK
```

  - 启动 `127.0.0.1:8788` 本地服务完成端到端验收：内置 `webview_browser` 访问 `http://127.0.0.1:8788` 时因当前宿主 Electron 环境返回 `ISOLATED_WORLD_UNAVAILABLE` 无法挂载隔离脚本；随即通过 Node v24.14.0 对全部 5 个前端 ES6 模块执行 `node --check` 语法校验、核验 `app.js` 引用的全部 112 个静态/动态 DOM ID 100% 匹配，并对运行中的 `127.0.0.1:8788` 执行完整 7 步实时 API + 原生 SVG/Diff/高亮模块渲染联调（静态离线托管、记忆提炼、多语言+记忆切片、补丁两步三方应用、Codex 预算熔断 + Handoff 全节点闭环恢复、账本 SVG），全部零报错通过。

## 2026-11-28 — v0.3 第一阶段：本机 `bge-m3` 混合语义检索、增量向量缓存与基础路由统计（feat/v0.3-semantic-hybrid）

- **分支起点**：从 `main`（`c97db33` / `v0.2.0`）切出 `feat/v0.3-semantic-hybrid`，严格保持纯 Python 3 标准库（零 `numpy`、零第三方 pip 依赖）。
- **核心变更**：
  1. **本机 Ollama 嵌入客户端（`alloy/runners/ollama_http.py`）**：新增 `embed(texts, model="bge-m3:latest", timeout=15.0)`，仅访问 `127.0.0.1:11434/api/embed`（404 兼容回退 `/api/embeddings`），禁用代理与重定向，单批上限 16 条、单条截断 2000 字符；离线、超时、模型未安装或响应异常时绝不抛未捕获异常，记录 `last_embed_error` 并返回 `None`。
  2. **增量向量缓存与纯标准库检索核（`alloy/embeddings.py`、`alloy/storage.py`）**：事务性平滑迁移新增第 8 张表 `embedding_cache`（主键 `(content_hash, model_name)`，v0.1 四表旧库无损升八表）；向量经 L2 归一化后以小端 `array('f')` 紧凑存储为 `BLOB`，纯 Python 点积算余弦相似度；实现 RRF 混合排序器（返回 `match_mode`、`lexical_score`、`semantic_score`、`rrf_score` 及 `cache_hits` / `cache_misses`）；送嵌入前强制脱敏密钥、环境变量值与隐私路径。
  3. **语义记忆召回与跨文件语义切片（`alloy/memory.py`、`alloy/slicer.py`、`alloy/models.py`）**：`MemoryStore.list` / `search` 与 `select_relevant_facts` 支持 `use_semantic` RRF 混合召回及离线无缝降级；`SliceRequest` / `build_slice` 新增 `semantic_assist` 与 `query_hint`，在直接上下游之外补充最多 5 条跨文件高语义相关符号签名（严格受同一 Token 预算控制），并在 `SlicePack.retrieval_meta` 输出检索模式、缓存命中与语义补充统计。
  4. **基础路由统计与一键启动（`alloy/storage.py`、`alloy_cli.py`、`start.command`）**：新增 `Storage.route_stats(task_category=None)` 按 `(task_category, runner_type, model_name)` 聚合样本数、一次通过率、胜率、平均耗时、平均 Token 及 `confidence_tier`（`insufficient` / `preliminary` / `reliable`）；CLI 新增 `slice --semantic --query-hint`、`memory list --query --semantic`、`ledger stats`；根目录新增可执行 macOS 一键启动脚本 `start.command`（仅监听 `127.0.0.1:8788`，自动探测端口并在浏览器打开控制台）。
- **本机 `bge-m3:latest` 真实语义检索与缓存命中率实测**（MacBook Air M4 16GB，临时隔离数据库，目标 `alloy/slicer.py:build_slice`，查询提示 `"跨会话记忆脱敏与增量向量缓存"`）：
  - 冷启动（首次嵌入 161 条 1024 维向量）：耗时 `6390.7 ms`，`mode=hybrid`，`cache_hits=0 / cache_misses=161`，`semantic_added=5`，SQLite `embedding_cache` 占用 `659,456` 字节（约 `644 KiB`）；
  - 二次热查询（零 HTTP 请求）：耗时 `124.2 ms`（提速 **51.5×**），`cache_hits=161 / cache_misses=0`（缓存命中率 **100%**），精准跨文件召回 `Storage.get_embeddings`、`Storage.put_embeddings`、`format_slice_memory`、`Storage.save_slice` 等符号。
- **全量单元测试实测输出**（Python 3.15.2，94 项既有测试 + 7 项新增测试，共 **101 项 100% 通过**，零真实外部请求）：

```text
$ PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v
test_arena_apply_blocks_symlinked_patch_file_and_tie_runs (test_arena.ArenaTests.test_arena_apply_blocks_symlinked_patch_file_and_tie_runs) ... ok
test_arena_apply_winner_patch_dirty_guard_dry_run_and_confirm (test_arena.ArenaTests.test_arena_apply_winner_patch_dirty_guard_dry_run_and_confirm) ... ok
test_blind_collect_retry_decide_patch_cleanup_and_ledger (test_arena.ArenaTests.test_blind_collect_retry_decide_patch_cleanup_and_ledger) ... ok
test_blind_run_metadata_matching_candidate_names (test_arena.ArenaTests.test_blind_run_metadata_matching_candidate_names) ... ok
test_cli_slice_markdown_and_storage (test_arena.ArenaTests.test_cli_slice_markdown_and_storage) ... ok
test_early_decision_fails_cleanup_does_not_reveal (test_arena.ArenaTests.test_early_decision_fails_cleanup_does_not_reveal) ... ok
test_run_lock_keeps_concurrent_cleanup_out (test_arena.ArenaTests.test_run_lock_keeps_concurrent_cleanup_out) ... ok
test_setup_failure_rolls_back_worktrees (test_arena.ArenaTests.test_setup_failure_rolls_back_worktrees) ... ok
test_tie_and_discard_and_freeform_identity_redaction (test_arena.ArenaTests.test_tie_and_discard_and_freeform_identity_redaction) ... ok
test_cancel_blocking_local_http_request (test_dispatcher.DispatchTests.test_cancel_blocking_local_http_request) ... ok
test_cli_models_alias_and_status (test_dispatcher.DispatchTests.test_cli_models_alias_and_status) ... ok
test_concurrent_first_open_migrates_in_wal (test_dispatcher.DispatchTests.test_concurrent_first_open_migrates_in_wal) ... ok
test_detached_cli_pool_is_shared_across_rounds (test_dispatcher.DispatchTests.test_detached_cli_pool_is_shared_across_rounds) ... ok
test_failure_and_timeout_do_not_leak_or_block_reveal (test_dispatcher.DispatchTests.test_failure_and_timeout_do_not_leak_or_block_reveal) ... ok
test_legacy_database_migrates_without_losing_patch (test_dispatcher.DispatchTests.test_legacy_database_migrates_without_losing_patch) ... ok
test_mixed_manual_collect_during_execution_and_cleanup (test_dispatcher.DispatchTests.test_mixed_manual_collect_during_execution_and_cleanup) ... ok
test_ollama_artifact_and_metrics_survive_manual_collection (test_dispatcher.DispatchTests.test_ollama_artifact_and_metrics_survive_manual_collection) ... ok
test_recovery_never_redispatches_previously_claimed_slot (test_dispatcher.DispatchTests.test_recovery_never_redispatches_previously_claimed_slot) ... ok
test_rejected_specs_and_tagged_model (test_dispatcher.DispatchTests.test_rejected_specs_and_tagged_model) ... ok
test_second_executor_cannot_recover_a_live_claim (test_dispatcher.DispatchTests.test_second_executor_cannot_recover_a_live_claim) ... ok
test_stop_worker_cancels_inflight_tasks (test_dispatcher.DispatchTests.test_stop_worker_cancels_inflight_tasks) ... ok
test_suggestion_rejects_redirected_output_directory (test_dispatcher.DispatchTests.test_suggestion_rejects_redirected_output_directory) ... ok
test_two_codex_slots_overlap_and_collect_once (test_dispatcher.DispatchTests.test_two_codex_slots_overlap_and_collect_once) ... ok
test_memory_semantic_recall_and_slice_semantic_assist_with_budget_and_cache (test_embeddings.EmbeddingAndHybridTests.test_memory_semantic_recall_and_slice_semantic_assist_with_budget_and_cache) ... ok
test_ollama_embed_batching_truncation_404_fallback_and_offline_safety (test_embeddings.EmbeddingAndHybridTests.test_ollama_embed_batching_truncation_404_fallback_and_offline_safety) ... ok
test_route_stats_confidence_tiers_and_cli_entries (test_embeddings.EmbeddingAndHybridTests.test_route_stats_confidence_tiers_and_cli_entries) ... ok
test_rrf_hybrid_ranking_and_offline_fallback (test_embeddings.EmbeddingAndHybridTests.test_rrf_hybrid_ranking_and_offline_fallback) ... ok
test_sha256_incremental_cache_zero_repeat_http_and_sensitive_scrubbing (test_embeddings.EmbeddingAndHybridTests.test_sha256_incremental_cache_zero_repeat_http_and_sensitive_scrubbing) ... ok
test_v01_four_table_upgrade_to_eight_tables_lossless (test_embeddings.EmbeddingAndHybridTests.test_v01_four_table_upgrade_to_eight_tables_lossless) ... ok
test_vector_l2_normalization_blob_codec_and_cosine_precision (test_embeddings.EmbeddingAndHybridTests.test_vector_l2_normalization_blob_codec_and_cosine_precision) ... ok
test_commit_extract_dedup_overwrite_and_cli_lifecycle (test_memory.MemoryTests.test_commit_extract_dedup_overwrite_and_cli_lifecycle) ... ok
test_extract_from_arena_winner_pipeline_and_optional_ollama (test_memory.MemoryTests.test_extract_from_arena_winner_pipeline_and_optional_ollama) ... ok
test_sensitive_redaction_and_privacy_path_blocking (test_memory.MemoryTests.test_sensitive_redaction_and_privacy_path_blocking) ... ok
test_slice_with_memory_matches_max_8_active_facts_within_budget (test_memory.MemoryTests.test_slice_with_memory_matches_max_8_active_facts_within_budget) ... ok
test_v01_four_table_upgrade_to_seven_tables_lossless (test_memory.MemoryTests.test_v01_four_table_upgrade_to_seven_tables_lossless) ... ok
test_asi_jsx_out_of_line_cpp_method_unbalanced_and_symlink_guards (test_multilang_slicer.MultiLangSlicerTests.test_asi_jsx_out_of_line_cpp_method_unbalanced_and_symlink_guards) ... ok
test_cpp_namespace_class_raw_string_and_double_colon_target (test_multilang_slicer.MultiLangSlicerTests.test_cpp_namespace_class_raw_string_and_double_colon_target) ... ok
test_js_ts_arrow_function_template_braces_dependencies_callers_and_tests (test_multilang_slicer.MultiLangSlicerTests.test_js_ts_arrow_function_template_braces_dependencies_callers_and_tests) ... ok
test_swift_struct_extension_nested_comments_raw_string_and_callers (test_multilang_slicer.MultiLangSlicerTests.test_swift_struct_extension_nested_comments_raw_string_and_callers) ... ok
test_provider_limits_and_local_weight_check (test_pipeline.BoundedRunnerTests.test_provider_limits_and_local_weight_check) ... ok
test_cancel_running_test_and_wall_timeout (test_pipeline.PipelineTests.test_cancel_running_test_and_wall_timeout) ... ok
test_cli_handoff_review_and_cleanup (test_pipeline.PipelineTests.test_cli_handoff_review_and_cleanup) ... ok
test_cost_metering_and_exact_exhaustion_skips_next_node (test_pipeline.PipelineTests.test_cost_metering_and_exact_exhaustion_skips_next_node) ... ok
test_declaration_rejects_cycles_and_unknown_parameters (test_pipeline.PipelineTests.test_declaration_rejects_cycles_and_unknown_parameters) ... ok
test_failed_test_feedback_and_fix (test_pipeline.PipelineTests.test_failed_test_feedback_and_fix) ... ok
test_first_pass_and_owned_cleanup (test_pipeline.PipelineTests.test_first_pass_and_owned_cleanup) ... ok
test_handoff_resume_after_reopen (test_pipeline.PipelineTests.test_handoff_resume_after_reopen) ... ok
test_long_failure_log_keeps_final_error_for_fix (test_pipeline.PipelineTests.test_long_failure_log_keeps_final_error_for_fix) ... ok
test_manual_wait_counts_toward_wall_deadline (test_pipeline.PipelineTests.test_manual_wait_counts_toward_wall_deadline) ... ok
test_node_timeout_halts_without_retry (test_pipeline.PipelineTests.test_node_timeout_halts_without_retry) ... ok
test_only_explicit_resume_replays_interrupted_work (test_pipeline.PipelineTests.test_only_explicit_resume_replays_interrupted_work) ... ok
test_preflight_token_cost_steps_and_retry_guards (test_pipeline.PipelineTests.test_preflight_token_cost_steps_and_retry_guards) ... ok
test_read_only_review_blocks_invalid_or_changed_handoff (test_pipeline.PipelineTests.test_read_only_review_blocks_invalid_or_changed_handoff) ... ok
test_review_backedge_once (test_pipeline.PipelineTests.test_review_backedge_once) ... ok
test_unmetered_provider_and_missing_usage_fail_closed (test_pipeline.PipelineTests.test_unmetered_provider_and_missing_usage_fail_closed) ... ok
test_v01_migration_preserves_history_and_foreign_keys (test_pipeline.PipelineTests.test_v01_migration_preserves_history_and_foreign_keys) ... ok
test_exec_dispatch_uses_worktree_model_and_stdin (test_runners.CodexTests.test_exec_dispatch_uses_worktree_model_and_stdin) ... ok
test_exec_reports_timeout_and_nonzero_exit (test_runners.CodexTests.test_exec_reports_timeout_and_nonzero_exit) ... ok
test_missing_codex_skips_process (test_runners.CodexTests.test_missing_codex_skips_process) ... ok
test_probe_mac_app_fallback_runs_version_with_limits (test_runners.CodexTests.test_probe_mac_app_fallback_runs_version_with_limits) ... ok
test_review_defaults_to_uncommitted_and_supports_custom_stdin (test_runners.CodexTests.test_review_defaults_to_uncommitted_and_supports_custom_stdin) ... ok
test_spawn_error_uses_fixed_diagnostic (test_runners.CodexTests.test_spawn_error_uses_fixed_diagnostic) ... ok
test_unusable_executable_is_reported_as_unavailable (test_runners.CodexTests.test_unusable_executable_is_reported_as_unavailable) ... ok
test_generate_dispatch_uses_model_prompt_and_reports_usage (test_runners.OllamaTests.test_generate_dispatch_uses_model_prompt_and_reports_usage) ... ok
test_http_error_closes_body_and_keeps_raw_error_private (test_runners.OllamaTests.test_http_error_closes_body_and_keeps_raw_error_private) ... ok
test_offline_probe_and_generate_return_sanitized_diagnostics (test_runners.OllamaTests.test_offline_probe_and_generate_return_sanitized_diagnostics) ... ok
test_ollama_timeout_is_reported (test_runners.OllamaTests.test_ollama_timeout_is_reported) ... ok
test_probe_lists_models_and_preserves_health_fields (test_runners.OllamaTests.test_probe_lists_models_and_preserves_health_fields) ... ok
test_stream_reads_chunks_and_final_metrics (test_runners.OllamaTests.test_stream_reads_chunks_and_final_metrics) ... ok
test_truncated_stream_or_protocol_error_is_a_failure (test_runners.OllamaTests.test_truncated_stream_or_protocol_error_is_a_failure) ... ok
test_stdin_and_each_output_limit (test_runners.ProcessInputTests.test_stdin_and_each_output_limit) ... ok
test_timeout_kills_group_and_keeps_partial_output (test_runners.ProcessInputTests.test_timeout_kills_group_and_keeps_partial_output) ... ok
test_cli_health_is_read_only (test_runners.RegistryTests.test_cli_health_is_read_only) ... ok
test_registry_exposes_all_runner_types_and_probes_automated_backends (test_runners.RegistryTests.test_registry_exposes_all_runner_types_and_probes_automated_backends) ... ok
test_artifact_endpoint_redacts_before_reveal_and_cancel_endpoint (test_server.ServerIntegrationTests.test_artifact_endpoint_redacts_before_reveal_and_cancel_endpoint) ... ok
test_blind_arena_redaction_reveal_patch_ledger_and_cleanup (test_server.ServerIntegrationTests.test_blind_arena_redaction_reveal_patch_ledger_and_cleanup) ... ok
test_cli_serve_graceful_sigint_shutdown (test_server.ServerIntegrationTests.test_cli_serve_graceful_sigint_shutdown) ... ok
test_dns_rebinding_csrf_and_input_hardening (test_server.ServerIntegrationTests.test_dns_rebinding_csrf_and_input_hardening) ... ok
test_health_static_offline_purity_and_traversal_defense (test_server.ServerIntegrationTests.test_health_static_offline_purity_and_traversal_defense) ... ok
test_loopback_host_security_enforcement (test_server.ServerIntegrationTests.test_loopback_host_security_enforcement) ... ok
test_repo_inspect_and_slice_lifecycle (test_server.ServerIntegrationTests.test_repo_inspect_and_slice_lifecycle) ... ok
test_slot_specs_poll_and_server_shutdown_cancels_its_run (test_server.ServerIntegrationTests.test_slot_specs_poll_and_server_shutdown_cancels_its_run) ... ok
test_v02_arena_winner_dry_run_and_three_way_apply_guard (test_server.ServerIntegrationTests.test_v02_arena_winner_dry_run_and_three_way_apply_guard) ... ok
test_v02_multilang_slice_memory_extract_delete_and_injection_guard (test_server.ServerIntegrationTests.test_v02_multilang_slice_memory_extract_delete_and_injection_guard) ... ok
test_v02_pipeline_api_lifecycle_review_diff_guard_and_budget_halt (test_server.ServerIntegrationTests.test_v02_pipeline_api_lifecycle_review_diff_guard_and_budget_halt) ... ok
test_v02_pipeline_untrusted_patch_and_symlink_escape_defense (test_server.ServerIntegrationTests.test_v02_pipeline_untrusted_patch_and_symlink_escape_defense) ... ok
test_validation_and_error_json_contract (test_server.ServerIntegrationTests.test_validation_and_error_json_contract) ... ok
test_budget_counts_headers_and_stack_priority (test_slicer.SliceTests.test_budget_counts_headers_and_stack_priority) ... ok
test_constructor_method_and_decorator_dependencies (test_slicer.SliceTests.test_constructor_method_and_decorator_dependencies) ... ok
test_nested_decorated_target_alias_callers_and_tests (test_slicer.SliceTests.test_nested_decorated_target_alias_callers_and_tests) ... ok
test_reject_escape_and_skip_symlink (test_slicer.SliceTests.test_reject_escape_and_skip_symlink) ... ok
test_syntax_error_file_and_invalid_symbol (test_slicer.SliceTests.test_syntax_error_file_and_invalid_symbol) ... ok
test_transaction_rollback_and_reopen_aggregate (test_storage.StorageTests.test_transaction_rollback_and_reopen_aggregate) ... ok
test_changed_checkout_is_never_force_removed (test_worktree.TreeTests.test_changed_checkout_is_never_force_removed) ... ok
test_child_environment_and_separate_git_diagnostics (test_worktree.TreeTests.test_child_environment_and_separate_git_diagnostics) ... ok
test_diff_includes_committed_staged_untracked_and_preserves_index (test_worktree.TreeTests.test_diff_includes_committed_staged_untracked_and_preserves_index) ... ok
test_patch_over_limit_rejects_partial_result (test_worktree.TreeTests.test_patch_over_limit_rejects_partial_result) ... ok
test_patch_uses_pretest_files_and_no_lossy_decoding (test_worktree.TreeTests.test_patch_uses_pretest_files_and_no_lossy_decoding) ... ok
test_path_guards_and_foreign_worktree (test_worktree.TreeTests.test_path_guards_and_foreign_worktree) ... ok
test_preview_and_3way_apply_handles_merge_conflict_rollback_and_security (test_worktree.TreeTests.test_preview_and_3way_apply_handles_merge_conflict_rollback_and_security) ... ok
test_timeout_and_output_cap (test_worktree.TreeTests.test_timeout_and_output_cap) ... ok

----------------------------------------------------------------------
Ran 101 tests in 34.889s

OK
```

## 2026-11-28 — v0.3 Apple iOS / iPadOS HIG 双主题重构、语义接口对接、安全与开源终审及 v0.3.0 封版（feat/v0.3-ios-studio → main）

- **前置合龙与分支**：确认工作区干净后将 `feat/v0.3-semantic-hybrid`（`e811e0c`）通过 `--ff-only` 快进合入 `main`，并从 `main` 切出 `feat/v0.3-ios-studio`。
- **HTTP API 对接（`alloy/server.py`）**：
  - `GET /api/health` 升级至 `0.3.0`，补充 `semantic_search`（实时探测 `bge-m3:latest` 在线状态与 SQLite 增量向量缓存统计）；
  - `POST /api/slice` 支持 `semantic_assist` 与有界 `query_hint`（≤ 1000 字符），返回标准化 `retrieval_meta`；
  - `GET /api/memory` 支持 `query` 与 `semantic=1` 混合语义过滤并返回 `retrieval_meta` 与每条事实命中模式/余弦分；
  - 新增 `GET /api/ledger/stats`（支持可选 `category`）映射 `Storage.route_stats()` 并输出三档置信度汇总；全部端点严格复用 `_verify_api_origin()`。
- **Apple iOS / iPadOS HIG 双主题视觉重构（`web/`）**：
  - 默认浅色通透毛玻璃主题（`#EEF1F7` 画布 + `rgba(255,255,255,0.88)` 毛玻璃卡片 + 发丝边框 + Apple System Tints）与 `html[data-theme="dark"]` 深空磨砂主题，顶栏集成「浅色 / 深色 / 自动」三态分段切换器并在 `<head>` 内联首屏零闪烁恢复脚本；
  - 顶栏重构为单行 iOS Segmented Control（实测高度 `53px` 零折行），开关统一为标准 iOS 胶囊拨动开关，侧滑详情升级为大圆角 iOS Sheet 毛玻璃浮层；
  - `highlight.js`、`diff.js`、`dag_svg.js` 与 `charts.js` 全量改由双主题 CSS 自定义变量驱动，浅色模式下代码与 Unified Diff 采用 Xcode Light 高对比清爽配色（绝无生硬黑块），深色模式下深邃通透；
  - 完整融入切片器 `bge-m3` 混合召回/缓存命中胶囊条、记忆库 iOS 搜索栏与混合召回徽章、以及效能账本「模型路由统计准备度」卡片（`sample_count < 3` 明确标注 `样本不足 (<3) · 不武断推荐`）。
- **跨模型安全与开源合规终审修复**：
  1. `start.command`：新增 `ALLOY_PORT` `1..65535` 纯十进制整数校验防止环境变量 URL 污染，健康探测使用 `ProxyHandler({})` 强制直连回环防系统代理劫持；
  2. `alloy/embeddings.py` & `alloy/runners/ollama_http.py`：`sanitize_for_embedding()` 先预截断至 `8000` 字符防超长输入正则阻塞，并为 `encode_vector` / `decode_vector` / `_validate_vector` 增加维度上限保护；
  3. `alloy/slicer.py` & `alloy/server.py`：补齐语义候选扫描的 `_check_cancel()` 取消检查，拦截超长（`> 1000`）或含 `\x00` 控制字符的 `query_hint` / `query`；
  4. `.gitignore` & `README.md`：完善 `.DS_Store` / 日志 / 覆盖率忽略规则，净化快速开始示例路径，全仓 Git 跟踪文件扫描确认零密钥、零个人隐私路径与零临时数据残留。
- **全量测试与浅/深双主题浏览器实测结果**：
  - 在 `tests/test_server.py` 补齐 v0.3 语义切片、二次向量缓存 100% 命中、离线 `lexical_fallback` 降级、记忆语义检索、`/api/ledger/stats` 分层与 `start.command` 非法端口拦截集成测试，运行全量测试 **102 项 100% 通过**：

```text
$ PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v
Ran 102 tests in 37.334s

OK
```

  - 启动 `127.0.0.1:8788` 执行真实浏览器端到端验收：内置 `webview_browser` 因宿主 Electron 环境返回 `ISOLATED_WORLD_UNAVAILABLE` 受阻后，使用本机 Google Chrome（`--headless=new` + 原生 CDP，`1440×940 @2x`）与本机在线 `bge-m3:latest` 实测浅色模式五大视图与深色模式切换/刷新持久化，顶栏单行 `53px` 零挤压折行，生成 8 张高清双主题渲染截图经逐张视觉核验对比度优异，全程浏览器 Console 错误数为 `0`。

## 2026-11-28 · v1.0 账本路由与内核故障注入

工作区 `alloy-v1-router`，分支 `feat/v1.0-router-chaos`，基线 `e811e0c`。新增只读推荐命令、模型与强度组合的分层评分、UCB 挑战者，以及供 Carbon 映射的第 9 节接口契约。

| 检查 | 修复或观测 |
| --- | --- |
| 账本隔离与排序 | 未揭晓的记录无法影响候选名称、先验、样本数或挑战者。9 项路由测试覆盖冷启动、两层历史借用、四种偏好、可用性与只读 CLI。 |
| 嵌入与缓存 | 修复零向量通过传输校验、超大有限数平方溢出、损坏单位向量被当作命中，以及同一模型发生跨批维度漂移的问题。每条最多 16384 维，缩放后归一化。用一个写事务确认模型维度并写入整批；两个不同维度的首写者只有一个成功。 |
| 流水线与文本补丁 | 自动节点在 Git 预检前校验 UTF-8、二进制标记、普通文件模式和路径范围。保留 Git 生成的普通空格文件名。非法模型文本使当前步失败，记录实测用量，工作区与主仓文件一致。 |
| 切片与记忆 | 超过 16384 字符的单行触发文件原文降级，作用域递归最多 64 层。记忆入口规范化 Unicode 并检查折行标记；记忆来源标识在模型增强与返回前统一脱敏，隐私路径匹配支持大小写变体。 |
| 预算、恢复与取消 | 剩 1 token 或付费节点剩 0 微美元时，模型调用数为零。模拟子进程在预留后直接退出（退出码 41），两次启动调度器均保留同一中断步骤与预留量。四线程竞争同一交接步骤的恢复和取消，取消状态保持，清理后主仓文件仍与基线一致。 |
| SQLite 八表并发 | 八个独立连接从同一屏障启动，各执行八轮操作，覆盖共享缓存键、切片写入、提交记忆提炼、盲评账本读写、推荐查询及流水线推进。核验表计数、外键与 quick_check。该结果对应临时库的实测负载。 |

在空临时目录运行 `python3 alloy_cli.py --data-dir <临时目录>/cold ledger recommend --category 修复 --bias balanced`，读取本机版本与模型目录。结果摘要为 `{"exit_code":0,"created":false,"count":4,"recommended":"qwen3.5:9b","sample_count":0,"exploration_recommended":true}`。其中 `created` 表示是否创建数据目录；首位来自冷启动偏好，没有历史胜场。测试中的模型回复全部使用替身。

另将八表混合读写、交接恢复与取消竞争、不同维度并发首写三项测试连续执行 5 轮，每轮退出码均为 0。

<details>
<summary>全量验收逐项原始输出（122 项）</summary>

```text
$ python3 -m unittest discover -s tests -v
test_arena_apply_blocks_symlinked_patch_file_and_tie_runs (test_arena.ArenaTests.test_arena_apply_blocks_symlinked_patch_file_and_tie_runs) ... ok
test_arena_apply_winner_patch_dirty_guard_dry_run_and_confirm (test_arena.ArenaTests.test_arena_apply_winner_patch_dirty_guard_dry_run_and_confirm) ... ok
test_blind_collect_retry_decide_patch_cleanup_and_ledger (test_arena.ArenaTests.test_blind_collect_retry_decide_patch_cleanup_and_ledger) ... ok
test_blind_run_metadata_matching_candidate_names (test_arena.ArenaTests.test_blind_run_metadata_matching_candidate_names) ... ok
test_cli_slice_markdown_and_storage (test_arena.ArenaTests.test_cli_slice_markdown_and_storage) ... ok
test_early_decision_fails_cleanup_does_not_reveal (test_arena.ArenaTests.test_early_decision_fails_cleanup_does_not_reveal) ... ok
test_run_lock_keeps_concurrent_cleanup_out (test_arena.ArenaTests.test_run_lock_keeps_concurrent_cleanup_out) ... ok
test_setup_failure_rolls_back_worktrees (test_arena.ArenaTests.test_setup_failure_rolls_back_worktrees) ... ok
test_tie_and_discard_and_freeform_identity_redaction (test_arena.ArenaTests.test_tie_and_discard_and_freeform_identity_redaction) ... ok
test_auto_patch_accepts_only_bounded_text_and_regular_files (test_chaos_audit.ChaosAuditTests.test_auto_patch_accepts_only_bounded_text_and_regular_files) ... ok
test_cache_dimension_change_falls_back_atomically (test_chaos_audit.ChaosAuditTests.test_cache_dimension_change_falls_back_atomically) ... ok
test_concurrent_resume_cancel_single_transition (test_chaos_audit.ChaosAuditTests.test_concurrent_resume_cancel_single_transition) ... ok
test_eight_table_concurrent_mixed_workload (test_chaos_audit.ChaosAuditTests.test_eight_table_concurrent_mixed_workload) ... ok
test_git_diff_with_spaces_keeps_the_exact_filename (test_chaos_audit.ChaosAuditTests.test_git_diff_with_spaces_keeps_the_exact_filename) ... ok
test_invalid_model_text_ends_step_before_acceptance (test_chaos_audit.ChaosAuditTests.test_invalid_model_text_ends_step_before_acceptance) ... ok
test_memory_normalization_and_source_privacy (test_chaos_audit.ChaosAuditTests.test_memory_normalization_and_source_privacy) ... ok
test_multilang_extreme_sources_preserve_budget (test_chaos_audit.ChaosAuditTests.test_multilang_extreme_sources_preserve_budget) ... ok
test_one_token_and_zero_micros_never_dispatch (test_chaos_audit.ChaosAuditTests.test_one_token_and_zero_micros_never_dispatch) ... ok
test_racing_first_writers_agree_on_model_dimension (test_chaos_audit.ChaosAuditTests.test_racing_first_writers_agree_on_model_dimension) ... ok
test_transport_vectors_and_float32_cache (test_chaos_audit.ChaosAuditTests.test_transport_vectors_and_float32_cache) ... ok
test_worker_exit_keeps_reservation_without_automatic_replay (test_chaos_audit.ChaosAuditTests.test_worker_exit_keeps_reservation_without_automatic_replay) ... ok
test_cancel_blocking_local_http_request (test_dispatcher.DispatchTests.test_cancel_blocking_local_http_request) ... ok
test_cli_models_alias_and_status (test_dispatcher.DispatchTests.test_cli_models_alias_and_status) ... ok
test_concurrent_first_open_migrates_in_wal (test_dispatcher.DispatchTests.test_concurrent_first_open_migrates_in_wal) ... ok
test_detached_cli_pool_is_shared_across_rounds (test_dispatcher.DispatchTests.test_detached_cli_pool_is_shared_across_rounds) ... ok
test_failure_and_timeout_do_not_leak_or_block_reveal (test_dispatcher.DispatchTests.test_failure_and_timeout_do_not_leak_or_block_reveal) ... ok
test_legacy_database_migrates_without_losing_patch (test_dispatcher.DispatchTests.test_legacy_database_migrates_without_losing_patch) ... ok
test_mixed_manual_collect_during_execution_and_cleanup (test_dispatcher.DispatchTests.test_mixed_manual_collect_during_execution_and_cleanup) ... ok
test_ollama_artifact_and_metrics_survive_manual_collection (test_dispatcher.DispatchTests.test_ollama_artifact_and_metrics_survive_manual_collection) ... ok
test_recovery_never_redispatches_previously_claimed_slot (test_dispatcher.DispatchTests.test_recovery_never_redispatches_previously_claimed_slot) ... ok
test_rejected_specs_and_tagged_model (test_dispatcher.DispatchTests.test_rejected_specs_and_tagged_model) ... ok
test_second_executor_cannot_recover_a_live_claim (test_dispatcher.DispatchTests.test_second_executor_cannot_recover_a_live_claim) ... ok
test_stop_worker_cancels_inflight_tasks (test_dispatcher.DispatchTests.test_stop_worker_cancels_inflight_tasks) ... ok
test_suggestion_rejects_redirected_output_directory (test_dispatcher.DispatchTests.test_suggestion_rejects_redirected_output_directory) ... ok
test_two_codex_slots_overlap_and_collect_once (test_dispatcher.DispatchTests.test_two_codex_slots_overlap_and_collect_once) ... ok
test_memory_semantic_recall_and_slice_semantic_assist_with_budget_and_cache (test_embeddings.EmbeddingAndHybridTests.test_memory_semantic_recall_and_slice_semantic_assist_with_budget_and_cache) ... ok
test_ollama_embed_batching_truncation_404_fallback_and_offline_safety (test_embeddings.EmbeddingAndHybridTests.test_ollama_embed_batching_truncation_404_fallback_and_offline_safety) ... ok
test_route_stats_confidence_tiers_and_cli_entries (test_embeddings.EmbeddingAndHybridTests.test_route_stats_confidence_tiers_and_cli_entries) ... ok
test_rrf_hybrid_ranking_and_offline_fallback (test_embeddings.EmbeddingAndHybridTests.test_rrf_hybrid_ranking_and_offline_fallback) ... ok
test_sha256_incremental_cache_zero_repeat_http_and_sensitive_scrubbing (test_embeddings.EmbeddingAndHybridTests.test_sha256_incremental_cache_zero_repeat_http_and_sensitive_scrubbing) ... ok
test_v01_four_table_upgrade_to_eight_tables_lossless (test_embeddings.EmbeddingAndHybridTests.test_v01_four_table_upgrade_to_eight_tables_lossless) ... ok
test_vector_l2_normalization_blob_codec_and_cosine_precision (test_embeddings.EmbeddingAndHybridTests.test_vector_l2_normalization_blob_codec_and_cosine_precision) ... ok
test_commit_extract_dedup_overwrite_and_cli_lifecycle (test_memory.MemoryTests.test_commit_extract_dedup_overwrite_and_cli_lifecycle) ... ok
test_extract_from_arena_winner_pipeline_and_optional_ollama (test_memory.MemoryTests.test_extract_from_arena_winner_pipeline_and_optional_ollama) ... ok
test_sensitive_redaction_and_privacy_path_blocking (test_memory.MemoryTests.test_sensitive_redaction_and_privacy_path_blocking) ... ok
test_slice_with_memory_matches_max_8_active_facts_within_budget (test_memory.MemoryTests.test_slice_with_memory_matches_max_8_active_facts_within_budget) ... ok
test_v01_four_table_upgrade_to_seven_tables_lossless (test_memory.MemoryTests.test_v01_four_table_upgrade_to_seven_tables_lossless) ... ok
test_asi_jsx_out_of_line_cpp_method_unbalanced_and_symlink_guards (test_multilang_slicer.MultiLangSlicerTests.test_asi_jsx_out_of_line_cpp_method_unbalanced_and_symlink_guards) ... ok
test_cpp_namespace_class_raw_string_and_double_colon_target (test_multilang_slicer.MultiLangSlicerTests.test_cpp_namespace_class_raw_string_and_double_colon_target) ... ok
test_js_ts_arrow_function_template_braces_dependencies_callers_and_tests (test_multilang_slicer.MultiLangSlicerTests.test_js_ts_arrow_function_template_braces_dependencies_callers_and_tests) ... ok
test_swift_struct_extension_nested_comments_raw_string_and_callers (test_multilang_slicer.MultiLangSlicerTests.test_swift_struct_extension_nested_comments_raw_string_and_callers) ... ok
test_provider_limits_and_local_weight_check (test_pipeline.BoundedRunnerTests.test_provider_limits_and_local_weight_check) ... ok
test_cancel_running_test_and_wall_timeout (test_pipeline.PipelineTests.test_cancel_running_test_and_wall_timeout) ... ok
test_cli_handoff_review_and_cleanup (test_pipeline.PipelineTests.test_cli_handoff_review_and_cleanup) ... ok
test_cost_metering_and_exact_exhaustion_skips_next_node (test_pipeline.PipelineTests.test_cost_metering_and_exact_exhaustion_skips_next_node) ... ok
test_declaration_rejects_cycles_and_unknown_parameters (test_pipeline.PipelineTests.test_declaration_rejects_cycles_and_unknown_parameters) ... ok
test_failed_test_feedback_and_fix (test_pipeline.PipelineTests.test_failed_test_feedback_and_fix) ... ok
test_first_pass_and_owned_cleanup (test_pipeline.PipelineTests.test_first_pass_and_owned_cleanup) ... ok
test_handoff_resume_after_reopen (test_pipeline.PipelineTests.test_handoff_resume_after_reopen) ... ok
test_long_failure_log_keeps_final_error_for_fix (test_pipeline.PipelineTests.test_long_failure_log_keeps_final_error_for_fix) ... ok
test_manual_wait_counts_toward_wall_deadline (test_pipeline.PipelineTests.test_manual_wait_counts_toward_wall_deadline) ... ok
test_node_timeout_halts_without_retry (test_pipeline.PipelineTests.test_node_timeout_halts_without_retry) ... ok
test_only_explicit_resume_replays_interrupted_work (test_pipeline.PipelineTests.test_only_explicit_resume_replays_interrupted_work) ... ok
test_preflight_token_cost_steps_and_retry_guards (test_pipeline.PipelineTests.test_preflight_token_cost_steps_and_retry_guards) ... ok
test_read_only_review_blocks_invalid_or_changed_handoff (test_pipeline.PipelineTests.test_read_only_review_blocks_invalid_or_changed_handoff) ... ok
test_review_backedge_once (test_pipeline.PipelineTests.test_review_backedge_once) ... ok
test_unmetered_provider_and_missing_usage_fail_closed (test_pipeline.PipelineTests.test_unmetered_provider_and_missing_usage_fail_closed) ... ok
test_v01_migration_preserves_history_and_foreign_keys (test_pipeline.PipelineTests.test_v01_migration_preserves_history_and_foreign_keys) ... ok
test_bias_changes_leader (test_router.RouterTests.test_bias_changes_leader) ... ok
test_blind_round_has_no_influence_and_probe_filters (test_router.RouterTests.test_blind_round_has_no_influence_and_probe_filters) ... ok
test_cold_start_and_empty_availability (test_router.RouterTests.test_cold_start_and_empty_availability) ... ok
test_explicit_backend_allowlist_uses_only_revealed_models (test_router.RouterTests.test_explicit_backend_allowlist_uses_only_revealed_models) ... ok
test_hierarchy_and_fractional_results (test_router.RouterTests.test_hierarchy_and_fractional_results) ... ok
test_missing_telemetry_and_local_generation_catalog (test_router.RouterTests.test_missing_telemetry_and_local_generation_catalog) ... ok
test_new_category_borrows_effort_history_without_counting_it_locally (test_router.RouterTests.test_new_category_borrows_effort_history_without_counting_it_locally) ... ok
test_one_win_and_ucb_challenger (test_router.RouterTests.test_one_win_and_ucb_challenger) ... ok
test_probe_failure_and_cli_readonly (test_router.RouterTests.test_probe_failure_and_cli_readonly) ... ok
test_exec_dispatch_uses_worktree_model_and_stdin (test_runners.CodexTests.test_exec_dispatch_uses_worktree_model_and_stdin) ... ok
test_exec_reports_timeout_and_nonzero_exit (test_runners.CodexTests.test_exec_reports_timeout_and_nonzero_exit) ... ok
test_missing_codex_skips_process (test_runners.CodexTests.test_missing_codex_skips_process) ... ok
test_probe_mac_app_fallback_runs_version_with_limits (test_runners.CodexTests.test_probe_mac_app_fallback_runs_version_with_limits) ... ok
test_review_defaults_to_uncommitted_and_supports_custom_stdin (test_runners.CodexTests.test_review_defaults_to_uncommitted_and_supports_custom_stdin) ... ok
test_spawn_error_uses_fixed_diagnostic (test_runners.CodexTests.test_spawn_error_uses_fixed_diagnostic) ... ok
test_unusable_executable_is_reported_as_unavailable (test_runners.CodexTests.test_unusable_executable_is_reported_as_unavailable) ... ok
test_generate_dispatch_uses_model_prompt_and_reports_usage (test_runners.OllamaTests.test_generate_dispatch_uses_model_prompt_and_reports_usage) ... ok
test_http_error_closes_body_and_keeps_raw_error_private (test_runners.OllamaTests.test_http_error_closes_body_and_keeps_raw_error_private) ... ok
test_offline_probe_and_generate_return_sanitized_diagnostics (test_runners.OllamaTests.test_offline_probe_and_generate_return_sanitized_diagnostics) ... ok
test_ollama_timeout_is_reported (test_runners.OllamaTests.test_ollama_timeout_is_reported) ... ok
test_probe_lists_models_and_preserves_health_fields (test_runners.OllamaTests.test_probe_lists_models_and_preserves_health_fields) ... ok
test_stream_reads_chunks_and_final_metrics (test_runners.OllamaTests.test_stream_reads_chunks_and_final_metrics) ... ok
test_truncated_stream_or_protocol_error_is_a_failure (test_runners.OllamaTests.test_truncated_stream_or_protocol_error_is_a_failure) ... ok
test_stdin_and_each_output_limit (test_runners.ProcessInputTests.test_stdin_and_each_output_limit) ... ok
test_timeout_kills_group_and_keeps_partial_output (test_runners.ProcessInputTests.test_timeout_kills_group_and_keeps_partial_output) ... ok
test_cli_health_is_read_only (test_runners.RegistryTests.test_cli_health_is_read_only) ... ok
test_registry_exposes_all_runner_types_and_probes_automated_backends (test_runners.RegistryTests.test_registry_exposes_all_runner_types_and_probes_automated_backends) ... ok
test_artifact_endpoint_redacts_before_reveal_and_cancel_endpoint (test_server.ServerIntegrationTests.test_artifact_endpoint_redacts_before_reveal_and_cancel_endpoint) ... ok
test_blind_arena_redaction_reveal_patch_ledger_and_cleanup (test_server.ServerIntegrationTests.test_blind_arena_redaction_reveal_patch_ledger_and_cleanup) ... ok
test_cli_serve_graceful_sigint_shutdown (test_server.ServerIntegrationTests.test_cli_serve_graceful_sigint_shutdown) ... ok
test_dns_rebinding_csrf_and_input_hardening (test_server.ServerIntegrationTests.test_dns_rebinding_csrf_and_input_hardening) ... ok
test_health_static_offline_purity_and_traversal_defense (test_server.ServerIntegrationTests.test_health_static_offline_purity_and_traversal_defense) ... ok
test_loopback_host_security_enforcement (test_server.ServerIntegrationTests.test_loopback_host_security_enforcement) ... ok
test_repo_inspect_and_slice_lifecycle (test_server.ServerIntegrationTests.test_repo_inspect_and_slice_lifecycle) ... ok
test_slot_specs_poll_and_server_shutdown_cancels_its_run (test_server.ServerIntegrationTests.test_slot_specs_poll_and_server_shutdown_cancels_its_run) ... ok
test_v02_arena_winner_dry_run_and_three_way_apply_guard (test_server.ServerIntegrationTests.test_v02_arena_winner_dry_run_and_three_way_apply_guard) ... ok
test_v02_multilang_slice_memory_extract_delete_and_injection_guard (test_server.ServerIntegrationTests.test_v02_multilang_slice_memory_extract_delete_and_injection_guard) ... ok
test_v02_pipeline_api_lifecycle_review_diff_guard_and_budget_halt (test_server.ServerIntegrationTests.test_v02_pipeline_api_lifecycle_review_diff_guard_and_budget_halt) ... ok
test_v02_pipeline_untrusted_patch_and_symlink_escape_defense (test_server.ServerIntegrationTests.test_v02_pipeline_untrusted_patch_and_symlink_escape_defense) ... ok
test_validation_and_error_json_contract (test_server.ServerIntegrationTests.test_validation_and_error_json_contract) ... ok
test_budget_counts_headers_and_stack_priority (test_slicer.SliceTests.test_budget_counts_headers_and_stack_priority) ... ok
test_constructor_method_and_decorator_dependencies (test_slicer.SliceTests.test_constructor_method_and_decorator_dependencies) ... ok
test_nested_decorated_target_alias_callers_and_tests (test_slicer.SliceTests.test_nested_decorated_target_alias_callers_and_tests) ... ok
test_reject_escape_and_skip_symlink (test_slicer.SliceTests.test_reject_escape_and_skip_symlink) ... ok
test_syntax_error_file_and_invalid_symbol (test_slicer.SliceTests.test_syntax_error_file_and_invalid_symbol) ... ok
test_transaction_rollback_and_reopen_aggregate (test_storage.StorageTests.test_transaction_rollback_and_reopen_aggregate) ... ok
test_changed_checkout_is_never_force_removed (test_worktree.TreeTests.test_changed_checkout_is_never_force_removed) ... ok
test_child_environment_and_separate_git_diagnostics (test_worktree.TreeTests.test_child_environment_and_separate_git_diagnostics) ... ok
test_diff_includes_committed_staged_untracked_and_preserves_index (test_worktree.TreeTests.test_diff_includes_committed_staged_untracked_and_preserves_index) ... ok
test_patch_over_limit_rejects_partial_result (test_worktree.TreeTests.test_patch_over_limit_rejects_partial_result) ... ok
test_patch_uses_pretest_files_and_no_lossy_decoding (test_worktree.TreeTests.test_patch_uses_pretest_files_and_no_lossy_decoding) ... ok
test_path_guards_and_foreign_worktree (test_worktree.TreeTests.test_path_guards_and_foreign_worktree) ... ok
test_preview_and_3way_apply_handles_merge_conflict_rollback_and_security (test_worktree.TreeTests.test_preview_and_3way_apply_handles_merge_conflict_rollback_and_security) ... ok
test_timeout_and_output_cap (test_worktree.TreeTests.test_timeout_and_output_cap) ... ok

----------------------------------------------------------------------
Ran 122 tests in 38.974s

OK
```
</details>


## 2026-11-28 — v1.0 无损合龙、智能路由卡片集成、并发复审与 v1.0.0 正式封版（feat/v1.0-release → main）

- **无损合龙与 Worktree 清理**：
  - 从 `main`（`89a17da` / `v0.3.0`）切出 `feat/v1.0-release` 并合并 Astra 的 `feat/v1.0-router-chaos`（`dd91e69`），完整保留双方全部安全加固：
    1. `alloy/embeddings.py`：统一最大嵌入维度常量 `MAX_EMBED_DIM = 16384`（兼容别名 `MAX_VECTOR_DIM`），同时保留 v0.3 的 `sanitize_for_embedding` 超长输入预截断与 v1.0 的缩放防溢出 `l2_normalize`、单位范数解码校验及跨批次模型维度一致性事务守卫；
    2. `alloy/runners/ollama_http.py`：合并保留维度边界、`OverflowError` 捕获、有限浮点数校验与全零向量拦截；
    3. `alloy/worktree.py`：在合并后全量联调中定位并修复 macOS Git（`NO_NSEC=1`）下 `shutil.copyfile` 重置临时索引副本 `mtime` 导致同秒等长文件修改偶发触发 racy-git 漏检的问题，统一升级为 `shutil.copy2` 并在三方回滚时还原原索引纳秒时间戳；
    4. `docs/ARCHITECTURE.md` & `docs/SESSION_LOG.md`：完整保留第 8、9 节全部接口契约与历史实测记录；
  - 合并验证通过后执行 `git worktree remove ~/Projects/alloy-v1-router`，确认 `git worktree list` 仅剩主目录 `~/Projects/alloy`。
- **HTTP API 挂载与生命周期加固（`alloy/server.py`）**：
  - 按 `docs/ARCHITECTURE.md` 第 9.3 节新增 `GET /api/ledger/recommend`（支持 `category` 与 `bias=balanced|quality|speed|low_cost`，非法 `bias` 返回 `400`，无候选仍返回 `200`）；冷启动未建库时使用 `nullcontext(None)` 严格零创建数据库文件，已有库时以 `Storage(..., readonly=True)` 只读打开并复用 `probe_runners(force=False)` 快照；
  - `/api/health` 版本号升级至 `1.0.0` 并同步改用只读连接读取嵌入缓存统计；修复 `AlloyHTTPServer.__init__` 端口占用异常早退时 `server_close()` 属性初始化顺序。
- **Apple HIG「智能模型路由推荐卡片」集成（`web/`）**：
  - 顶栏标题与版本徽章升级至 `v1.0`；在「效能账本」顶部新增 Apple HIG 分组卡片 **「智能模型路由推荐（Adaptive Model Router）」**，支持 iOS 分段控件实时切换 `均衡 / 质量优先 / 速度优先 / 低成本` 四种偏好并与当前类别筛选联动；
  - 并排展示「主力推荐（Recommended）」与「UCB 探索挑战者（Challenger）」的模型名、运行器、推理强度（空值显示 `默认`）、综合得分进度条、Wilson 95% 胜率下界、样本数 + 置信度胶囊及实测遥测（`null` 显示 `暂无实测`）；样本 `< 3` 时展示柔和琥珀探索提示条；
  - 新增 **「⚔️ 一键用推荐组合发起盲评」** 按钮，点击自动跳转盲评竞技场、展开创建面板并预填双候选配置（提交时仍保持后端随机洗牌盲测）。
- **开源展示升级、全量 126 项测试与双主题浏览器实测**：
  - 升级 `README.md` 至 `v1.0.0` 开源展示版（核心能力矩阵、Mermaid 系统拓扑图、`./start.command` 一键启动、CLI 速查手册与无风扇 Apple Silicon 设计哲学），全仓扫描确认零密钥、零个人隐私路径与零外网 CDN 链接；
  - 在 `tests/test_server.py` 新增冷启动零写库、4 种策略偏好切换与未揭晓盲评零泄漏 3 项集成测试，运行全量测试 **126 项 100% 通过**，并连续复跑 3 轮 `tests/test_chaos_audit.py` 并发混沌审计全部零失败：

```text
$ PATH="/opt/homebrew/bin:/usr/local/bin:$PATH" python3 -m unittest discover -s tests -v
Ran 126 tests in 40.404s

OK
```

  - 真实浏览器双主题验收：内置 `webview_browser` 因宿主 Electron 环境返回 `ISOLATED_WORLD_UNAVAILABLE` 受阻后，使用本机 Google Chrome（`--headless=new` + CDP，`1440×980 @2x`）实测浅色/深色双主题下的智能路由推荐卡片、4 策略切换与「一键用推荐组合发起盲评」预填闭环，顶栏单行 `53px` 零挤压折行，生成 4 张高清截图逐张核验通过，全程 Console 错误数为 `0`。

## 2026-11-28 — v1.0.1 实战修复：人工交接节点默认超时跟随全局墙钟预算

- **问题根因**：真机实战演练 DAG 交接流水线时发现，`Node.timeout` 统一默认 `60s`，导致 `handoff_pack` 节点未显式配置 `timeout` 时在等待人工/桌面 Agent 改码超过 60 秒即触发 `halted_timeout`。
- **最小修复**：在 `alloy/pipeline_models.py` 的 `validate()` 中，当 `runner_type == "handoff_pack"` 且未显式传入 `timeout` 时，默认继承 `min(budget.max_wall_seconds, 86400)`；显式传入 `timeout` 时仍严格尊重显式值。
- **回归验证**：在 `tests/test_pipeline.py` 新增 `test_handoff_default_timeout_follows_wall_budget_unless_overridden`，全量 127 项自动化测试通过。
