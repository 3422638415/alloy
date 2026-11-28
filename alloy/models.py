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
    include_memory: bool = False
    semantic_assist: bool = False
    query_hint: str = ""


@dataclass
class Section(JsonModel):
    kind: Literal["memory", "target", "stack", "dependency", "caller", "semantic", "test", "history"]
    source: str
    text: str
    start_line: int | None = None
    end_line: int | None = None

    def header(self) -> str:
        labels = {"memory": "记忆", "target": "目标", "stack": "堆栈", "dependency": "依赖",
                  "caller": "调用点", "semantic": "语义关联", "test": "测试", "history": "提交"}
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
    retrieval_meta: dict = field(default_factory=dict)

    def to_markdown(self) -> str:
        return "\n\n".join(s.header() + s.text for s in self.sections)


RunState = Literal["created", "running", "queued", "executing", "awaiting_handoff", "failed",
                   "evaluated", "decided", "cancelling", "cleaned"]

MAX_EMBED_DIM = 16384

EFFORTS = {"minimal", "low", "medium", "high", "xhigh"}


@dataclass(frozen=True)
class SlotSpec(JsonModel):
    runner_type: Literal["handoff_pack", "codex_cli", "ollama_http"]
    model_name: str
    reasoning_effort: str | None = None

    def __post_init__(self):
        if self.runner_type not in ("handoff_pack", "codex_cli", "ollama_http"):
            raise ValueError("不支持的槽位运行器")
        if not isinstance(self.model_name, str) or not self.model_name.strip():
            raise ValueError("候选模型名称不能为空")
        cleaned = self.model_name.strip()
        if len(cleaned) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ValueError("候选模型名称包含非法控制字符或超出长度限制")
        object.__setattr__(self, "model_name", cleaned)
        if self.reasoning_effort is not None and self.reasoning_effort not in EFFORTS:
            raise ValueError("不支持的推理强度")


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
    reasoning_effort: str | None = None
    artifact_path: str | None = None
    runner_stdout: str = ""
    runner_stderr: str = ""
    runner_duration_ms: int | None = None
    test_duration_ms: int | None = None
    runner_exit_code: int | None = None
    runner_truncated: bool = False
    error_message: str = ""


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


FACT_CATEGORIES = ("architecture", "contract", "pitfall", "decision")
FactCategory = Literal["architecture", "contract", "pitfall", "decision"]


@dataclass
class ProjectFact(JsonModel):
    repo_path: str
    category: FactCategory
    key: str
    summary: str
    source_ref: str
    confidence: float = 0.8
    updated_at: str = field(default_factory=now)
    active: bool = True
    id: str = field(default_factory=new_id)

    def __post_init__(self):
        if self.category not in FACT_CATEGORIES:
            raise ValueError(f"不支持的记忆分类：{self.category}")
        if not isinstance(self.key, str) or not self.key.strip():
            raise ValueError("记忆键不能为空")
        if not isinstance(self.summary, str) or not self.summary.strip():
            raise ValueError("记忆摘要不能为空")
        if not (0.0 <= float(self.confidence) <= 1.0):
            raise ValueError("记忆置信度必须在 0 与 1 之间")
        self.key = self.key.strip()
        self.summary = self.summary.strip()
        self.source_ref = (self.source_ref or "").strip()
        self.confidence = round(float(self.confidence), 4)
        self.active = bool(self.active)
