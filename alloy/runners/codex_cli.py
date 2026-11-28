"""通过本机 Codex CLI 执行候选任务或独立审阅。"""

import json
import math
import os
import re
import shutil
import time
from pathlib import Path

from ..models import EFFORTS
from ..process import run
from .base import Runner, RunnerResult, RunnerTask

CODEX_APP_BIN = (
    Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli")
    / "CodexCLI.app/Contents/MacOS/codex"
)
CODEX_MODELS = ("gpt-6.2-sol", "gpt-6.2-astra")
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def find_codex_executable() -> Path | None:
    executable = shutil.which("codex")
    if executable:
        return Path(executable).absolute()
    if CODEX_APP_BIN.is_file() and os.access(CODEX_APP_BIN, os.X_OK):
        return CODEX_APP_BIN
    return None


class CodexCliRunner(Runner):
    def __init__(self, *, timeout: float = 300, output_limit: int = 65536,
                 reasoning_effort: str | None = None):
        if not math.isfinite(timeout) or timeout <= 0 or output_limit < 1:
            raise ValueError("Codex 超时或输出上限无效")
        if reasoning_effort is not None and reasoning_effort not in EFFORTS:
            raise ValueError("不支持的推理强度")
        self.timeout = timeout
        self.output_limit = output_limit
        self.reasoning_effort = reasoning_effort

    def probe(self) -> dict:
        exe = find_codex_executable()
        health = {
            "available": False, "executable": str(exe) if exe else None,
            "version": None, "models": list(CODEX_MODELS),
            "detail": "未检测到可执行 codex CLI",
        }
        if exe is None:
            return health

        health["detail"] = "codex CLI 版本探测失败"
        try:
            output = run([str(exe), "--version"], PROJECT_ROOT, timeout=2.5, limit=4096)
        except OSError:
            return health
        if output.code == 0 and not output.timed_out:
            version = re.match(rb"codex-cli [0-9][0-9A-Za-z.+-]*(?=\s|$)", output.data)
            if version:
                health["version"] = version[0].decode("ascii")
            health.update(available=True, detail=health["version"] or "codex CLI 可执行")
        return health

    def dispatch(self, task: RunnerTask) -> RunnerResult:
        return self.exec(task.model_prompt(), task.candidate.worktree_path,
                         model=task.candidate.model_name, reasoning_effort=task.candidate.reasoning_effort)

    def exec(self, prompt: str, cwd: str | Path, *, model: str | None = None,
             reasoning_effort: str | None = None) -> RunnerResult:
        return self._invoke(
            "exec", cwd, ["--sandbox", "workspace-write", "--color", "never", "--ephemeral"],
            prompt, model, reasoning_effort,
        )

    def review(self, cwd: str | Path, *, prompt: str | None = None, model: str | None = None,
               reasoning_effort: str | None = None) -> RunnerResult:
        return self._invoke(
            "review", cwd, ["-c", 'sandbox_mode="read-only"'], prompt, model, reasoning_effort,
        )

    def _invoke(self, command: str, cwd: str | Path, flags: list[str], prompt: str | None,
                model: str | None, reasoning_effort: str | None) -> RunnerResult:
        started = time.monotonic()
        exe = find_codex_executable()
        if exe is None:
            return RunnerResult("created", exit_code=127, notes="未检测到可执行 codex CLI",
                                duration_ms=round((time.monotonic() - started) * 1000))

        argv = [str(exe), "-a", "never", command, *flags]
        effort = self.reasoning_effort if reasoning_effort is None else reasoning_effort
        if effort is not None and effort not in EFFORTS:
            raise ValueError("不支持的推理强度")
        if model is not None and (
            not isinstance(model, str)
            or not model.strip()
            or len(model) > 128
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in model)
        ):
            raise ValueError("模型参数包含非法字符")
        for key, value in (("model", model), ("model_reasoning_effort", effort)):
            if value is not None:
                argv.extend(("-c", f"{key}={json.dumps(value, ensure_ascii=False)}"))
        argv.append("--uncommitted" if prompt is None else "-")

        try:
            output = run(argv, Path(cwd), timeout=self.timeout, limit=self.output_limit,
                         separate_stderr=True, input_data=prompt.encode() if prompt is not None else None)
        except (OSError, ValueError):
            return RunnerResult("created", exit_code=127, notes="无法启动 codex CLI 或访问工作目录",
                                duration_ms=round((time.monotonic() - started) * 1000))

        if output.timed_out:
            notes = "codex CLI 执行超时"
        elif output.code:
            notes = f"codex CLI 退出码 {output.code}"
        else:
            notes = ""
        return RunnerResult(
            "created" if output.code else "running",
            duration_ms=output.duration_ms, exit_code=output.code,
            stdout=output.data.decode("utf-8", errors="replace"),
            stderr=output.stderr.decode("utf-8", errors="replace"),
            timed_out=output.timed_out, truncated=output.truncated, notes=notes,
        )
