"""SQLite 存储。每个请求打开一个连接，多表状态更新使用显式事务。"""

import fcntl
import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .models import ArenaRun, CandidateSlot, LedgerEntry, SlicePack

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

SCHEMA = """
CREATE TABLE IF NOT EXISTS slices (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, repo_path TEXT NOT NULL,
 query_json TEXT NOT NULL, full_repo_tokens INTEGER NOT NULL, sliced_tokens INTEGER NOT NULL,
 saving_ratio REAL NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS arena_runs (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, repo_path TEXT NOT NULL, base_commit TEXT NOT NULL,
 task_title TEXT NOT NULL, task_prompt TEXT NOT NULL, test_cmd TEXT NOT NULL,
 slice_id TEXT REFERENCES slices(id), task_category TEXT NOT NULL, status TEXT NOT NULL,
 winner_slot TEXT, revealed INTEGER NOT NULL CHECK(revealed IN (0,1))
);
CREATE TABLE IF NOT EXISTS arena_candidates (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES arena_runs(id) ON DELETE CASCADE,
 slot_label TEXT NOT NULL, runner_type TEXT NOT NULL, model_name TEXT NOT NULL,
 branch_name TEXT NOT NULL, worktree_path TEXT NOT NULL, status TEXT NOT NULL,
 duration_ms INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER, est_cost_usd REAL,
 test_exit_code INTEGER, test_output TEXT NOT NULL, diff_stat TEXT NOT NULL, diff_patch BLOB NOT NULL,
 notes TEXT NOT NULL, first_pass_ok INTEGER, retries INTEGER NOT NULL,
 UNIQUE(run_id, slot_label), UNIQUE(run_id, id)
);
CREATE TABLE IF NOT EXISTS ledger_entries (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, run_id TEXT NOT NULL, candidate_id TEXT NOT NULL UNIQUE,
 task_category TEXT NOT NULL, runner_type TEXT NOT NULL, model_name TEXT NOT NULL,
 first_pass_ok INTEGER NOT NULL, retries INTEGER NOT NULL, duration_ms INTEGER NOT NULL,
 total_tokens INTEGER, est_cost_usd REAL, saved_tokens INTEGER NOT NULL, verdict TEXT NOT NULL,
 FOREIGN KEY(run_id, candidate_id) REFERENCES arena_candidates(run_id,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS pipeline_runs (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, deadline REAL NOT NULL, repo_path TEXT NOT NULL,
 base_commit TEXT NOT NULL, worktree_path TEXT NOT NULL, task TEXT NOT NULL, targets TEXT NOT NULL,
 test_cmd TEXT NOT NULL, definition TEXT NOT NULL, current_node TEXT NOT NULL, status TEXT NOT NULL,
 reason TEXT NOT NULL DEFAULT '', step_count INTEGER NOT NULL DEFAULT 0,
 total_tokens INTEGER NOT NULL DEFAULT 0, cost_micros INTEGER NOT NULL DEFAULT 0,
 retries TEXT NOT NULL DEFAULT '{}', context TEXT NOT NULL DEFAULT '', feedback TEXT NOT NULL DEFAULT '',
 cleaned INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pipeline_steps (
 run_id TEXT NOT NULL REFERENCES pipeline_runs(id) ON DELETE CASCADE, seq INTEGER NOT NULL,
 node_id TEXT NOT NULL, status TEXT NOT NULL, started_at REAL NOT NULL, duration_ms INTEGER,
 input_summary TEXT NOT NULL, exit_code INTEGER, input_tokens INTEGER, output_tokens INTEGER,
 charged_tokens INTEGER NOT NULL DEFAULT 0, cost_micros INTEGER NOT NULL DEFAULT 0,
 diff_stat TEXT, diff_patch BLOB, review_comments TEXT, output TEXT, outcome TEXT, artifact_path TEXT,
 PRIMARY KEY(run_id,seq)
);
"""


CANDIDATE_COLUMNS = {
    "runner_truncated": "INTEGER NOT NULL DEFAULT 0",
    "reasoning_effort": "TEXT", "artifact_path": "TEXT", "runner_stdout": "TEXT NOT NULL DEFAULT ''",
    "runner_stderr": "TEXT NOT NULL DEFAULT ''", "runner_duration_ms": "INTEGER",
    "test_duration_ms": "INTEGER", "runner_exit_code": "INTEGER", "error_message": "TEXT NOT NULL DEFAULT ''",
}


class Storage:
    def __init__(self, path=DATA_DIR / "alloy.db"):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        try:
            # 首次切换 WAL 时 SQLite 可能直接返回 BUSY；所有进程按同一顺序初始化。
            lock_path = self.path.with_name(self.path.name + ".schema.lock")
            with lock_path.open("a") as schema_lock:
                fcntl.flock(schema_lock, fcntl.LOCK_EX)
                self.conn.execute("PRAGMA journal_mode=WAL")
                self.conn.executescript(SCHEMA)
                missing = CANDIDATE_COLUMNS.keys() - self._columns()
                if missing:
                    with self.transaction():
                        for name in sorted(missing):
                            self.conn.execute(f"ALTER TABLE arena_candidates ADD COLUMN {name} {CANDIDATE_COLUMNS[name]}")
        except BaseException:
            self.conn.close()
            raise

    def _columns(self):
        return {row["name"] for row in self.conn.execute("PRAGMA table_info(arena_candidates)")}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.conn.close()

    @contextmanager
    def transaction(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def _put(self, table, values):
        # 标识符仅来自内部常量与模型字段，数据统一绑定参数。
        columns = ", ".join(values)
        params = ", ".join("?" for _ in values)
        update = ", ".join(f"{k}=excluded.{k}" for k in values if k != "id")
        self.conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({params}) "
                          f"ON CONFLICT(id) DO UPDATE SET {update}", tuple(values.values()))

    def _one(self, sql, *params):
        row = self.conn.execute(sql, params).fetchone()
        if row is None:
            raise ValueError("未找到指定记录")
        return dict(row)

    def save_slice(self, pack: SlicePack):
        self._put("slices", dict(id=pack.id, created_at=pack.created_at, repo_path=pack.query.repo_path,
                                 query_json=pack.query.to_json(), full_repo_tokens=pack.full_repo_tokens,
                                 sliced_tokens=pack.sliced_tokens, saving_ratio=pack.saving_ratio,
                                 payload_json=pack.to_json()))

    def get_slice(self, slice_id):
        return json.loads(self._one("SELECT payload_json FROM slices WHERE id=?", slice_id)["payload_json"])

    def list_slices(self):
        return [dict(row) for row in self.conn.execute(
            "SELECT id,created_at,repo_path,full_repo_tokens,sliced_tokens,saving_ratio "
            "FROM slices ORDER BY created_at DESC,id")]

    def delete_slice(self, slice_id):
        self.conn.execute("DELETE FROM slices WHERE id=?", (slice_id,))

    def save_run(self, run: ArenaRun):
        values = run.to_dict()
        values["test_cmd"] = json.dumps(run.test_cmd, ensure_ascii=False)
        self._put("arena_runs", values)

    def save_candidate(self, candidate: CandidateSlot):
        values = candidate.to_dict()
        values["diff_patch"] = candidate.diff_patch.encode()
        self._put("arena_candidates", values)

    def save_entry(self, entry: LedgerEntry):
        self._put("ledger_entries", entry.to_dict())

    def delete_run(self, run_id):
        run = self._run(run_id)
        if run["status"] != "cleaned":
            raise ValueError("删除轮次前请先清理工作区")
        self.conn.execute("DELETE FROM arena_runs WHERE id=?", (run_id,))

    def delete_candidate(self, run_id, slot):
        if self._run(run_id)["status"] != "cleaned":
            raise ValueError("删除槽位前请先清理工作区")
        self.conn.execute("DELETE FROM arena_candidates WHERE run_id=? AND slot_label=?", (run_id, slot))

    def delete_entry(self, entry_id):
        self.conn.execute("DELETE FROM ledger_entries WHERE id=?", (entry_id,))

    def _run(self, run_id):
        row = self._one("SELECT * FROM arena_runs WHERE id=?", run_id)
        return self._decode_run(row)

    @staticmethod
    def _decode_run(row):
        row = dict(row)
        row["test_cmd"] = json.loads(row["test_cmd"])
        row["revealed"] = bool(row["revealed"])
        return row

    def _identity_pattern(self, run_id):
        rows = self.conn.execute("SELECT model_name,runner_type,reasoning_effort FROM arena_candidates WHERE run_id=?",
                                 (run_id,))
        keywords = {"codex_cli", "ollama_http", "handoff_pack", "codex", "ollama", "openai",
                    "gemini", "antigravity", "gpt", "qwen", "codexcli", "claude", "anthropic", "deepseek", "llama"}
        names = sorted(keywords | {name for row in rows for name in row if name}, key=len, reverse=True)
        return re.compile("|".join(map(re.escape, names)) + r"|\bcli\b", re.IGNORECASE)

    @staticmethod
    def _public(row, revealed, identities):
        row = dict(row)
        if not revealed:
            for name in ("model_name", "runner_type", "reasoning_effort", "runner_stdout", "runner_stderr", "notes"):
                row.pop(name)
        row["diff_patch"] = row["diff_patch"].decode(errors="replace")
        row["runner_truncated"] = bool(row["runner_truncated"])
        if identities:
            for key in ("test_output", "diff_stat", "diff_patch", "error_message", "worktree_path", "branch_name"):
                row[key] = identities.sub("〔已隐藏〕", row[key])
            if row["artifact_path"]:
                row["artifact_path"] = identities.sub("〔已隐藏〕", row["artifact_path"])
        row["execution_summary"] = row["error_message"] or {
            "queued": "等待执行", "executing": "执行中", "awaiting_handoff": "等待人工回收",
            "evaluated": "验收完成", "decided": "已裁决", "cleaned": "已清理",
        }.get(row["status"], "准备中")
        if row["first_pass_ok"] is not None:
            row["first_pass_ok"] = bool(row["first_pass_ok"])
        return row

    def _public_run(self, row):
        identities = None if row["revealed"] else self._identity_pattern(row["id"])
        if identities:
            for key in ("task_title", "task_prompt", "task_category"):
                row[key] = identities.sub("〔已隐藏〕", row[key])
            row["repo_path"] = identities.sub("〔已隐藏〕", row["repo_path"])
            row["test_cmd"] = [identities.sub("〔已隐藏〕", arg) for arg in row["test_cmd"]]
        return row, identities

    def get_run(self, run_id):
        if self.conn.in_transaction:
            return self._run_detail(run_id)
        self.conn.execute("BEGIN")
        try:
            return self._run_detail(run_id)
        finally:
            self.conn.rollback()

    def _run_detail(self, run_id):
        run, identities = self._public_run(self._run(run_id))
        run["candidates"] = [self._public(row, run["revealed"], identities) for row in self.conn.execute(
            "SELECT * FROM arena_candidates WHERE run_id=? ORDER BY slot_label", (run_id,))]
        return run

    def list_runs(self):
        return [self._public_run(self._decode_run(row))[0] for row in self.conn.execute(
            "SELECT * FROM arena_runs ORDER BY created_at DESC,id")]

    def get_candidate(self, run_id, slot):
        run = self._run(run_id)
        row = self._one("SELECT * FROM arena_candidates WHERE run_id=? AND slot_label=?", run_id, slot)
        return self._public(row, run["revealed"], None if run["revealed"] else self._identity_pattern(run_id))

    def record_collection(self, run_id, slot, result):
        self.conn.execute("""
          UPDATE arena_candidates SET status='evaluated',duration_ms=coalesce(runner_duration_ms,?),test_duration_ms=?,test_exit_code=?,
            test_output=?,diff_stat=?,diff_patch=?,first_pass_ok=coalesce(first_pass_ok,?),
            retries=retries+(test_exit_code IS NOT NULL) WHERE run_id=? AND slot_label=?
        """, (result.duration_ms, result.duration_ms, result.test_exit_code, result.test_output, result.diff_stat,
              result.patch, result.test_exit_code == 0, run_id, slot))
        self.refresh_status(run_id)

    def refresh_status(self, run_id):
        states = {r[0] for r in self.conn.execute("SELECT status FROM arena_candidates WHERE run_id=?", (run_id,))}
        if states & {"queued", "executing"}:
            status = "running"
        elif "awaiting_handoff" in states:
            status = "awaiting_handoff"
        elif "failed" in states:
            status = "failed"
        else:
            status = "evaluated"
        self.conn.execute("UPDATE arena_runs SET status=? WHERE id=? AND status NOT IN "
                          "('cancelling','cleaned','decided')", (status, run_id))

    def list_entries(self):
        return [dict(row) for row in self.conn.execute("""
          SELECT e.* FROM ledger_entries e JOIN arena_runs r ON r.id=e.run_id
          WHERE r.revealed=1 ORDER BY e.created_at,e.id
        """)]

    def ledger_summary(self):
        return [dict(row) for row in self.conn.execute("""
          SELECT e.model_name,e.task_category,count(*) AS entries,
            avg(e.first_pass_ok) AS first_pass_rate,avg(e.verdict='win') AS win_rate,
            avg(e.duration_ms) AS avg_duration_ms,sum(e.saved_tokens) AS saved_tokens,
            sum(e.total_tokens) AS total_tokens,sum(e.est_cost_usd) AS est_cost_usd
          FROM ledger_entries e JOIN arena_runs r ON r.id=e.run_id WHERE r.revealed=1
          GROUP BY e.model_name,e.task_category ORDER BY e.model_name,e.task_category
        """)]
