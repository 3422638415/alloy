-- v0.1.0（3f5879e）四张表的实际建库结果。
BEGIN TRANSACTION;
CREATE TABLE arena_candidates (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES arena_runs(id) ON DELETE CASCADE,
 slot_label TEXT NOT NULL, runner_type TEXT NOT NULL, model_name TEXT NOT NULL,
 branch_name TEXT NOT NULL, worktree_path TEXT NOT NULL, status TEXT NOT NULL,
 duration_ms INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER, est_cost_usd REAL,
 test_exit_code INTEGER, test_output TEXT NOT NULL, diff_stat TEXT NOT NULL, diff_patch BLOB NOT NULL,
 notes TEXT NOT NULL, first_pass_ok INTEGER, retries INTEGER NOT NULL, artifact_path TEXT, error_message TEXT NOT NULL DEFAULT '', reasoning_effort TEXT, runner_duration_ms INTEGER, runner_exit_code INTEGER, runner_stderr TEXT NOT NULL DEFAULT '', runner_stdout TEXT NOT NULL DEFAULT '', runner_truncated INTEGER NOT NULL DEFAULT 0, test_duration_ms INTEGER,
 UNIQUE(run_id, slot_label), UNIQUE(run_id, id)
);
CREATE TABLE arena_runs (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, repo_path TEXT NOT NULL, base_commit TEXT NOT NULL,
 task_title TEXT NOT NULL, task_prompt TEXT NOT NULL, test_cmd TEXT NOT NULL,
 slice_id TEXT REFERENCES slices(id), task_category TEXT NOT NULL, status TEXT NOT NULL,
 winner_slot TEXT, revealed INTEGER NOT NULL CHECK(revealed IN (0,1))
);
CREATE TABLE ledger_entries (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, run_id TEXT NOT NULL, candidate_id TEXT NOT NULL UNIQUE,
 task_category TEXT NOT NULL, runner_type TEXT NOT NULL, model_name TEXT NOT NULL,
 first_pass_ok INTEGER NOT NULL, retries INTEGER NOT NULL, duration_ms INTEGER NOT NULL,
 total_tokens INTEGER, est_cost_usd REAL, saved_tokens INTEGER NOT NULL, verdict TEXT NOT NULL,
 FOREIGN KEY(run_id, candidate_id) REFERENCES arena_candidates(run_id,id) ON DELETE CASCADE
);
CREATE TABLE slices (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, repo_path TEXT NOT NULL,
 query_json TEXT NOT NULL, full_repo_tokens INTEGER NOT NULL, sliced_tokens INTEGER NOT NULL,
 saving_ratio REAL NOT NULL, payload_json TEXT NOT NULL
);
COMMIT;
