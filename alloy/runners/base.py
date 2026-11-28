"""Runner 接收已隔离的任务；统一验收与揭晓由竞技场处理。"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

from ..models import ArenaRun, CandidateSlot, RunState, SlicePack


@dataclass
class RunnerTask:
    run: ArenaRun
    candidate: CandidateSlot
    pack: SlicePack
    data_dir: Path
    collect_argv: list[str]
    cancel_event: Event | None = None

    def model_prompt(self) -> str:
        return f"# {self.run.task_title}\n\n{self.run.task_prompt}\n\n{self.pack.to_markdown()}"


@dataclass
class RunnerResult:
    status: RunState
    input_tokens: int | None = None
    output_tokens: int | None = None
    est_cost_usd: float | None = None
    notes: str = ""
    duration_ms: int | None = None
    exit_code: int | None = None
    stdout: str = field(default="", repr=False)
    stderr: str = field(default="", repr=False)
    timed_out: bool = False
    truncated: bool = False


class Runner(ABC):
    @abstractmethod
    def dispatch(self, task: RunnerTask) -> RunnerResult:
        """在指定候选目录执行或交接任务，返回实测用量或空值。"""
