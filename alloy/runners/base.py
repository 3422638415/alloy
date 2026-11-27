"""Runner 接收已隔离的任务；统一验收与揭晓由竞技场处理。"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from ..models import ArenaRun, CandidateSlot, RunState, SlicePack


@dataclass
class RunnerTask:
    run: ArenaRun
    candidate: CandidateSlot
    pack: SlicePack
    data_dir: Path
    collect_argv: list[str]


@dataclass
class RunnerResult:
    status: RunState
    input_tokens: int | None = None
    output_tokens: int | None = None
    est_cost_usd: float | None = None
    notes: str = ""


class Runner(ABC):
    @abstractmethod
    def dispatch(self, task: RunnerTask) -> RunnerResult:
        """在指定候选目录执行或交接任务，返回实测用量或空值。"""
