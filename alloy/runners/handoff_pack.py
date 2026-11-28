"""为桌面端生成独立 JSON 交接包，回收调用与 CLI 共用入口。"""

import json
import shlex

from .base import Runner, RunnerResult, RunnerTask


class HandoffPack(Runner):
    def dispatch(self, task: RunnerTask) -> RunnerResult:
        folder = task.data_dir / "handoffs" / task.run.id
        if folder.resolve() != folder:
            raise ValueError("交接包目录包含符号链接")
        folder.mkdir(parents=True, exist_ok=True)
        slot = task.candidate.slot_label
        path = folder / f"{slot}.json"
        payload = {
            "run_id": task.run.id, "slot_label": slot, "model_name": task.candidate.model_name,
            "task_title": task.run.task_title, "task_prompt": task.run.task_prompt,
            "base_commit": task.run.base_commit, "worktree_path": task.candidate.worktree_path,
            "test_cmd": task.run.test_cmd, "slice": task.pack.to_markdown(),
            "collect_argv": task.collect_argv, "collect_command": shlex.join(task.collect_argv),
            "instructions": "在指定工作区完成修改，然后执行 collect_command 回收改动并验收。",
        }
        if task.candidate.reasoning_effort is not None:
            payload["reasoning_effort"] = task.candidate.reasoning_effort
        with path.open("x", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        return RunnerResult("awaiting_handoff")
