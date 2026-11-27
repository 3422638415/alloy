"""Alloy 本地 HTTP API 与零依赖静态资源服务（仅监听 127.0.0.1 回环地址）。"""

from __future__ import annotations

import ast
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sqlite3
import threading
import time
from typing import Any, Callable
from urllib.error import URLError
from urllib.parse import parse_qs, unquote, urlparse
import urllib.request

from . import runners as runners_pkg
from .arena import Arena, SLOTS
from .models import Section, SliceRequest
from .process import git, repo_root, run
from .slicer import DEFINITIONS, first_line, load_sources, build_slice
from .storage import DATA_DIR, Storage

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "web"
CODEX_APP_BIN = Path(
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
)
OLLAMA_BASE_URL = "http://127.0.0.1:11434"
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB 请求体上限
HEALTH_CACHE_TTL = 10.0

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".txt": "text/plain; charset=utf-8",
}

NOT_FOUND_MESSAGES = {"未找到指定记录"}
CONFLICT_SUBSTRINGS = (
    "正在执行其他操作",
    "状态不允许回收",
    "已经揭晓",
    "请先回收并验收全部候选",
    "已被占用",
    "请先清理工作区",
)


class ApiError(Exception):
    """带明确 HTTP 状态码与业务错误码的接口异常。"""

    def __init__(self, status: HTTPStatus, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def validate_loopback_host(host: str) -> str:
    """强制校验仅允许绑定本地回环地址，严禁绑定 0.0.0.0 或公网/局域网接口。"""
    cleaned = (host or "").strip()
    if not cleaned:
        raise ValueError("监听地址不能为空")
    if cleaned == "localhost":
        return "127.0.0.1"
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError as exc:
        raise ValueError(f"安全限制：不允许绑定非回环主机名 {cleaned!r}，请使用 127.0.0.1") from exc
    if not addr.is_loopback or addr.is_unspecified:
        raise ValueError(f"安全限制：禁止绑定 {cleaned}，本地服务仅允许监听 127.0.0.1 回环地址")
    return str(addr)


def _find_codex_executable() -> Path | None:
    which_hit = shutil.which("codex")
    if which_hit:
        candidate = Path(which_hit)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    if CODEX_APP_BIN.is_file() and os.access(CODEX_APP_BIN, os.X_OK):
        return CODEX_APP_BIN
    return None


def _probe_codex_cli() -> dict[str, Any]:
    exe = _find_codex_executable()
    if exe is None:
        return {
            "available": False,
            "executable": None,
            "version": None,
            "models": ["gpt-6.2-sol", "gpt-6.2-astra"],
            "detail": "未检测到可执行 codex CLI",
        }
    version = None
    try:
        out = run([str(exe), "--version"], PROJECT_ROOT, timeout=2.5, limit=4096)
        if out.code == 0 and not out.timed_out:
            version = out.data.decode(errors="replace").strip().splitlines()[0]
    except (OSError, ValueError):
        version = None
    return {
        "available": True,
        "executable": str(exe),
        "version": version or "已就绪",
        "models": ["gpt-6.2-sol", "gpt-6.2-astra"],
        "detail": version or "可执行文件已就绪",
    }


def _probe_ollama_http(base_url: str = OLLAMA_BASE_URL) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"{base_url.rstrip('/')}/api/tags", method="GET")
    try:
        with opener.open(req, timeout=1.5) as resp:
            raw = resp.read(256 * 1024)
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        raw_models = payload.get("models") if isinstance(payload, dict) else []
        names: list[str] = []
        details: list[dict[str, Any]] = []
        if isinstance(raw_models, list):
            for item in raw_models:
                if not isinstance(item, dict) or not item.get("name"):
                    continue
                name = str(item["name"])
                names.append(name)
                info = item.get("details") if isinstance(item.get("details"), dict) else {}
                details.append({
                    "name": name,
                    "parameter_size": info.get("parameter_size"),
                    "quantization_level": info.get("quantization_level"),
                    "runner": info.get("runner"),
                    "capabilities": item.get("capabilities") or [],
                })
        return {
            "available": True,
            "endpoint": base_url,
            "models": names,
            "model_details": details,
            "has_qwen": any(n.startswith("qwen3.5") for n in names),
            "has_bge": any(n.startswith("bge-m3") for n in names),
            "detail": f"在线（{len(names)} 个本地模型）",
        }
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        return {
            "available": False,
            "endpoint": base_url,
            "models": [],
            "model_details": [],
            "has_qwen": False,
            "has_bge": False,
            "detail": f"未连接（{type(exc).__name__}）",
        }


def default_probe_runners(data_dir: Path) -> dict[str, Any]:
    """探测本机三类 Runner 状态；若后续分支实现了 runners.probe_local_runners 则优先兼容复用。"""
    ext_probe = getattr(runners_pkg, "probe_local_runners", None)
    handoff_info = {
        "available": True,
        "mode": "zero_key_worktree",
        "handoff_dir": str((data_dir / "handoffs").resolve()),
        "models": ["Gemini 4 Carbon"],
        "detail": "零 Key 桌面交接就绪",
    }
    if callable(ext_probe):
        try:
            probed = ext_probe()
            if isinstance(probed, dict):
                merged = {
                    "codex_cli": probed.get("codex_cli") or _probe_codex_cli(),
                    "ollama_http": probed.get("ollama_http") or _probe_ollama_http(),
                    "handoff_pack": probed.get("handoff_pack") or handoff_info,
                }
                return merged
        except Exception:
            pass
    return {
        "codex_cli": _probe_codex_cli(),
        "ollama_http": _probe_ollama_http(),
        "handoff_pack": handoff_info,
    }


def _summarize_slice_dict(data: dict[str, Any]) -> dict[str, Any]:
    """补充切片 Markdown 全文与文件依赖标签清单，便于前端与 API 客户端直接使用。"""
    enriched = dict(data)
    raw_sections = enriched.get("sections") or []
    section_objs: list[Section] = []
    file_map: dict[str, dict[str, Any]] = {}
    for item in raw_sections:
        if not isinstance(item, dict):
            continue
        sec = Section(
            kind=item["kind"],
            source=item.get("source", ""),
            text=item.get("text", ""),
            start_line=item.get("start_line"),
            end_line=item.get("end_line"),
        )
        section_objs.append(sec)
        if sec.kind in ("stack", "history"):
            continue
        file_path = sec.source.partition(":")[0].strip()
        if not file_path:
            continue
        entry = file_map.setdefault(file_path, {"path": file_path, "kinds": [], "symbols": []})
        if sec.kind not in entry["kinds"]:
            entry["kinds"].append(sec.kind)
        _, sep, sym = sec.source.partition(":")
        if sep and sym and sym not in entry["symbols"]:
            entry["symbols"].append(sym)
    enriched["markdown"] = "\n\n".join(s.header() + s.text for s in section_objs)
    enriched["files"] = list(file_map.values())
    return enriched


def _enrich_candidate(db: Storage, run_id: str, revealed: bool, cand: dict[str, Any]) -> dict[str, Any]:
    item = dict(cand)
    slot = item.get("slot_label", "")
    pack_file = db.path.parent / "handoffs" / run_id / f"{slot}.json"
    pack_str: str | None = str(pack_file) if pack_file.is_file() else None
    if pack_str and not revealed:
        identities = db._identity_pattern(run_id)
        if identities:
            pack_str = identities.sub("〔已隐藏〕", pack_str)
    item["pack_path"] = pack_str
    return item


def _enrich_run_detail(db: Storage, run: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(run)
    run_id = enriched["id"]
    revealed = bool(enriched.get("revealed"))
    candidates = enriched.get("candidates")
    if isinstance(candidates, list):
        enriched["candidates"] = [
            _enrich_candidate(db, run_id, revealed, cand) for cand in candidates
        ]
    if "patch_path" not in enriched:
        winner = enriched.get("winner_slot")
        if revealed and winner in SLOTS:
            patch_file = db.path.parent / "patches" / run_id / f"{winner}.patch"
            enriched["patch_path"] = str(patch_file) if patch_file.is_file() else None
        else:
            enriched["patch_path"] = None
    if enriched.get("slice_id"):
        try:
            slice_data = db.get_slice(enriched["slice_id"])
            enriched["slice_summary"] = {
                "id": slice_data["id"],
                "full_repo_tokens": slice_data["full_repo_tokens"],
                "sliced_tokens": slice_data["sliced_tokens"],
                "saving_ratio": slice_data["saving_ratio"],
            }
        except ValueError:
            enriched["slice_summary"] = None
    return enriched


def _aggregate_ledger(all_rows: list[dict[str, Any]], category: str | None) -> dict[str, Any]:
    categories = sorted({str(r["task_category"]) for r in all_rows if r.get("task_category")})
    if category and category != "all":
        filtered = [r for r in all_rows if r.get("task_category") == category]
    else:
        filtered = list(all_rows)

    grouped: dict[str, dict[str, Any]] = {}
    for row in filtered:
        model = str(row["model_name"])
        entries = int(row.get("entries") or 0)
        if entries <= 0:
            continue
        acc = grouped.setdefault(model, {
            "model_name": model,
            "entries": 0,
            "_pass_sum": 0.0,
            "_win_sum": 0.0,
            "_dur_sum": 0.0,
            "saved_tokens": 0,
            "total_tokens": 0,
            "_has_tokens": False,
            "est_cost_usd": 0.0,
            "_has_cost": False,
            "categories": [],
        })
        acc["entries"] += entries
        acc["_pass_sum"] += float(row.get("first_pass_rate") or 0.0) * entries
        acc["_win_sum"] += float(row.get("win_rate") or 0.0) * entries
        acc["_dur_sum"] += float(row.get("avg_duration_ms") or 0.0) * entries
        acc["saved_tokens"] += int(row.get("saved_tokens") or 0)
        if row.get("total_tokens") is not None:
            acc["total_tokens"] += int(row["total_tokens"])
            acc["_has_tokens"] = True
        if row.get("est_cost_usd") is not None:
            acc["est_cost_usd"] += float(row["est_cost_usd"])
            acc["_has_cost"] = True
        cat = str(row.get("task_category") or "")
        if cat and cat not in acc["categories"]:
            acc["categories"].append(cat)

    by_model: list[dict[str, Any]] = []
    total_entries = 0
    total_saved = 0
    weighted_pass = 0.0
    for model in sorted(grouped):
        acc = grouped[model]
        n = acc["entries"]
        total_entries += n
        total_saved += acc["saved_tokens"]
        weighted_pass += acc["_pass_sum"]
        by_model.append({
            "model_name": model,
            "entries": n,
            "first_pass_rate": acc["_pass_sum"] / n if n else 0.0,
            "win_rate": acc["_win_sum"] / n if n else 0.0,
            "avg_duration_ms": acc["_dur_sum"] / n if n else 0.0,
            "saved_tokens": acc["saved_tokens"],
            "total_tokens": acc["total_tokens"] if acc["_has_tokens"] else None,
            "est_cost_usd": round(acc["est_cost_usd"], 6) if acc["_has_cost"] else None,
            "categories": acc["categories"],
        })

    return {
        "summary": filtered,
        "by_model": by_model,
        "categories": categories,
        "selected_category": category if category and category != "all" else "all",
        "totals": {
            "entries": total_entries,
            "models": len(by_model),
            "saved_tokens": total_saved,
            "overall_first_pass_rate": (weighted_pass / total_entries) if total_entries else 0.0,
        },
    }


def _inspect_repository(repo_path: str) -> dict[str, Any]:
    root = repo_root(repo_path)
    sources, warnings = load_sources(root)
    files_info: list[dict[str, Any]] = []
    symbol_count = 0
    for rel, src in sorted(sources.items()):
        symbols: list[dict[str, Any]] = []
        for scope, node in src.defs.items():
            if not isinstance(node, DEFINITIONS):
                continue
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            qualname = ".".join(scope)
            symbols.append({
                "name": qualname,
                "target": f"{rel}:{qualname}",
                "kind": kind,
                "start_line": first_line(node),
                "end_line": node.end_lineno,
            })
        symbols.sort(key=lambda item: (item["start_line"], item["name"]))
        symbol_count += len(symbols)
        files_info.append({
            "path": rel,
            "lines": len(src.lines),
            "chars": len(src.text),
            "symbols": symbols,
        })
    branch = ""
    head = ""
    try:
        branch = git(root, "rev-parse", "--abbrev-ref", "HEAD").decode(errors="replace").strip()
        head = git(root, "rev-parse", "--short", "HEAD").decode(errors="replace").strip()
    except ValueError:
        pass
    return {
        "repo_path": str(root),
        "branch": branch,
        "head": head,
        "python_file_count": len(files_info),
        "symbol_count": symbol_count,
        "files": files_info,
        "warnings": warnings,
    }


def _require_dict(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "请求体必须是 JSON 对象")
    return payload


def _require_str(data: dict[str, Any], *keys: str, label: str, default: str | None = None) -> str:
    for key in keys:
        if key in data and data[key] is not None:
            val = data[key]
            if not isinstance(val, str):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", f"{label}必须是字符串")
            cleaned = val.strip()
            if not cleaned and default is None:
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", f"{label}不能为空")
            return cleaned or (default or "")
    if default is not None:
        return default
    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", f"缺少必填字段：{label}")


def _require_str_list(data: dict[str, Any], key: str, *, label: str) -> list[str]:
    raw = data.get(key)
    if not isinstance(raw, list) or not raw:
        raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", f"{label}必须是非空字符串数组")
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", f"{label}包含无效空项")
        cleaned.append(item.strip())
    return cleaned


def _require_int(data: dict[str, Any], key: str, *, label: str, default: int, minimum: int = 1,
                 maximum: int = 1_000_000) -> int:
    if key not in data or data[key] is None:
        return default
    val = data[key]
    if isinstance(val, bool) or not isinstance(val, int):
        raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", f"{label}必须是整数")
    if val < minimum or val > maximum:
        raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", f"{label}必须在 {minimum} 到 {maximum} 之间")
    return val


def _parse_test_cmd(raw: Any) -> list[str]:
    if isinstance(raw, str):
        try:
            parts = shlex.split(raw.strip())
        except ValueError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", f"验收命令语法错误：{exc}") from exc
        if not parts:
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "验收命令不能为空")
        return parts
    if isinstance(raw, list) and raw and all(isinstance(x, str) and x.strip() for x in raw):
        return list(raw)
    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "验收命令必须是非空命令字符串或字符串数组")


def _classify_value_error(exc: ValueError) -> ApiError:
    msg = str(exc)
    if msg in NOT_FOUND_MESSAGES:
        return ApiError(HTTPStatus.NOT_FOUND, "not_found", msg)
    if any(token in msg for token in CONFLICT_SUBSTRINGS):
        return ApiError(HTTPStatus.CONFLICT, "conflict", msg)
    return ApiError(HTTPStatus.BAD_REQUEST, "bad_request", msg)


class AlloyHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        data_dir: Path,
        web_dir: Path,
        health_probe: Callable[[Path], dict[str, Any]] | None = None,
    ):
        super().__init__(server_address, handler_cls)
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "alloy.db"
        self.web_dir = Path(web_dir).resolve()
        self._probe_fn = health_probe or default_probe_runners
        self._health_lock = threading.Lock()
        self._health_cache: tuple[float, dict[str, Any]] | None = None

    def probe_runners(self, *, force: bool = False) -> dict[str, Any]:
        with self._health_lock:
            now_mono = time.monotonic()
            if not force and self._health_cache and (now_mono - self._health_cache[0]) < HEALTH_CACHE_TTL:
                return self._health_cache[1]
        probed = self._probe_fn(self.data_dir)
        with self._health_lock:
            self._health_cache = (time.monotonic(), probed)
        return probed


class AlloyRequestHandler(BaseHTTPRequestHandler):
    server: AlloyHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # 默认静默访问日志，防止污染测试输出或意外记录查询串参数。
        return

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any], *, close_conn: bool = False) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if close_conn:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, status: HTTPStatus, body: bytes, content_type: str,
                    extra_headers: dict[str, str] | None = None, *, head_only: bool = False) -> None:
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _drain_unread_body(self) -> bool:
        """若请求含未消费正文，有界排空小体积残余字节并标记关闭连接，避免 HTTP/1.1 粘包或 TCP RST。"""
        if getattr(self, "_body_consumed", False):
            return False
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return False
        try:
            remaining = int(raw_len)
        except ValueError:
            return True
        if remaining <= 0:
            return False
        if remaining <= MAX_BODY_BYTES * 4:
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
        self._body_consumed = True
        return True

    def _send_error_json(self, err: ApiError) -> None:
        must_close = self._drain_unread_body()
        self._send_json(err.status, {
            "error": {"code": err.code, "message": err.message},
            "message": err.message,
        }, close_conn=must_close)

    def _read_json_body(self, *, allow_empty: bool = False) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._body_consumed = True
            if allow_empty:
                return {}
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "请求缺少 Content-Length 或 JSON 请求体")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "无效的 Content-Length 请求头") from exc
        if length < 0:
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "无效的 Content-Length 请求头")
        if length > MAX_BODY_BYTES:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "payload_too_large", "请求体超过 1 MiB 上限")
        if length == 0:
            self._body_consumed = True
            if allow_empty:
                return {}
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "请求体不能为空")
        raw = self.rfile.read(length)
        self._body_consumed = True
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "请求体不是合法的 UTF-8 JSON") from exc
        return _require_dict(parsed)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        self._body_consumed = False
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=False)
        try:
            if path.startswith("/api/"):
                if method == "HEAD":
                    raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "接口不支持 HEAD 请求")
                self._handle_api(method, path, query)
                return
            if method not in ("GET", "HEAD"):
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "静态资源仅支持 GET/HEAD 请求")
            self._serve_static(path, head_only=(method == "HEAD"))
        except ApiError as err:
            self._send_error_json(err)
        except ValueError as exc:
            self._send_error_json(_classify_value_error(exc))
        except sqlite3.Error as exc:
            self._send_error_json(ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, "storage_error", f"数据库操作失败：{exc}"))
        except OSError as exc:
            self._send_error_json(ApiError(HTTPStatus.BAD_REQUEST, "io_error", f"文件系统操作失败：{exc}"))
        except Exception:
            self._send_error_json(ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", "服务器内部未预期错误"))

    def _handle_api(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        clean_path = path.rstrip("/") or "/"

        if clean_path == "/api/health":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/health")
            force = query.get("refresh", ["0"])[0] in ("1", "true")
            host, port = self.server.server_address[:2]
            self._send_json(HTTPStatus.OK, {
                "status": "ok",
                "service": "alloy",
                "version": "0.1.0",
                "host": host,
                "port": port,
                "default_repo": str(PROJECT_ROOT),
                "data_dir": str(self.server.data_dir),
                "runners": self.server.probe_runners(force=force),
            })
            return

        if clean_path == "/api/repo/inspect":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/repo/inspect")
            target_repo = query.get("repo", [str(PROJECT_ROOT)])[0].strip() or str(PROJECT_ROOT)
            self._send_json(HTTPStatus.OK, _inspect_repository(target_repo))
            return

        if clean_path == "/api/slice":
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 POST /api/slice")
            body = self._read_json_body()
            repo_path = _require_str(body, "repo_path", label="仓库路径")
            targets = _require_str_list(body, "targets", label="切片目标")
            error_stack = body.get("error_stack", "")
            if error_stack is None:
                error_stack = ""
            if not isinstance(error_stack, str):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "报错堆栈必须是字符串")
            max_chars = _require_int(body, "max_chars", label="字符预算", default=32000, minimum=1, maximum=500000)
            token_budget = _require_int(body, "token_budget", label="Token 预算", default=8000, minimum=1, maximum=125000)
            req = SliceRequest(
                repo_path=str(repo_root(repo_path)),
                targets=targets,
                error_stack=error_stack,
                max_chars=max_chars,
                token_budget=token_budget,
            )
            pack = build_slice(req)
            with Storage(self.server.db_path) as db:
                db.save_slice(pack)
            self._send_json(HTTPStatus.CREATED, _summarize_slice_dict(pack.to_dict()))
            return

        if clean_path == "/api/slices":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/slices")
            with Storage(self.server.db_path) as db:
                items = db.list_slices()
            self._send_json(HTTPStatus.OK, {"slices": items})
            return

        slice_match = re.fullmatch(r"/api/slices/([0-9a-f]{32})", clean_path)
        if slice_match:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/slices/{id}")
            slice_id = slice_match.group(1)
            with Storage(self.server.db_path) as db:
                raw = db.get_slice(slice_id)
            self._send_json(HTTPStatus.OK, _summarize_slice_dict(raw))
            return

        if clean_path == "/api/arena/runs":
            if method == "GET":
                with Storage(self.server.db_path) as db:
                    runs = db.list_runs()
                self._send_json(HTTPStatus.OK, {"runs": runs})
                return
            if method == "POST":
                body = self._read_json_body()
                repo_path = _require_str(body, "repo_path", label="仓库路径")
                targets = _require_str_list(body, "targets", label="目标文件或符号")
                title = _require_str(body, "title", "task_title", label="任务标题")
                prompt = _require_str(body, "prompt", "task_prompt", label="任务说明")
                if "test_cmd" not in body:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "缺少必填字段：验收命令")
                test_cmd = _parse_test_cmd(body["test_cmd"])
                models = _require_str_list(body, "models", label="候选模型")
                if len(models) != 2:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "盲评任务必须提供恰好两个候选模型名称")
                category = _require_str(body, "category", "task_category", label="任务类别", default="通用")
                max_chars = _require_int(body, "max_chars", label="字符预算", default=32000, minimum=1, maximum=500000)
                token_budget = _require_int(body, "token_budget", label="Token 预算", default=8000, minimum=1, maximum=125000)
                with Storage(self.server.db_path) as db:
                    created = Arena(db).create(
                        repo_path,
                        targets,
                        title,
                        prompt,
                        test_cmd,
                        models,
                        category=category,
                        max_chars=max_chars,
                        token_budget=token_budget,
                    )
                    detail = _enrich_run_detail(db, created)
                self._send_json(HTTPStatus.CREATED, detail)
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET/POST /api/arena/runs")

        run_match = re.fullmatch(r"/api/arena/runs/([0-9a-f]{32})", clean_path)
        if run_match:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/arena/runs/{run_id}")
            run_id = run_match.group(1)
            with Storage(self.server.db_path) as db:
                detail = _enrich_run_detail(db, db.get_run(run_id))
            self._send_json(HTTPStatus.OK, detail)
            return

        collect_match = re.fullmatch(r"/api/arena/runs/([0-9a-f]{32})/candidates/(slot_[ab])/collect", clean_path)
        if collect_match:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 POST 回收候选槽位")
            run_id, slot = collect_match.groups()
            body = self._read_json_body(allow_empty=True)
            timeout_raw = body.get("timeout", 60.0)
            if isinstance(timeout_raw, bool) or not isinstance(timeout_raw, (int, float)) or not math.isfinite(timeout_raw):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "验收超时必须是有效正数")
            if timeout_raw <= 0 or timeout_raw > 300:
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "验收超时必须在 (0, 300] 秒之间")
            output_limit = _require_int(body, "output_limit", label="输出上限", default=65536, minimum=256, maximum=1048576)
            with Storage(self.server.db_path) as db:
                cand = Arena(db).collect(run_id, slot, timeout=float(timeout_raw), output_limit=output_limit)
                run_row = db._run(run_id)
                enriched = _enrich_candidate(db, run_id, bool(run_row["revealed"]), cand)
                enriched["run_status"] = run_row["status"]
            self._send_json(HTTPStatus.OK, enriched)
            return

        decide_match = re.fullmatch(r"/api/arena/runs/([0-9a-f]{32})/decide", clean_path)
        if decide_match:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 POST 提交盲评裁决")
            run_id = decide_match.group(1)
            body = self._read_json_body()
            winner = _require_str(body, "winner", label="盲评结果")
            with Storage(self.server.db_path) as db:
                decided = Arena(db).decide(run_id, winner)
                detail = _enrich_run_detail(db, decided)
            self._send_json(HTTPStatus.OK, detail)
            return

        cleanup_match = re.fullmatch(r"/api/arena/runs/([0-9a-f]{32})/cleanup", clean_path)
        if cleanup_match:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 POST 清理候选工作区")
            run_id = cleanup_match.group(1)
            self._read_json_body(allow_empty=True)
            with Storage(self.server.db_path) as db:
                cleaned = Arena(db).cleanup(run_id)
                detail = _enrich_run_detail(db, cleaned)
            self._send_json(HTTPStatus.OK, detail)
            return

        patch_match = re.fullmatch(r"/api/arena/runs/([0-9a-f]{32})/patch", clean_path)
        if patch_match:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET 导出胜者补丁")
            run_id = patch_match.group(1)
            with Storage(self.server.db_path) as db:
                run_info = db._run(run_id)
                if not run_info["revealed"]:
                    raise ApiError(HTTPStatus.CONFLICT, "conflict", "盲评揭晓前禁止导出补丁")
                winner = run_info.get("winner_slot")
                if winner not in SLOTS:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "本轮无单槽胜者，没有可导出的补丁")
                patch_file = db.path.parent / "patches" / run_id / f"{winner}.patch"
                if patch_file.is_file():
                    raw_patch = patch_file.read_bytes()
                else:
                    row = db._one("SELECT diff_patch FROM arena_candidates WHERE run_id=? AND slot_label=?", run_id, winner)
                    raw_patch = bytes(row["diff_patch"])
            filename = f"alloy-{run_id[:8]}-{winner}.patch"
            self._send_bytes(
                HTTPStatus.OK,
                raw_patch,
                "text/x-diff; charset=utf-8",
                {
                    "Cache-Control": "no-store",
                    "Content-Disposition": f'attachment; filename="{filename}"',
                },
            )
            return

        if clean_path == "/api/ledger/summary":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/ledger/summary")
            category = query.get("category", [None])[0]
            with Storage(self.server.db_path) as db:
                all_rows = db.ledger_summary()
            self._send_json(HTTPStatus.OK, _aggregate_ledger(all_rows, category))
            return

        raise ApiError(HTTPStatus.NOT_FOUND, "not_found", f"未找到 API 路由：{path}")

    def _serve_static(self, raw_path: str, *, head_only: bool = False) -> None:
        decoded = unquote(raw_path or "/")
        rel_str = "index.html" if decoded in ("", "/") else decoded.lstrip("/")
        rel = Path(rel_str)
        if not rel.parts or any(part.startswith(".") or part == ".." for part in rel.parts):
            raise ApiError(HTTPStatus.NOT_FOUND, "not_found", "未找到静态资源")
        candidate = (self.server.web_dir / rel).resolve()
        if not candidate.is_relative_to(self.server.web_dir) or not candidate.is_file() or candidate.is_symlink():
            raise ApiError(HTTPStatus.NOT_FOUND, "not_found", "未找到静态资源")
        content_type = MIME_TYPES.get(candidate.suffix.lower(), "application/octet-stream")
        data = candidate.read_bytes()
        self._send_bytes(
            HTTPStatus.OK,
            data,
            content_type,
            {"Cache-Control": "no-cache"},
            head_only=head_only,
        )


def create_server(
    host: str = "127.0.0.1",
    port: int = 8788,
    *,
    data_dir: Path = DATA_DIR,
    web_dir: Path = WEB_DIR,
    health_probe: Callable[[Path], dict[str, Any]] | None = None,
) -> AlloyHTTPServer:
    safe_host = validate_loopback_host(host)
    if isinstance(port, bool) or not isinstance(port, int) or port < 0 or port > 65535:
        raise ValueError("端口号必须是 0 到 65535 之间的整数")
    return AlloyHTTPServer(
        (safe_host, port),
        AlloyRequestHandler,
        data_dir=data_dir,
        web_dir=web_dir,
        health_probe=health_probe,
    )


def serve_forever(
    host: str = "127.0.0.1",
    port: int = 8788,
    *,
    data_dir: Path = DATA_DIR,
    web_dir: Path = WEB_DIR,
) -> int:
    server = create_server(host=host, port=port, data_dir=data_dir, web_dir=web_dir)
    actual_host, actual_port = server.server_address[:2]
    stop_once = threading.Event()

    def _request_shutdown(*_: Any) -> None:
        if not stop_once.is_set():
            stop_once.set()
            threading.Thread(target=server.shutdown, daemon=True).start()

    previous_handlers: list[tuple[signal.Signals, Any]] = []
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous_handlers.append((sig, signal.getsignal(sig)))
            signal.signal(sig, _request_shutdown)

    print(
        f"Alloy 本地控制台已启动：http://{actual_host}:{actual_port} （数据目录：{server.data_dir}，按 Ctrl+C 优雅停止）",
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        for sig, handler in previous_handlers:
            signal.signal(sig, handler)
        print("Alloy 本地服务已安全关闭。", flush=True)
    return 0
