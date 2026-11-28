"""调用本机 Ollama，生成建议并归一化返回的用量。"""

import json
import math
import time
import urllib.request
from collections.abc import Callable
from http.client import HTTPException, HTTPConnection
from urllib.error import HTTPError, URLError

from ..process import cancel_scope
from .base import Runner, RunnerResult, RunnerTask

BASE_URL = "http://127.0.0.1:11434"
MAX_RESPONSE_BYTES = 1024 * 1024


class _Connection(HTTPConnection):
    def connect(self):
        super().connect()
        cancel = cancel_scope.get()
        if cancel is not None:
            cancel.attach(self.sock)


class _LocalHTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_Connection, req)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 提示词与探测请求只发往回环地址。
        return None


class _ProtocolError(ValueError):
    pass


def _decode(raw: bytes) -> dict:
    if len(raw) > MAX_RESPONSE_BYTES:
        raise _ProtocolError("Ollama 响应超过大小上限")
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        raise _ProtocolError("Ollama 返回无效 JSON") from None
    if not isinstance(payload, dict):
        raise _ProtocolError("Ollama 响应格式无效")
    if "error" in payload:
        raise _ProtocolError("Ollama 返回错误，请检查模型或服务状态")
    return payload


def _error_detail(exc: Exception) -> tuple[int, str]:
    if isinstance(exc, HTTPError):
        exc.close()
        return 1, f"Ollama 请求失败（HTTP {exc.code}）"
    if isinstance(exc, TimeoutError) or (
        isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError)
    ):
        return 124, "Ollama 请求超时"
    if isinstance(exc, _ProtocolError):
        return 1, str(exc)
    return 1, "未连接到本机 Ollama，请确认服务已启动"


def _metric(payload: dict, key: str) -> int | None:
    value = payload.get(key)
    return value if type(value) is int and value >= 0 else None


class OllamaHttpRunner(Runner):
    def __init__(self, *, timeout: float = 300, output_limit: int = 65536):
        if not math.isfinite(timeout) or timeout <= 0 or output_limit < 1:
            raise ValueError("Ollama 超时或输出上限无效")
        self.timeout = timeout
        self.output_limit = output_limit
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(), _LocalHTTP())

    def probe(self) -> dict:
        req = urllib.request.Request(f"{BASE_URL}/api/tags", method="GET")
        details = []
        try:
            with self.opener.open(req, timeout=1.5) as response:
                models = _decode(response.read(MAX_RESPONSE_BYTES + 1)).get("models")
            if not isinstance(models, list):
                raise _ProtocolError("Ollama 模型列表格式无效")
        except (OSError, HTTPException, _ProtocolError) as exc:
            available = False
            _, detail = _error_detail(exc)
        else:
            for item in models:
                if not isinstance(item, dict):
                    continue
                name = item.get("name") or item.get("model")
                if not isinstance(name, str) or not name:
                    continue
                info = item.get("details")
                info = info if isinstance(info, dict) else {}
                details.append({
                    "name": name, "parameter_size": info.get("parameter_size"),
                    "quantization_level": info.get("quantization_level"), "runner": info.get("runner"),
                    "capabilities": item.get("capabilities") or [],
                })
            available = True
            detail = f"在线（{len(details)} 个本地模型）"

        names = [item["name"] for item in details]
        return {
            "available": available, "endpoint": BASE_URL, "models": names,
            "model_details": details, "detail": detail,
            "has_qwen": any(name.startswith("qwen3.5") for name in names),
            "has_bge": any(name.startswith("bge-m3") for name in names),
        }

    def dispatch(self, task: RunnerTask) -> RunnerResult:
        return self.generate(task.model_prompt(), task.candidate.model_name)

    def generate_bounded(self, prompt, model, *, context_limit, output_limit, reasoning_effort=None):
        """流水线只向具有本地权重的模型发送一次有界 JSON 生成请求。"""
        if not (1 <= output_limit <= 8192 and output_limit < context_limit <= 32768):
            raise ValueError("模型上下文或生成上限无效")
        req = urllib.request.Request(f"{BASE_URL}/api/show", json.dumps({"model": model}).encode(),
                                     headers={"Content-Type": "application/json"})
        with self.opener.open(req, timeout=self.timeout) as response:
            info = _decode(response.read(MAX_RESPONSE_BYTES + 1))
        if info.get("remote_host") or info.get("remote_model") or not info.get("model_info"):
            raise ValueError("无法确认模型使用本机权重")
        options = {"options": {"num_ctx": context_limit, "num_predict": output_limit}, "format": "json"}
        if reasoning_effort:
            options["think"] = reasoning_effort
        return self._generate(prompt, model, False, None, options)

    def generate(self, prompt: str, model: str, *, stream: bool = False,
                 on_chunk: Callable[[str], None] | None = None) -> RunnerResult:
        """返回建议文本。流式回调接收实际保留的每段文本。"""
        if on_chunk is not None and not stream:
            raise ValueError("on_chunk 仅适用于流式生成")

        return self._generate(prompt, model, stream, on_chunk, {})

    def _generate(self, prompt, model, stream, on_chunk, options):
        body = json.dumps({"prompt": prompt, "model": model, "stream": stream, **options}).encode("utf-8")
        req = urllib.request.Request(f"{BASE_URL}/api/generate", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        started = time.monotonic()
        data = bytearray()
        truncated = False
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                while True:
                    if time.monotonic() - started >= self.timeout:
                        raise TimeoutError
                    if stream:
                        raw = response.readline(MAX_RESPONSE_BYTES + 1)
                        if not raw:
                            raise _ProtocolError("Ollama 响应在生成完成前中断")
                        if not raw.strip():
                            continue
                    else:
                        raw = response.read(MAX_RESPONSE_BYTES + 1)

                    if time.monotonic() - started >= self.timeout:
                        raise TimeoutError
                    payload = _decode(raw)
                    chunk = payload.get("response", "")
                    if not isinstance(chunk, str) or type(payload.get("done")) is not bool:
                        raise _ProtocolError("Ollama 生成结果格式无效")
                    if chunk and not truncated:
                        encoded = chunk.encode("utf-8", errors="replace")
                        room = self.output_limit - len(data)
                        truncated = len(encoded) > room
                        kept = encoded[:room].decode("utf-8", errors="ignore")
                        data.extend(kept.encode("utf-8"))
                        if on_chunk is not None and kept:
                            on_chunk(kept)
                    if payload["done"]:
                        if options and payload.get("done_reason") == "length":
                            truncated = True
                        break
                    if not stream:
                        raise _ProtocolError("Ollama 响应在生成完成前中断")
        except (OSError, HTTPException, _ProtocolError) as exc:
            code, detail = _error_detail(exc)
            return RunnerResult(
                "created", duration_ms=round((time.monotonic() - started) * 1000),
                exit_code=code, timed_out=code == 124, notes=detail,
                stdout=data.decode("utf-8"), truncated=truncated,
            )

        ns = _metric(payload, "total_duration")
        duration_ms = (ns + 500_000) // 1_000_000 if ns is not None else round(
            (time.monotonic() - started) * 1000
        )
        return RunnerResult(
            "running", input_tokens=_metric(payload, "prompt_eval_count"),
            output_tokens=_metric(payload, "eval_count"), duration_ms=duration_ms,
            exit_code=0, stdout=data.decode("utf-8"), truncated=truncated,
        )
