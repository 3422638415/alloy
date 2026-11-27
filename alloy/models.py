"""核心对象与可直接交付给 CLI / HTTP 层的 JSON 表示。"""

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4


def new_id() -> str:
    return uuid4().hex


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


class JsonModel:
    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)


@dataclass
class SliceRequest(JsonModel):
    repo_path: str
    targets: list[str]
    error_stack: str = ""
    max_chars: int = 32000
    token_budget: int = 8000


@dataclass
class Section(JsonModel):
    kind: Literal["target", "stack", "dependency", "caller", "test", "history"]
    source: str
    text: str
    start_line: int | None = None
    end_line: int | None = None

    def header(self) -> str:
        labels = {"target": "目标", "stack": "堆栈", "dependency": "依赖",
                  "caller": "调用点", "test": "测试", "history": "提交"}
        return f"## {labels[self.kind]} {self.source}\n\n"


@dataclass
class SlicePack(JsonModel):
    query: SliceRequest
    sections: list[Section]
    full_repo_chars: int
    sliced_chars: int
    full_repo_tokens: int
    sliced_tokens: int
    saving_ratio: float
    truncated: bool
    warnings: list[str]
    id: str = field(default_factory=new_id)
    created_at: str = field(default_factory=now)

    def to_markdown(self) -> str:
        return "\n\n".join(s.header() + s.text for s in self.sections)


RunState = Literal["created", "running", "awaiting_handoff", "evaluated", "decided", "cleaned"]


@dataclass
class ArenaRun(JsonModel):
    repo_path: str
    base_commit: str
    task_title: str
    task_prompt: str
    test_cmd: list[str]
    slice_id: str | None = None
    task_category: str = "通用"
    status: RunState = "created"
    winner_slot: str | None = None
    revealed: bool = False
    id: str = field(default_factory=new_id)
    created_at: str = field(default_factory=now)


@dataclass
class CandidateSlot(JsonModel):
    """内部调度数据，裁判端请使用 Storage 的公开查询。"""

    run_id: str
    slot_label: str
    runner_type: str
    model_name: str
    branch_name: str
    worktree_path: str
    id: str = field(default_factory=new_id)
    status: RunState = "created"
    duration_ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    est_cost_usd: float | None = None
    test_exit_code: int | None = None
    test_output: str = ""
    diff_stat: str = ""
    diff_patch: str = ""
    notes: str = ""
    first_pass_ok: bool | None = None
    retries: int = 0


@dataclass
class LedgerEntry(JsonModel):
    run_id: str
    candidate_id: str
    task_category: str
    runner_type: str
    model_name: str
    first_pass_ok: bool
    retries: int
    duration_ms: int
    total_tokens: int | None
    est_cost_usd: float | None
    verdict: Literal["win", "loss", "tie", "discard"]
    saved_tokens: int = 0
    id: str = field(default_factory=new_id)
    created_at: str = field(default_factory=now)
