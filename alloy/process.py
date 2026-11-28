"""有界子进程管道。超时按进程组结束，持续排空输出但只保留限额字节。"""

import math
import os
import selectors
import signal
import socket
import subprocess
import tempfile
import threading
from concurrent.futures import CancelledError
from contextvars import ContextVar
from weakref import ref
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path


class Cancellation(threading.Event):
    """取消阻塞在本机 HTTP 响应头或响应体上的请求。"""

    def __init__(self):
        super().__init__()
        self._socket_lock = threading.Lock()
        self._socket = None

    def attach(self, sock):
        with self._socket_lock:
            self._socket = ref(sock)
            if self.is_set():
                self._interrupt()

    def _interrupt(self):
        sock = self._socket() if self._socket else None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def set(self):
        with self._socket_lock:
            super().set()
            self._interrupt()


# 后台线程内的 Git / 验收 / 模型子进程共享同一取消信号。
cancel_scope: ContextVar[Cancellation | None] = ContextVar("alloy_cancel", default=None)


@dataclass
class Output:
    code: int
    data: bytes
    duration_ms: int
    truncated: bool
    timed_out: bool
    stderr: bytes


def run(argv: list[str], cwd: Path, *, timeout: float, limit: int,
        git_env: dict[str, str] | None = None, separate_stderr: bool = False,
        input_data: bytes | None = None, keep_tail: bool = False) -> Output:
    if not math.isfinite(timeout) or timeout <= 0 or limit < 1 or not argv:
        raise ValueError("命令、超时或输出上限无效")
    # 仅传递定位工具链和区域设置需要的变量，避免继承凭证或 Git 重定向。
    keys = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "LANGUAGE",
            "SYSTEMROOT", "DEVELOPER_DIR", "SDKROOT")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, PYTHONDONTWRITEBYTECODE="1")
    env.update(git_env or {})
    cancel = cancel_scope.get()
    if cancel and cancel.is_set():
        raise CancelledError
    start = time.monotonic()
    data, errors = bytearray(), bytearray()
    truncated = timed_out = False
    with ExitStack() as stack:
        stdin = subprocess.DEVNULL
        if input_data is not None:
            # 避免大段输入写满管道，阻塞标准输出的排空。
            stdin = stack.enter_context(tempfile.TemporaryFile())
            stdin.write(input_data)
            stdin.seek(0)
        proc = stack.enter_context(subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if separate_stderr else subprocess.STDOUT,
            start_new_session=True,
        ))
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ, data)
                if separate_stderr:
                    selector.register(proc.stderr, selectors.EVENT_READ, errors)
                while selector.get_map():
                    remaining = start + timeout - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    if cancel and cancel.is_set():
                        raise CancelledError
                    for key, _ in selector.select(min(remaining, 0.15) if cancel else remaining):
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        room = limit - len(key.data)
                        if keep_tail:
                            key.data.extend(chunk)
                            del key.data[:max(0, len(key.data) - limit)]
                        else:
                            key.data.extend(chunk[:room])
                        truncated |= len(chunk) > room
            while proc.poll() is None:
                remaining = start + timeout - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                if cancel and cancel.is_set():
                    raise CancelledError
                try:
                    proc.wait(timeout=min(remaining, 0.15) if cancel else remaining)
                except subprocess.TimeoutExpired:
                    continue
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            # 包括提前关闭输出、留在后台的同组后代。
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)
    return Output(124 if timed_out else proc.returncode, bytes(data),
                  round((time.monotonic() - start) * 1000), truncated, timed_out, bytes(errors))


def git(cwd: Path, *args: str, limit: int = 1024 * 1024,
        git_env: dict[str, str] | None = None, input_data: bytes | None = None) -> bytes:
    output = run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                  "-c", "color.ui=false", *args], cwd, timeout=30, limit=limit, git_env=git_env,
                 separate_stderr=True, input_data=input_data)
    if output.timed_out:
        raise ValueError("Git 命令超时")
    if output.truncated:
        raise ValueError("Git 输出超过上限，本次结果未采纳")
    if output.code:
        raise ValueError("Git 操作失败：" + (output.stderr or output.data)[:2048].decode(errors="replace").strip())
    return output.data


def repo_root(path: str | Path) -> Path:
    root = Path(path).resolve(strict=True)
    if not (root / ".git").exists() or root != Path(os.fsdecode(
            git(root, "rev-parse", "--show-toplevel").rstrip(b"\n"))):
        raise ValueError("目标必须是 Git 工作区根目录")
    return root
