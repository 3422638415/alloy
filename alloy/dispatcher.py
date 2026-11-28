"""从持久队列领取自动槽位。每个数据目录共享一个按需退出的双线程执行器。"""

import fcntl
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import contextmanager
from pathlib import Path

from .models import ArenaRun, CandidateSlot, Section, SlicePack, SliceRequest
from .process import Cancellation, cancel_scope
from .runners import RUNNERS
from .runners.base import RunnerTask
from .storage import Storage
from .worktree import Worktrees


@contextmanager
def slot_lease(db_path, run_id, slot, *, timeout=10):
    """清理等待同一槽位的文件操作结束；持锁等待期间不占 SQLite 写事务。"""
    path = db_path.parent / "locks" / f"{run_id}.{slot}.lock"
    with path.open("a") as stream:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ValueError("任务正在停止，请稍后重试清理") from None
                time.sleep(0.05)
        yield


def _task(db, run_id, slot, cancel):
    run = ArenaRun(**db._run(run_id))
    row = db._one("SELECT * FROM arena_candidates WHERE run_id=? AND slot_label=?", run_id, slot)
    row["diff_patch"] = row["diff_patch"].decode(errors="replace")
    candidate = CandidateSlot(**row)
    data = db.get_slice(run.slice_id)
    data["query"] = SliceRequest(**data["query"])
    data["sections"] = [Section(**s) for s in data["sections"]]
    return RunnerTask(run, candidate, SlicePack(**data), db.path.parent, [], cancel)


def _fail(db, run_id, slot, message):
    with db.transaction():
        db.conn.execute("UPDATE arena_candidates SET status='failed',error_message=? "
                        "WHERE run_id=? AND slot_label=? AND status IN ('queued','executing')",
                        (message, run_id, slot))
        db.refresh_status(run_id)


def _check_claim(db, run_id, slot, cancel):
    if cancel.is_set() or not db.conn.execute("""
        SELECT 1 FROM arena_candidates c JOIN arena_runs r ON r.id=c.run_id
        WHERE c.run_id=? AND c.slot_label=? AND c.status='executing' AND r.status='running'
    """, (run_id, slot)).fetchone():
        raise CancelledError


def _store_result(db, task, result):
    candidate = task.candidate
    run_id, slot = candidate.run_id, candidate.slot_label
    error = ""
    state = "executing"
    artifact = None
    if result.timed_out or result.exit_code == 124:
        state, error = "failed", "执行超时"
    elif result.exit_code != 0 or result.status != "running":
        state, error = "failed", "执行失败"
    elif candidate.runner_type == "ollama_http":
        state = "awaiting_handoff"

    try:
        with db.transaction():
            _check_claim(db, run_id, slot, task.cancel_event)
            if state == "awaiting_handoff":
                folder = task.data_dir / "outputs" / run_id
                if folder.resolve() != folder:
                    raise ValueError("建议文件目录包含符号链接")
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / f"{slot}.md"
                with path.open("x", encoding="utf-8") as stream:
                    artifact = path
                    stream.write(result.stdout)
            db.conn.execute("""
              UPDATE arena_candidates SET status=?,input_tokens=?,output_tokens=?,est_cost_usd=?,
                duration_ms=coalesce(?,0),runner_duration_ms=?,runner_exit_code=?,runner_stdout=?,
                runner_stderr=?,notes=?,artifact_path=?,error_message=?,runner_truncated=?
              WHERE run_id=? AND slot_label=?
            """, (state, result.input_tokens, result.output_tokens, result.est_cost_usd,
                  result.duration_ms, result.duration_ms, result.exit_code, result.stdout,
                  result.stderr, result.notes, str(artifact) if artifact else None, error,
                  result.truncated, run_id, slot))
            db.refresh_status(run_id)
    except BaseException:
        if artifact is not None:
            artifact.unlink(missing_ok=True)
        raise
    return state


def _execute(db_path, run_id, slot, cancel):
    try:
        with Storage(db_path) as db, slot_lease(db_path, run_id, slot):
            with db.transaction():
                claimed = db.conn.execute("""
                  UPDATE arena_candidates SET status='executing' WHERE run_id=? AND slot_label=?
                  AND status='queued' AND EXISTS (SELECT 1 FROM arena_runs WHERE id=? AND status='running')
                """, (run_id, slot, run_id)).rowcount
            if not claimed:
                return
            token = cancel_scope.set(cancel)
            try:
                task = _task(db, run_id, slot, cancel)
                run, candidate = task.run, task.candidate
                trees = Worktrees(run.repo_path)
                path = trees._owned(run_id, slot, run.base_commit)
                if path is None or not path.is_dir() or path != Path(candidate.worktree_path):
                    raise ValueError("候选工作区无效")
                result = RUNNERS[candidate.runner_type]().dispatch(task)
                if _store_result(db, task, result) == "executing":
                    snapshot = trees.collect(run_id, slot, run.base_commit, run.test_cmd)
                    with db.transaction():
                        _check_claim(db, run_id, slot, cancel)
                        db.record_collection(run_id, slot, snapshot)
            except CancelledError:
                _fail(db, run_id, slot, "执行已取消")
            except TimeoutError:
                _fail(db, run_id, slot, "执行超时")
            except Exception:
                # 外部异常可能携带命令、提示词或认证数据，不转存异常文本。
                _fail(db, run_id, slot, "执行或验收失败")
            finally:
                cancel_scope.reset(token)
    except Exception:
        try:
            with Storage(db_path) as fallback_db:
                _fail(fallback_db, run_id, slot, "执行或验收失败")
        except Exception:
            pass


class Dispatcher:
    def __init__(self, db_path):
        self.path = Path(db_path)
        self.stopping = threading.Event()

    def stop(self):
        self.stopping.set()

    def drain(self):
        with _ownership(self.path) as owner:
            if owner is not None:
                self._drain_owned()

    def _drain_owned(self):
        from .pipeline import Pipeline, execute_step
        active = {}
        with Storage(self.path) as db, ThreadPoolExecutor(max_workers=2, thread_name_prefix="alloy") as pool:
            # 持有唯一执行器租约；异常中断的任务不能再次自动执行或重复计费。
            stale = db.conn.execute("SELECT run_id,slot_label FROM arena_candidates WHERE status='executing'").fetchall()
            for rid, slot in stale:
                _fail(db, rid, slot, "上次执行已中断")
            pipelines = Pipeline(db)
            for row in db.conn.execute("SELECT id FROM pipeline_runs WHERE status='running'").fetchall():
                pipelines._stop(row["id"], "interrupted", "上次执行中断，检查工作区后手动恢复")
            while True:
                for overdue in db.conn.execute(
                    "SELECT id FROM pipeline_runs WHERE status IN ('queued','running') AND deadline<=?", (time.time(),)
                ).fetchall():
                    pipelines._stop(overdue["id"], "halted_timeout", "超过全局墙钟上限")
                for job, (future, event) in list(active.items()):
                    if future.done():
                        try:
                            future.result()
                        except Exception:
                            pass
                        del active[job]
                    elif job[1] is None:
                        if self.stopping.is_set() or not db.conn.execute(
                                "SELECT 1 FROM pipeline_runs WHERE id=? AND status IN ('running','queued')",
                                (job[0],)).fetchone():
                            event.set()
                    elif self.stopping.is_set() or not db.conn.execute("""
                        SELECT 1 FROM arena_candidates c JOIN arena_runs r ON r.id=c.run_id
                        WHERE c.run_id=? AND c.slot_label=? AND c.status IN ('queued','executing')
                        AND r.status='running'
                    """, job).fetchone():
                        event.set()
                if self.stopping.is_set():
                    for row in db.conn.execute("SELECT id FROM pipeline_runs WHERE status IN ('queued','running')").fetchall():
                        pipelines._stop(row["id"], "cancelled", "调度器停止")
                    for rid, slot in db.conn.execute("SELECT run_id,slot_label FROM arena_candidates WHERE status='queued'").fetchall():
                        _fail(db, rid, slot, "派发已停止")
                elif len(active) < 2:
                    rows = db.conn.execute("""
                      SELECT c.run_id,c.slot_label,r.created_at FROM arena_candidates c JOIN arena_runs r ON r.id=c.run_id
                      WHERE c.status='queued' AND r.status='running'
                      UNION ALL SELECT id,NULL,created_at FROM pipeline_runs WHERE status='queued'
                      ORDER BY 3,2 LIMIT 4
                    """).fetchall()
                    for row in rows:
                        key = tuple(row[:2])
                        if key not in active and len(active) < 2:
                            event = Cancellation()
                            if key[1] is None:
                                future = pool.submit(execute_step, self.path, key[0], event)
                            else:
                                future = pool.submit(_execute, self.path, *key, event)
                            active[key] = future, event
                if not active:
                    return
                wait([f for f, _ in active.values()], timeout=0.1, return_when=FIRST_COMPLETED)


_WORKERS_LOCK = threading.Lock()
_WORKERS: dict[Path, list[subprocess.Popen]] = {}


def _reap(resolved_db: Path, child: subprocess.Popen):
    while child.poll() is None:
        try:
            child.wait(timeout=60)
        except subprocess.TimeoutExpired:
            continue
    with _WORKERS_LOCK:
        items = _WORKERS.get(resolved_db)
        if items and child in items:
            items.remove(child)


@contextmanager
def _ownership(db_path):
    folder = db_path.parent / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "dispatcher.lock").open("a") as owner:
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            yield owner


def start_worker(db_path):
    """先获取唯一租约再传给子进程；CLI 退出不会关闭后台任务的标准流。"""
    resolved = Path(db_path).resolve()
    with _ownership(resolved) as owner:
        if owner is None:
            return
        env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "DEVELOPER_DIR", "SDKROOT")
               if k in os.environ}
        child = subprocess.Popen(
            [sys.executable, "-m", "alloy.dispatcher", str(resolved), str(owner.fileno())],
            cwd=Path(__file__).resolve().parents[1], pass_fds=(owner.fileno(),),
            start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=env)
        with _WORKERS_LOCK:
            _WORKERS.setdefault(resolved, []).append(child)
        threading.Thread(target=_reap, args=(resolved, child), daemon=True).start()


def stop_workers(db_path, *, timeout: float = 5.0) -> None:
    """优雅终止并回收由当前进程派生的后台 Dispatcher 子进程及其线程池。"""
    resolved = Path(db_path).resolve()
    with _WORKERS_LOCK:
        procs = [p for p in _WORKERS.get(resolved, []) if p.poll() is None]
    for proc in procs:
        try:
            proc.terminate()
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + max(0.2, timeout)
    for proc in procs:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            proc.wait(timeout=2)


def main():
    path, fd = Path(sys.argv[1]), int(sys.argv[2])
    worker = Dispatcher(path)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: worker.stop())
    try:
        worker._drain_owned()
    finally:
        os.close(fd)
    # 释放租约后复查，覆盖生产者在最后一次空队列查询之后入队的窗口。
    with Storage(path) as db:
        if db.conn.execute("SELECT 1 FROM arena_candidates c JOIN arena_runs r ON r.id=c.run_id "
                           "WHERE c.status='queued' AND r.status='running' UNION ALL "
                           "SELECT 1 FROM pipeline_runs WHERE status='queued' LIMIT 1").fetchone():
            start_worker(path)


if __name__ == "__main__":
    main()
