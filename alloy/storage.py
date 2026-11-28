"""SQLite 存储。每个请求打开一个连接，多表状态更新使用显式事务。"""

import fcntl
import json
import re
import sqlite3
from contextlib import contextmanager, nullcontext
from pathlib import Path

from .models import ArenaRun, CandidateSlot, FACT_CATEGORIES, MAX_EMBED_DIM, LedgerEntry, ProjectFact, SlicePack, new_id, now

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

SCHEMA_STATEMENTS = (
"""CREATE TABLE IF NOT EXISTS slices (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, repo_path TEXT NOT NULL,
 query_json TEXT NOT NULL, full_repo_tokens INTEGER NOT NULL, sliced_tokens INTEGER NOT NULL,
 saving_ratio REAL NOT NULL, payload_json TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS arena_runs (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, repo_path TEXT NOT NULL, base_commit TEXT NOT NULL,
 task_title TEXT NOT NULL, task_prompt TEXT NOT NULL, test_cmd TEXT NOT NULL,
 slice_id TEXT REFERENCES slices(id), task_category TEXT NOT NULL, status TEXT NOT NULL,
 winner_slot TEXT, revealed INTEGER NOT NULL CHECK(revealed IN (0,1))
)""",
"""CREATE TABLE IF NOT EXISTS arena_candidates (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES arena_runs(id) ON DELETE CASCADE,
 slot_label TEXT NOT NULL, runner_type TEXT NOT NULL, model_name TEXT NOT NULL,
 branch_name TEXT NOT NULL, worktree_path TEXT NOT NULL, status TEXT NOT NULL,
 duration_ms INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER, est_cost_usd REAL,
 test_exit_code INTEGER, test_output TEXT NOT NULL, diff_stat TEXT NOT NULL, diff_patch BLOB NOT NULL,
 notes TEXT NOT NULL, first_pass_ok INTEGER, retries INTEGER NOT NULL,
 UNIQUE(run_id, slot_label), UNIQUE(run_id, id)
)""",
"""CREATE TABLE IF NOT EXISTS ledger_entries (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, run_id TEXT NOT NULL, candidate_id TEXT NOT NULL UNIQUE,
 task_category TEXT NOT NULL, runner_type TEXT NOT NULL, model_name TEXT NOT NULL,
 first_pass_ok INTEGER NOT NULL, retries INTEGER NOT NULL, duration_ms INTEGER NOT NULL,
 total_tokens INTEGER, est_cost_usd REAL, saved_tokens INTEGER NOT NULL, verdict TEXT NOT NULL,
 FOREIGN KEY(run_id, candidate_id) REFERENCES arena_candidates(run_id,id) ON DELETE CASCADE
)""",
"""CREATE TABLE IF NOT EXISTS pipeline_runs (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, deadline REAL NOT NULL, repo_path TEXT NOT NULL,
 base_commit TEXT NOT NULL, worktree_path TEXT NOT NULL, task TEXT NOT NULL, targets TEXT NOT NULL,
 test_cmd TEXT NOT NULL, definition TEXT NOT NULL, current_node TEXT NOT NULL, status TEXT NOT NULL,
 reason TEXT NOT NULL DEFAULT '', step_count INTEGER NOT NULL DEFAULT 0,
 total_tokens INTEGER NOT NULL DEFAULT 0, cost_micros INTEGER NOT NULL DEFAULT 0,
 retries TEXT NOT NULL DEFAULT '{}', context TEXT NOT NULL DEFAULT '', feedback TEXT NOT NULL DEFAULT '',
 cleaned INTEGER NOT NULL DEFAULT 0
)""",
"""CREATE TABLE IF NOT EXISTS pipeline_steps (
 run_id TEXT NOT NULL REFERENCES pipeline_runs(id) ON DELETE CASCADE, seq INTEGER NOT NULL,
 node_id TEXT NOT NULL, status TEXT NOT NULL, started_at REAL NOT NULL, duration_ms INTEGER,
 input_summary TEXT NOT NULL, exit_code INTEGER, input_tokens INTEGER, output_tokens INTEGER,
 charged_tokens INTEGER NOT NULL DEFAULT 0, cost_micros INTEGER NOT NULL DEFAULT 0,
 diff_stat TEXT, diff_patch BLOB, review_comments TEXT, output TEXT, outcome TEXT, artifact_path TEXT,
 PRIMARY KEY(run_id,seq)
)""",
"""CREATE TABLE IF NOT EXISTS project_facts (
 id TEXT PRIMARY KEY, repo_path TEXT NOT NULL,
 category TEXT NOT NULL CHECK(category IN ('architecture','contract','pitfall','decision')),
 key TEXT NOT NULL, summary TEXT NOT NULL, source_ref TEXT NOT NULL,
 confidence REAL NOT NULL CHECK(confidence >= 0.0 AND confidence <= 1.0),
 updated_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
 UNIQUE(repo_path, key)
)""",
"""CREATE INDEX IF NOT EXISTS idx_project_facts_repo_active
 ON project_facts(repo_path, active, updated_at DESC)""",
"""CREATE TABLE IF NOT EXISTS embedding_cache (
 content_hash TEXT NOT NULL, model_name TEXT NOT NULL,
 dim INTEGER NOT NULL CHECK(dim > 0), vector_blob BLOB NOT NULL, updated_at TEXT NOT NULL,
 PRIMARY KEY(content_hash, model_name)
)""",
"""CREATE INDEX IF NOT EXISTS idx_embedding_cache_model
 ON embedding_cache(model_name, updated_at DESC)""",
)
SCHEMA = ";\n".join(SCHEMA_STATEMENTS) + ";\n"


CANDIDATE_COLUMNS = {
    "runner_truncated": "INTEGER NOT NULL DEFAULT 0",
    "reasoning_effort": "TEXT", "artifact_path": "TEXT", "runner_stdout": "TEXT NOT NULL DEFAULT ''",
    "runner_stderr": "TEXT NOT NULL DEFAULT ''", "runner_duration_ms": "INTEGER",
    "test_duration_ms": "INTEGER", "runner_exit_code": "INTEGER", "error_message": "TEXT NOT NULL DEFAULT ''",
}


class Storage:
    def __init__(self, path=DATA_DIR / "alloy.db", *, readonly=False):
        self.path = Path(path).resolve()
        if readonly:
            self.conn = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, isolation_level=None, timeout=5)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA query_only=ON")
            return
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
                with self.transaction():
                    for statement in SCHEMA_STATEMENTS:
                        self.conn.execute(statement)
                    missing = CANDIDATE_COLUMNS.keys() - self._columns()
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

    @staticmethod
    def _confidence_tier(sample_count: int) -> str:
        if sample_count < 3:
            return "insufficient"
        if sample_count < 10:
            return "preliminary"
        return "reliable"

    def route_stats(self, task_category: str | None = None) -> list[dict]:
        """按 (task_category, runner_type, model_name) 聚合已揭晓账本路由统计与置信等级。"""
        where = "WHERE r.revealed=1"
        params: list = []
        if task_category is not None and str(task_category).strip():
            where += " AND e.task_category=?"
            params.append(str(task_category).strip())
        rows = self.conn.execute(
            f"""
            SELECT e.task_category, e.runner_type, e.model_name,
              count(*) AS sample_count,
              avg(e.first_pass_ok) AS first_pass_rate,
              avg(e.verdict='win') AS win_rate,
              avg(e.duration_ms) AS avg_duration_ms,
              avg(e.total_tokens) AS avg_tokens
            FROM ledger_entries e
            JOIN arena_runs r ON r.id=e.run_id
            {where}
            GROUP BY e.task_category, e.runner_type, e.model_name
            ORDER BY e.task_category ASC, win_rate DESC, first_pass_rate DESC,
                     sample_count DESC, e.model_name ASC
            """,
            tuple(params),
        ).fetchall()
        results: list[dict] = []
        for row in rows:
            count = int(row["sample_count"])
            avg_tokens = row["avg_tokens"]
            results.append({
                "task_category": row["task_category"],
                "runner_type": row["runner_type"],
                "model_name": row["model_name"],
                "sample_count": count,
                "first_pass_rate": round(float(row["first_pass_rate"]), 4),
                "win_rate": round(float(row["win_rate"]), 4),
                "avg_duration_ms": round(float(row["avg_duration_ms"]), 2),
                "avg_tokens": round(float(avg_tokens), 2) if avg_tokens is not None else None,
                "confidence_tier": self._confidence_tier(count),
            })
        return results

    def get_embeddings(self, content_hashes: list[str], model_name: str) -> dict[str, tuple[int, bytes]]:
        """按 (content_hash, model_name) 批量查询向量缓存。"""
        unique_hashes = list(dict.fromkeys(h for h in content_hashes if h))
        if not unique_hashes:
            return {}
        found: dict[str, tuple[int, bytes]] = {}
        chunk_size = 500
        for offset in range(0, len(unique_hashes), chunk_size):
            batch = unique_hashes[offset : offset + chunk_size]
            placeholders = ",".join("?" for _ in batch)
            rows = self.conn.execute(
                f"SELECT content_hash, dim, vector_blob FROM embedding_cache "
                f"WHERE model_name=? AND dim BETWEEN 1 AND ? AND length(vector_blob)=dim*4 "
                f"AND content_hash IN ({placeholders})",
                (model_name, MAX_EMBED_DIM, *batch),
            ).fetchall()
            for row in rows:
                found[row["content_hash"]] = (int(row["dim"]), bytes(row["vector_blob"]))
        return found

    def put_embeddings(self, records: list[tuple[str, str, int, bytes, str]]) -> int:
        """批量写入或更新向量缓存记录 (content_hash, model_name, dim, vector_blob, updated_at)。"""
        if not records:
            return 0
        dims = {}
        for _, model, dim, blob, _ in records:
            if not 1 <= dim <= MAX_EMBED_DIM or len(blob) != dim * 4 or dims.setdefault(model, dim) != dim:
                raise ValueError("嵌入向量维度无效或不一致")
        # 维度检查与整批写入共享一个写事务，两个首写者也不能选定不同维度。
        with nullcontext() if self.conn.in_transaction else self.transaction():
            for model, dim in dims.items():
                existing = self.conn.execute(
                    "SELECT dim FROM embedding_cache WHERE model_name=? AND dim BETWEEN 1 AND ? "
                    "AND length(vector_blob)=dim*4 ORDER BY updated_at DESC LIMIT 1",
                    (model, MAX_EMBED_DIM)).fetchone()
                if existing and existing[0] != dim:
                    raise ValueError("模型缓存维度已改变，请使用带版本的模型名")
            self.conn.executemany(
                """
                INSERT INTO embedding_cache (content_hash, model_name, dim, vector_blob, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(content_hash, model_name) DO UPDATE SET
                    dim=excluded.dim,
                    vector_blob=excluded.vector_blob,
                    updated_at=excluded.updated_at
                """,
                records,
            )
        return len(records)

    def embedding_cache_stats(self, model_name: str | None = None) -> dict:
        if model_name:
            row = self.conn.execute(
                "SELECT count(*) AS total, coalesce(sum(length(vector_blob)), 0) AS total_bytes "
                "FROM embedding_cache WHERE model_name=?",
                (model_name,),
            ).fetchone()
            return {"model_name": model_name, "entries": int(row["total"]), "total_bytes": int(row["total_bytes"])}
        rows = self.conn.execute(
            "SELECT model_name, count(*) AS entries, coalesce(sum(length(vector_blob)), 0) AS total_bytes "
            "FROM embedding_cache GROUP BY model_name ORDER BY model_name"
        ).fetchall()
        models = [dict(r) for r in rows]
        return {
            "entries": sum(m["entries"] for m in models),
            "total_bytes": sum(m["total_bytes"] for m in models),
            "models": models,
        }

    @staticmethod
    def _decode_fact(row) -> dict:
        item = dict(row)
        item["active"] = bool(item["active"])
        return item

    def upsert_fact(self, fact: ProjectFact) -> dict:
        """按 repo_path + key 去重覆盖更新项目事实。"""
        if not isinstance(fact, ProjectFact):
            raise ValueError("必须提供有效的 ProjectFact 对象")
        self.conn.execute(
            """
            INSERT INTO project_facts
                (id, repo_path, category, key, summary, source_ref, confidence, updated_at, active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(repo_path, key) DO UPDATE SET
                category=excluded.category,
                summary=excluded.summary,
                source_ref=excluded.source_ref,
                confidence=excluded.confidence,
                updated_at=excluded.updated_at,
                active=excluded.active
            """,
            (fact.id or new_id(), fact.repo_path, fact.category, fact.key, fact.summary,
             fact.source_ref, fact.confidence, fact.updated_at or now(), int(bool(fact.active))),
        )
        row = self._one("SELECT * FROM project_facts WHERE repo_path=? AND key=?", fact.repo_path, fact.key)
        return self._decode_fact(row)

    def get_fact(self, fact_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM project_facts WHERE id=?", (fact_id,)).fetchone()
        if row is None:
            raise ValueError("未找到指定项目记忆")
        return self._decode_fact(row)

    def list_facts(self, repo_path: str | None = None, *, category: str | None = None,
                   include_inactive: bool = False) -> list[dict]:
        clauses, params = [], []
        if repo_path is not None:
            clauses.append("repo_path=?")
            params.append(repo_path)
        if category is not None:
            if category not in FACT_CATEGORIES:
                raise ValueError(f"不支持的记忆分类：{category}")
            clauses.append("category=?")
            params.append(category)
        if not include_inactive:
            clauses.append("active=1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"SELECT * FROM project_facts {where} ORDER BY updated_at DESC, id ASC", tuple(params)
        ).fetchall()
        return [self._decode_fact(row) for row in rows]

    def prune_fact(self, fact_id: str, *, hard: bool = False) -> dict:
        """停用或物理删除一条项目记忆。默认软停用（active=0）以便审计追踪。"""
        existing = self.get_fact(fact_id)
        if hard:
            self.conn.execute("DELETE FROM project_facts WHERE id=?", (fact_id,))
            existing["active"] = False
            return existing
        ts = now()
        self.conn.execute("UPDATE project_facts SET active=0, updated_at=? WHERE id=?", (ts, fact_id))
        return self.get_fact(fact_id)
