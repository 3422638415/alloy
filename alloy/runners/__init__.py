"""Runner 注册表与本机自动后端的只读探测入口。"""

from .base import Runner
from .codex_cli import CodexCliRunner
from .handoff_pack import HandoffPack
from .ollama_http import OllamaHttpRunner

RUNNERS: dict[str, type[Runner]] = {
    "codex_cli": CodexCliRunner,
    "ollama_http": OllamaHttpRunner,
    "handoff_pack": HandoffPack,
}


def probe_local_runners() -> dict[str, dict]:
    """只读取 Codex 版本和 Ollama 模型列表。交接目录由调用方配置。"""
    return {"codex_cli": CodexCliRunner().probe(), "ollama_http": OllamaHttpRunner().probe()}
