"""调用本机 Ollama，生成建议并归一化返回的用量。"""

import json
import math
import time
import urllib.request
from collections.abc import Callable
from http.client import HTTPException, HTTPConnection
from urllib.error import HTTPError, URLError

from ..models import MAX_EMBED_DIM
from ..process import cancel_scope
from .base import Runner, RunnerResult, RunnerTask

BASE_URL = "http://127.0.0.1:11434"
MAX_RESPONSE_BYTES = 1024 * 1024
DEFAULT_EMBED_MODEL = "bge-m3:latest"
EMBED_BATCH_SIZE = 16
EMBED_MAX_TEXT_CHARS = 2000
EMBED_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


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


def _decode(raw: bytes, *, max_bytes: int = MAX_RESPONSE_BYTES) -> dict:
    if len(raw) > max_bytes:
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


def _validate_vector(vec) -> list[float] | None:
    """校验单条嵌入向量为非空、维度有界且非全零的有限数值列表。"""
    if not isinstance(vec, list) or not 1 <= len(vec) <= MAX_EMBED_DIM:
        return None
    cleaned: list[float] = []
    for item in vec:
        if type(item) not in (int, float):
            return None
        try:
            value = float(item)
        except OverflowError:
            return None
        if not math.isfinite(value):
            return None
        cleaned.append(value)
    return cleaned if any(cleaned) else None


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
        self.last_embed_error: str | None = None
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
        effort = (task.candidate.reasoning_effort or "").strip().lower()
        if effort in ("high", "xhigh"):
            think, num_predict, num_ctx = True, 4096, 16384
        elif effort == "medium":
            think, num_predict, num_ctx = True, 2560, 12288
        else:
            # 默认与 low 强度关闭长思考并限制生成长度，避免无风扇 16GB 本机陷入 300s 思考超时
            think, num_predict, num_ctx = False, 1536, 8192
        return self.generate(
            task.model_prompt(),
            task.candidate.model_name,
            think=think,
            num_predict=num_predict,
            num_ctx=num_ctx,
        )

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
                 on_chunk: Callable[[str], None] | None = None,
                 think: bool | str | None = None,
                 num_predict: int | None = None,
                 num_ctx: int | None = None) -> RunnerResult:
        """返回建议文本。流式回调接收实际保留的每段文本。"""
        if on_chunk is not None and not stream:
            raise ValueError("on_chunk 仅适用于流式生成")

        extra: dict = {}
        opts: dict = {}
        if num_predict is not None:
            opts["num_predict"] = num_predict
        if num_ctx is not None:
            opts["num_ctx"] = num_ctx
        if opts:
            extra["options"] = opts
        if think is not None:
            extra["think"] = think
        return self._generate(prompt, model, stream, on_chunk, extra)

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

    def _embed_legacy_single(self, text: str, model: str, deadline: float) -> list[float]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        body = json.dumps({"model": model, "prompt": text}).encode("utf-8")
        req = urllib.request.Request(
            f"{BASE_URL}/api/embeddings", data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.opener.open(req, timeout=remaining) as response:
            payload = _decode(response.read(EMBED_MAX_RESPONSE_BYTES + 1), max_bytes=EMBED_MAX_RESPONSE_BYTES)
        vec = _validate_vector(payload.get("embedding"))
        if vec is None:
            raise _ProtocolError("Ollama /api/embeddings 返回向量格式无效")
        return vec

    def embed(
        self,
        texts: list[str],
        model: str = DEFAULT_EMBED_MODEL,
        *,
        timeout: float = 15.0,
    ) -> list[list[float]] | None:
        """向本机 Ollama 请求文本嵌入；仅访问回环地址，失败时绝不抛出未捕获异常并返回 None。"""
        self.last_embed_error = None
        if not isinstance(texts, list):
            self.last_embed_error = "嵌入输入必须是文本列表"
            return None
        if not texts:
            return []
        if not isinstance(model, str) or not model.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in model):
            self.last_embed_error = "嵌入模型名称无效"
            return None
        if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            self.last_embed_error = "嵌入请求超时配置无效"
            return None

        clean_model = model.strip()
        sanitized_inputs = [
            (item if isinstance(item, str) else str(item))[:EMBED_MAX_TEXT_CHARS]
            for item in texts
        ]
        deadline = time.monotonic() + float(timeout)
        results: list[list[float]] = []
        expected_dim: int | None = None
        use_legacy = False

        try:
            for offset in range(0, len(sanitized_inputs), EMBED_BATCH_SIZE):
                batch = sanitized_inputs[offset : offset + EMBED_BATCH_SIZE]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError

                batch_vectors: list[list[float]] = []
                if not use_legacy:
                    body = json.dumps({"model": clean_model, "input": batch}).encode("utf-8")
                    req = urllib.request.Request(
                        f"{BASE_URL}/api/embed", data=body, method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    try:
                        with self.opener.open(req, timeout=remaining) as response:
                            payload = _decode(
                                response.read(EMBED_MAX_RESPONSE_BYTES + 1),
                                max_bytes=EMBED_MAX_RESPONSE_BYTES,
                            )
                        raw_vecs = payload.get("embeddings")
                        if not isinstance(raw_vecs, list) or len(raw_vecs) != len(batch):
                            raise _ProtocolError("Ollama /api/embed 返回向量数量不匹配")
                        for raw_vec in raw_vecs:
                            vec = _validate_vector(raw_vec)
                            if vec is None:
                                raise _ProtocolError("Ollama /api/embed 返回向量格式无效")
                            batch_vectors.append(vec)
                    except HTTPError as exc:
                        code = exc.code
                        exc.close()
                        if code == 404:
                            # 兼容旧版 Ollama 或回退验证单条接口
                            use_legacy = True
                        else:
                            raise HTTPError(exc.url, code, exc.msg, exc.hdrs, None) from None

                if use_legacy:
                    for item in batch:
                        batch_vectors.append(self._embed_legacy_single(item, clean_model, deadline))

                for vec in batch_vectors:
                    if expected_dim is None:
                        expected_dim = len(vec)
                    elif len(vec) != expected_dim:
                        raise _ProtocolError("Ollama 返回向量维度不一致")
                    results.append(vec)
        except (OSError, HTTPException, _ProtocolError, ValueError, TimeoutError) as exc:
            _, detail = _error_detail(exc)
            self.last_embed_error = detail
            return None
        except Exception:
            self.last_embed_error = "本机 Ollama 嵌入调用发生未知异常，已降级"
            return None

        return results
