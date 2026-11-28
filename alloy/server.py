"""Alloy 本地 HTTP API 与零依赖静态资源服务（仅监听 127.0.0.1 回环地址）。"""

from __future__ import annotations

import ast
from contextlib import nullcontext
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shlex
import signal
import sqlite3
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse

from . import runners as runners_pkg
from .arena import Arena, SLOTS
from .dispatcher import stop_workers
from .lang_slicers import LANG_FAMILIES
from .memory import MemoryStore
from .models import EFFORTS, FACT_CATEGORIES, Section, SliceRequest, SlotSpec
from .pipeline import Pipeline
from .pipeline_models import template as pipeline_template
from .process import git, repo_root
from .router import ModelRouter, WEIGHTS
from .slicer import DEFINITIONS, first_line, load_multilang_sources, load_sources, build_slice
from .storage import DATA_DIR, Storage
from .worktree import safe_child_path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "web"
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB 请求体上限
MAX_ARTIFACT_READ_BYTES = 256 * 1024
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

NOT_FOUND_MESSAGES = {"未找到指定记录", "未找到指定项目记忆"}
CONFLICT_SUBSTRINGS = (
    "正在执行其他操作",
    "状态不允许回收",
    "已经揭晓",
    "尚未揭晓",
    "请先回收并验收全部候选",
    "已被占用",
    "请先清理工作区",
    "不能作为胜者",
    "任务正在停止",
    "未提交修改",
    "存在冲突",
    "无法干净应用",
    "三方应用补丁失败",
    "只读审查期间工作区已改变",
    "节点序号已改变",
    "仅可恢复",
    "仅支持从已揭晓",
    "仅支持从已完成",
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


def default_probe_runners(data_dir: Path) -> dict[str, Any]:
    """复用自动 Runner 探测，并补充当前服务的交接目录。"""
    return {
        **runners_pkg.probe_local_runners(),
        "handoff_pack": {
            "available": True,
            "mode": "zero_key_worktree",
            "handoff_dir": str((data_dir / "handoffs").resolve()),
            "models": ["Gemini 4 Carbon"],
            "detail": "零 Key 桌面交接就绪",
        },
    }


def _file_lang_badge(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext == ".py":
        return "Py"
    if ext in (".ts", ".tsx"):
        return "TS"
    if ext in (".js", ".jsx", ".mjs"):
        return "JS"
    if ext == ".swift":
        return "Swift"
    if ext in (".c", ".cc", ".cpp", ".h", ".hpp"):
        return "C++"
    return "Code"


def _summarize_slice_dict(data: dict[str, Any]) -> dict[str, Any]:
    """补充切片 Markdown 全文、多语言文件标签清单与命中的项目记忆条目。"""
    enriched = dict(data)
    raw_sections = enriched.get("sections") or []
    section_objs: list[Section] = []
    file_map: dict[str, dict[str, Any]] = {}
    memory_hits: list[dict[str, str]] = []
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
        if sec.kind == "memory":
            for line in sec.text.splitlines():
                m = re.match(r"^-\s*\[([a-z_]+)\]\s*([^:]+):\s*(.+)$", line.strip())
                if m:
                    memory_hits.append({
                        "category": m.group(1),
                        "key": m.group(2).strip(),
                        "summary": m.group(3).strip(),
                    })
            continue
        if sec.kind in ("stack", "history"):
            continue
        file_path = sec.source.partition(":")[0].strip()
        if not file_path:
            continue
        entry = file_map.setdefault(file_path, {
            "path": file_path,
            "language": _file_lang_badge(file_path),
            "kinds": [],
            "symbols": [],
        })
        if sec.kind not in entry["kinds"]:
            entry["kinds"].append(sec.kind)
        _, sep, sym = sec.source.partition(":")
        if sep and sym and sym not in entry["symbols"]:
            entry["symbols"].append(sym)
    enriched["markdown"] = "\n\n".join(s.header() + s.text for s in section_objs)
    enriched["files"] = list(file_map.values())
    enriched["memory_hits"] = memory_hits
    raw_meta = enriched.get("retrieval_meta")
    if not isinstance(raw_meta, dict) or not raw_meta:
        sem_added = sum(1 for s in section_objs if s.kind == "semantic")
        enriched["retrieval_meta"] = {
            "mode": "lexical",
            "model": None,
            "cache_hits": 0,
            "cache_misses": 0,
            "semantic_added": sem_added,
            "memory_hits": len(memory_hits),
            "memory_mode": None,
            "fallback_reason": None,
        }
    return enriched


def _safe_artifact_file(data_dir: Path, run_id: str, slot: str) -> Path | None:
    base = data_dir.resolve() / "outputs" / run_id
    candidate = base / f"{slot}.md"
    if base.resolve() != base or candidate.is_symlink():
        return None
    return candidate if candidate.is_file() else None


def _enrich_candidate(db: Storage, run_id: str, revealed: bool, cand: dict[str, Any]) -> dict[str, Any]:
    item = dict(cand)
    slot = item.get("slot_label", "")
    data_root = db.path.parent
    pack_dir = data_root / "handoffs" / run_id
    pack_file = pack_dir / f"{slot}.json"
    pack_ok = pack_dir.resolve() == pack_dir and not pack_file.is_symlink() and pack_file.is_file()
    pack_str: str | None = str(pack_file) if pack_ok else None
    if pack_str and not revealed:
        identities = db._identity_pattern(run_id)
        if identities:
            pack_str = identities.sub("〔已隐藏〕", pack_str)
    item["pack_path"] = pack_str
    item["has_artifact"] = _safe_artifact_file(data_root, run_id, slot) is not None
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
    py_sources, warnings = load_sources(root)
    ml_sources, ml_warnings = load_multilang_sources(root, set(LANG_FAMILIES.values()))
    warnings.extend(ml_warnings)

    files_info: list[dict[str, Any]] = []
    symbol_count = 0
    language_counts: dict[str, int] = {}

    for rel, src in sorted(py_sources.items()):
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
        lang = _file_lang_badge(rel)
        language_counts[lang] = language_counts.get(lang, 0) + 1
        files_info.append({
            "path": rel,
            "language": lang,
            "lines": len(src.lines),
            "chars": len(src.text),
            "symbols": symbols,
        })

    for rel, msrc in sorted(ml_sources.items()):
        symbols = []
        sep = "::" if msrc.family == "c_cpp" else "."
        for scope, sdef in msrc.defs.items():
            qualname = sep.join(scope)
            symbols.append({
                "name": qualname,
                "target": f"{rel}:{qualname}",
                "kind": sdef.kind,
                "start_line": sdef.start_line,
                "end_line": sdef.end_line,
            })
        symbols.sort(key=lambda item: (item["start_line"], item["name"]))
        symbol_count += len(symbols)
        lang = _file_lang_badge(rel)
        language_counts[lang] = language_counts.get(lang, 0) + 1
        files_info.append({
            "path": rel,
            "language": lang,
            "lines": len(msrc.lines),
            "chars": len(msrc.text),
            "symbols": symbols,
        })

    files_info.sort(key=lambda item: item["path"])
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
        "python_file_count": len(py_sources),
        "source_file_count": len(files_info),
        "language_counts": language_counts,
        "symbol_count": symbol_count,
        "files": files_info,
        "warnings": warnings,
    }


def _list_pipelines(db: Storage) -> list[dict[str, Any]]:
    pipe = Pipeline(db)
    ids = [r["id"] for r in db.conn.execute("SELECT id FROM pipeline_runs ORDER BY created_at DESC, id ASC")]
    items: list[dict[str, Any]] = []
    for pid in ids:
        try:
            row = pipe._row(pid)
            pipe._expire(row)
            row = pipe._row(pid)
            for key in ("definition", "targets", "test_cmd", "retries"):
                row[key] = json.loads(row[key])
            row.pop("context", None)
            row["cleaned"] = bool(row["cleaned"])
            row["est_cost_usd"] = row["cost_micros"] / 1_000_000
            items.append(row)
        except Exception:
            continue
    return items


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


def _parse_slot_specs(raw: Any) -> list[SlotSpec]:
    if not isinstance(raw, list) or len(raw) != 2:
        raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "slot_specs 必须包含恰好两个候选槽位配置")
    allowed_keys = {"runner_type", "model_name", "reasoning_effort"}
    specs: list[SlotSpec] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "每个槽位配置必须是 JSON 对象")
        extra = set(item) - allowed_keys
        if extra:
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "槽位配置包含未定义的字段")
        runner_type = item.get("runner_type")
        if runner_type not in ("handoff_pack", "codex_cli", "ollama_http"):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "不支持的槽位运行器类型")
        model_name = item.get("model_name")
        if not isinstance(model_name, str) or not model_name.strip():
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "候选模型名称不能为空")
        effort = item.get("reasoning_effort")
        if effort == "":
            effort = None
        if effort is not None and (not isinstance(effort, str) or effort not in EFFORTS):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "不支持的推理强度配置")
        try:
            specs.append(SlotSpec(runner_type=runner_type, model_name=model_name, reasoning_effort=effort))
        except ValueError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", str(exc)) from exc
    return specs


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
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "alloy.db"
        self.web_dir = Path(web_dir).resolve()
        self._probe_fn = health_probe or default_probe_runners
        self._dispatch_lock = threading.Lock()
        self._closing = False
        self._owned_runs: set[str] = set()
        self._owned_pipelines: set[str] = set()
        self._health_lock = threading.Lock()
        self._health_cache: tuple[float, dict[str, Any]] | None = None
        super().__init__(server_address, handler_cls)

    def create_run(self, db, *args, **kwargs):
        with self._dispatch_lock:
            if self._closing:
                raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, "stopping", "服务正在停止")
            result = Arena(db).create(*args, **kwargs)
            if result["status"] == "running":
                self._owned_runs.add(result["id"])
            return result

    def create_pipeline(self, db, *args, **kwargs):
        with self._dispatch_lock:
            if self._closing:
                raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, "stopping", "服务正在停止")
            result = Pipeline(db).create(*args, **kwargs)
            if result["status"] in ("initializing", "queued", "running"):
                self._owned_pipelines.add(result["id"])
            return result

    def track_run_state(self, run_id: str, status: str) -> None:
        if status != "running":
            with self._dispatch_lock:
                self._owned_runs.discard(run_id)

    def track_pipeline_state(self, pipe_id: str, status: str) -> None:
        with self._dispatch_lock:
            if status in ("initializing", "queued", "running"):
                if not self._closing:
                    self._owned_pipelines.add(pipe_id)
            else:
                self._owned_pipelines.discard(pipe_id)

    def server_close(self):
        super().server_close()
        with self._dispatch_lock:
            self._closing = True
            issued_runs, self._owned_runs = self._owned_runs, set()
            issued_pipes, self._owned_pipelines = self._owned_pipelines, set()
        if (issued_runs or issued_pipes) and self.db_path.is_file():
            try:
                with Storage(self.db_path) as db:
                    for rid in issued_runs:
                        if db.conn.execute("SELECT 1 FROM arena_runs WHERE id=? AND status='running'", (rid,)).fetchone():
                            Arena(db).cancel(rid)
                    for pid in issued_pipes:
                        if db.conn.execute(
                            "SELECT 1 FROM pipeline_runs WHERE id=? AND status IN ('initializing','queued','running')",
                            (pid,),
                        ).fetchone():
                            Pipeline(db).cancel(pid)
            except Exception:
                pass
        stop_workers(self.db_path, timeout=5.0)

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

    def _verify_api_origin(self, method: str) -> None:
        """拦截 DNS Rebinding 与跨站 CSRF 请求，保护本地命令执行与状态变更端点。"""
        port = self.server.server_port
        bind_ip = self.server.server_address[0]
        allowed_hosts = {f"{bind_ip}:{port}", f"127.0.0.1:{port}", f"localhost:{port}"}
        host_header = (self.headers.get("Host") or "").strip().lower()
        if host_header not in allowed_hosts:
            raise ApiError(HTTPStatus.FORBIDDEN, "invalid_host", "拒绝非本机回环 Host 请求")
        if method not in ("GET", "HEAD"):
            origin = self.headers.get("Origin")
            if origin is not None and origin.strip().lower() != f"http://{host_header}":
                raise ApiError(HTTPStatus.FORBIDDEN, "invalid_origin", "拒绝跨源写操作请求")
            fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if fetch_site == "cross-site":
                raise ApiError(HTTPStatus.FORBIDDEN, "invalid_origin", "拒绝跨站请求")

    def _scrub_blind_error(self, path: str, message: str) -> str:
        match = re.match(r"^/api/arena/runs/([0-9a-f]{32})(?:/|$)", path)
        if not match or not self.server.db_path.is_file():
            return message
        run_id = match.group(1)
        try:
            with Storage(self.server.db_path) as db:
                row = db.conn.execute("SELECT revealed FROM arena_runs WHERE id=?", (run_id,)).fetchone()
                if row is not None and not bool(row["revealed"]):
                    identities = db._identity_pattern(run_id)
                    if identities:
                        return identities.sub("〔已隐藏〕", message)
        except Exception:
            pass
        return message

    def _dispatch(self, method: str) -> None:
        self._body_consumed = False
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=False)
        try:
            if path.startswith("/api/"):
                if method == "HEAD":
                    raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "接口不支持 HEAD 请求")
                self._verify_api_origin(method)
                self._handle_api(method, path, query)
                return
            if method not in ("GET", "HEAD"):
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "静态资源仅支持 GET/HEAD 请求")
            self._serve_static(path, head_only=(method == "HEAD"))
        except ApiError as err:
            err.message = self._scrub_blind_error(path, err.message)
            self._send_error_json(err)
        except ValueError as exc:
            classified = _classify_value_error(exc)
            classified.message = self._scrub_blind_error(path, classified.message)
            self._send_error_json(classified)
        except sqlite3.Error:
            self._send_error_json(ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, "storage_error", "数据库操作失败，请稍后重试"))
        except OSError:
            self._send_error_json(ApiError(HTTPStatus.BAD_REQUEST, "io_error", "文件系统访问失败，请检查仓库或目录权限"))
        except Exception:
            self._send_error_json(ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", "服务器内部未预期错误"))

    def _handle_api(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        clean_path = path.rstrip("/") or "/"

        if clean_path == "/api/health":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/health")
            force = query.get("refresh", ["0"])[0] in ("1", "true")
            host, port = self.server.server_address[:2]
            runners_info = self.server.probe_runners(force=force)
            ollama_info = runners_info.get("ollama_http") or {}
            bge_ready = bool(ollama_info.get("available") and ollama_info.get("has_bge"))
            cache_stats = {"entries": 0, "total_bytes": 0, "models": []}
            if self.server.db_path.is_file() and self.server.db_path.stat().st_size > 0:
                try:
                    with Storage(self.server.db_path, readonly=True) as db:
                        cache_stats = db.embedding_cache_stats()
                except Exception:
                    pass
            self._send_json(HTTPStatus.OK, {
                "status": "ok",
                "service": "alloy",
                "version": "1.0.0",
                "host": host,
                "port": port,
                "default_repo": str(PROJECT_ROOT),
                "data_dir": str(self.server.data_dir),
                "runners": runners_info,
                "semantic_search": {
                    "ready": bge_ready,
                    "model": "bge-m3:latest",
                    "endpoint": ollama_info.get("endpoint", "http://127.0.0.1:11434"),
                    "detail": (
                        "bge-m3 本地混合语义检索已就绪"
                        if bge_ready
                        else "未探测到在线 bge-m3，语义检索将自动无损降级为词法模式"
                    ),
                    "cache": cache_stats,
                },
            })
            return

        if clean_path == "/api/repo/inspect":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/repo/inspect")
            raw_repo = (query.get("repo") or query.get("path") or [str(PROJECT_ROOT)])[0]
            target_repo = raw_repo.strip() or str(PROJECT_ROOT)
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
            include_memory = body.get("include_memory", False)
            if not isinstance(include_memory, bool):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "include_memory 必须是布尔值")
            semantic_assist = body.get("semantic_assist", False)
            if not isinstance(semantic_assist, bool):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "semantic_assist 必须是布尔值")
            query_hint = body.get("query_hint", "")
            if query_hint is None:
                query_hint = ""
            if not isinstance(query_hint, str):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "query_hint 必须是字符串")
            if len(query_hint) > 1000 or "\x00" in query_hint:
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "query_hint 超出 1000 字符上限或包含非法控制字符")
            max_chars = _require_int(body, "max_chars", label="字符预算", default=32000, minimum=1, maximum=500000)
            token_budget = _require_int(body, "token_budget", label="Token 预算", default=8000, minimum=1, maximum=125000)
            req = SliceRequest(
                repo_path=str(repo_root(repo_path)),
                targets=targets,
                error_stack=error_stack,
                max_chars=max_chars,
                token_budget=token_budget,
                include_memory=include_memory,
                semantic_assist=semantic_assist,
                query_hint=query_hint.strip(),
            )
            with Storage(self.server.db_path) as db:
                pack = build_slice(req, storage=db)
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
                has_models = "models" in body and body["models"] is not None
                has_specs = "slot_specs" in body and body["slot_specs"] is not None
                if has_models == has_specs:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "请提供 models 或 slot_specs 中的一种候选配置")
                if has_models:
                    models = _require_str_list(body, "models", label="候选模型")
                    if len(models) != 2:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "盲评任务必须提供恰好两个候选模型名称")
                    specs = None
                else:
                    if self.headers.get_content_type() != "application/json":
                        raise ApiError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "invalid_type", "槽位配置需要 JSON 请求")
                    models = None
                    specs = _parse_slot_specs(body["slot_specs"])
                category = _require_str(body, "category", "task_category", label="任务类别", default="通用")
                max_chars = _require_int(body, "max_chars", label="字符预算", default=32000, minimum=1, maximum=500000)
                token_budget = _require_int(body, "token_budget", label="Token 预算", default=8000, minimum=1, maximum=125000)
                with Storage(self.server.db_path) as db:
                    created = self.server.create_run(
                        db,
                        repo_path,
                        targets,
                        title,
                        prompt,
                        test_cmd,
                        models,
                        slot_specs=specs,
                        category=category,
                        max_chars=max_chars,
                        token_budget=token_budget,
                    )
                    detail = _enrich_run_detail(db, created)
                self._send_json(HTTPStatus.CREATED, detail)
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET/POST /api/arena/runs")

        run_match = re.fullmatch(r"/api/arena/runs/([0-9a-f]{32})(?:/status)?", clean_path)
        if run_match:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET 查询盲评状态详情")
            run_id = run_match.group(1)
            with Storage(self.server.db_path) as db:
                detail = _enrich_run_detail(db, Arena(db).status(run_id))
            self.server.track_run_state(run_id, detail["status"])
            self._send_json(HTTPStatus.OK, detail)
            return

        artifact_match = re.fullmatch(r"/api/arena/runs/([0-9a-f]{32})/candidates/(slot_[ab])/artifact", clean_path)
        if artifact_match:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET 读取候选建议与执行摘要")
            run_id, slot = artifact_match.groups()
            with Storage(self.server.db_path) as db:
                run_row = db._run(run_id)
                revealed = bool(run_row["revealed"])
                public_cand = db.get_candidate(run_id, slot)
                identities = None if revealed else db._identity_pattern(run_id)
                artifact_file = _safe_artifact_file(db.path.parent, run_id, slot)
                artifact_md: str | None = None
                artifact_clipped = False
                if artifact_file is not None:
                    with artifact_file.open("rb") as stream:
                        raw_bytes = stream.read(MAX_ARTIFACT_READ_BYTES + 1)
                    if len(raw_bytes) > MAX_ARTIFACT_READ_BYTES:
                        artifact_clipped = True
                        raw_bytes = raw_bytes[:MAX_ARTIFACT_READ_BYTES]
                    artifact_md = raw_bytes.decode("utf-8", errors="replace")
                    if identities:
                        artifact_md = identities.sub("〔已隐藏〕", artifact_md)
                payload: dict[str, Any] = {
                    "run_id": run_id,
                    "slot_label": slot,
                    "revealed": revealed,
                    "status": public_cand["status"],
                    "has_artifact": artifact_md is not None,
                    "artifact_markdown": artifact_md,
                    "runner_truncated": bool(public_cand.get("runner_truncated")) or artifact_clipped,
                    "execution_summary": public_cand.get("execution_summary", ""),
                    "error_message": public_cand.get("error_message", ""),
                    "runner_duration_ms": public_cand.get("runner_duration_ms"),
                    "test_duration_ms": public_cand.get("test_duration_ms"),
                    "runner_exit_code": public_cand.get("runner_exit_code"),
                    "test_exit_code": public_cand.get("test_exit_code"),
                    "input_tokens": public_cand.get("input_tokens"),
                    "output_tokens": public_cand.get("output_tokens"),
                    "test_output": public_cand.get("test_output", ""),
                }
                if revealed:
                    for field_name in ("model_name", "runner_type", "reasoning_effort",
                                       "runner_stdout", "runner_stderr", "notes"):
                        payload[field_name] = public_cand.get(field_name)
            self._send_json(HTTPStatus.OK, payload)
            return

        cancel_match = re.fullmatch(r"/api/arena/runs/([0-9a-f]{32})/cancel", clean_path)
        if cancel_match:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 POST 取消当前轮次自动执行")
            run_id = cancel_match.group(1)
            self._read_json_body(allow_empty=True)
            with Storage(self.server.db_path) as db:
                cancelled = Arena(db).cancel(run_id)
                detail = _enrich_run_detail(db, cancelled)
            self.server.track_run_state(run_id, detail["status"])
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

        apply_match = re.fullmatch(r"/api/arena/runs/([0-9a-f]{32})/apply", clean_path)
        if apply_match:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 POST 预检或应用胜者补丁")
            run_id = apply_match.group(1)
            body = self._read_json_body(allow_empty=True)
            dry_run = body.get("dry_run", True)
            if not isinstance(dry_run, bool):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "dry_run 必须是布尔值")
            with Storage(self.server.db_path) as db:
                applied = Arena(db).apply_winner_patch(run_id, dry_run=dry_run)
            self._send_json(HTTPStatus.OK, applied)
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
                patch_file = safe_child_path(db.path.parent, "patches", run_id, f"{winner}.patch", label="补丁导出目录")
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

        if clean_path == "/api/pipelines/template":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/pipelines/template")
            self._send_json(HTTPStatus.OK, {"template": pipeline_template()})
            return

        if clean_path == "/api/pipelines":
            if method == "GET":
                with Storage(self.server.db_path) as db:
                    items = _list_pipelines(db)
                self._send_json(HTTPStatus.OK, {"pipelines": items})
                return
            if method == "POST":
                body = self._read_json_body()
                repo_path = _require_str(body, "repo_path", label="仓库路径")
                targets = _require_str_list(body, "targets", label="切片目标")
                task_text = _require_str(body, "task", "prompt", label="任务说明")
                if "test_cmd" not in body:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "缺少必填字段：验收命令")
                test_cmd = _parse_test_cmd(body["test_cmd"])
                definition = body.get("definition")
                if definition is not None and not isinstance(definition, dict):
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "definition 必须是 JSON 对象")
                with Storage(self.server.db_path) as db:
                    created = self.server.create_pipeline(db, repo_path, targets, task_text, test_cmd, definition)
                self._send_json(HTTPStatus.CREATED, created)
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET/POST /api/pipelines")

        pipe_match = re.fullmatch(r"/api/pipelines/([0-9a-f]{32})", clean_path)
        if pipe_match:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/pipelines/{id}")
            pipe_id = pipe_match.group(1)
            step_param = query.get("step", [None])[0]
            step_no: int | None = None
            if step_param is not None:
                try:
                    step_no = int(step_param)
                except ValueError as exc:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "step 参数必须是正整数") from exc
                if step_no < 1:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "step 参数必须是正整数")
            with Storage(self.server.db_path) as db:
                detail = Pipeline(db).status(pipe_id, step=step_no)
            self.server.track_pipeline_state(pipe_id, detail["status"])
            self._send_json(HTTPStatus.OK, detail)
            return

        pipe_resume_match = re.fullmatch(r"/api/pipelines/([0-9a-f]{32})/resume", clean_path)
        if pipe_resume_match:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 POST 恢复流水线")
            pipe_id = pipe_resume_match.group(1)
            body = self._read_json_body(allow_empty=True)
            step_val = body.get("step", body.get("expected_step"))
            if step_val is not None and (isinstance(step_val, bool) or not isinstance(step_val, int) or step_val < 1):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "step 必须是正整数")
            review_val = body.get("review_result", body.get("review"))
            if review_val is not None and not isinstance(review_val, dict):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "review_result 必须是 JSON 对象")
            with Storage(self.server.db_path) as db:
                resumed = Pipeline(db).resume(pipe_id, review=review_val, expected_step=step_val)
            self.server.track_pipeline_state(pipe_id, resumed["status"])
            self._send_json(HTTPStatus.OK, resumed)
            return

        pipe_cancel_match = re.fullmatch(r"/api/pipelines/([0-9a-f]{32})/cancel", clean_path)
        if pipe_cancel_match:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 POST 取消流水线")
            pipe_id = pipe_cancel_match.group(1)
            self._read_json_body(allow_empty=True)
            with Storage(self.server.db_path) as db:
                cancelled = Pipeline(db).cancel(pipe_id)
            self.server.track_pipeline_state(pipe_id, cancelled["status"])
            self._send_json(HTTPStatus.OK, cancelled)
            return

        pipe_cleanup_match = re.fullmatch(r"/api/pipelines/([0-9a-f]{32})/cleanup", clean_path)
        if pipe_cleanup_match:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 POST 清理流水线工作区")
            pipe_id = pipe_cleanup_match.group(1)
            self._read_json_body(allow_empty=True)
            with Storage(self.server.db_path) as db:
                cleaned = Pipeline(db).cleanup(pipe_id)
            self.server.track_pipeline_state(pipe_id, cleaned["status"])
            self._send_json(HTTPStatus.OK, cleaned)
            return

        if clean_path == "/api/memory":
            if method == "GET":
                target_repo = query.get("repo", [str(PROJECT_ROOT)])[0].strip() or str(PROJECT_ROOT)
                category = query.get("category", [None])[0]
                if category in ("", "all"):
                    category = None
                include_inactive = query.get("include_inactive", ["0"])[0] in ("1", "true")
                raw_q = query.get("query", [""])[0]
                if len(raw_q) > 1000 or "\x00" in raw_q:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "记忆检索词超出 1000 字符上限或包含非法控制字符")
                search_q = raw_q.strip()
                use_semantic = query.get("semantic", ["0"])[0] in ("1", "true")
                retrieval_meta = None
                with Storage(self.server.db_path) as db:
                    store = MemoryStore(db)
                    if search_q:
                        searched = store.search(
                            target_repo,
                            search_q,
                            category=category,
                            limit=50,
                            use_semantic=use_semantic,
                        )
                        facts = searched["facts"]
                        retrieval_meta = searched["retrieval_meta"]
                    else:
                        facts = store.list(target_repo, category=category, include_inactive=include_inactive)
                    exported = store.export(target_repo)
                self._send_json(HTTPStatus.OK, {
                    "repo_path": exported["repo_path"],
                    "query": search_q,
                    "semantic": use_semantic,
                    "facts": facts,
                    "count": len(facts),
                    "active_total": exported["count"],
                    "retrieval_meta": retrieval_meta,
                    "markdown": exported["markdown"],
                    "categories": list(FACT_CATEGORIES),
                })
                return
            if method == "POST":
                body = self._read_json_body()
                repo_path = _require_str(body, "repo_path", label="仓库路径")
                category = _require_str(body, "category", label="记忆分类")
                key = _require_str(body, "key", label="记忆键")
                summary = _require_str(body, "summary", label="记忆摘要")
                source_ref = _require_str(body, "source_ref", label="来源标识", default="manual")
                conf_raw = body.get("confidence", 0.85)
                if isinstance(conf_raw, bool) or not isinstance(conf_raw, (int, float)) or not (0.0 <= float(conf_raw) <= 1.0):
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "置信度必须在 0 到 1 之间")
                with Storage(self.server.db_path) as db:
                    saved = MemoryStore(db).save_fact(
                        repo_path, category, key, summary, source_ref, confidence=float(conf_raw)
                    )
                self._send_json(HTTPStatus.CREATED, saved)
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET/POST /api/memory")

        if clean_path == "/api/memory/extract":
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 POST /api/memory/extract")
            body = self._read_json_body()
            repo_path = _require_str(body, "repo_path", label="仓库路径")
            commit = body.get("commit")
            from_run = body.get("from_run")
            from_pipeline = body.get("from_pipeline")
            diff_text = body.get("diff_text")
            for name, val in (("commit", commit), ("from_run", from_run), ("from_pipeline", from_pipeline), ("diff_text", diff_text)):
                if val is not None and not isinstance(val, str):
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", f"{name} 必须是字符串")
            commit = commit.strip() if isinstance(commit, str) and commit.strip() else None
            from_run = from_run.strip() if isinstance(from_run, str) and from_run.strip() else None
            from_pipeline = from_pipeline.strip() if isinstance(from_pipeline, str) and from_pipeline.strip() else None
            use_ollama = body.get("use_ollama", False)
            if not isinstance(use_ollama, bool):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "use_ollama 必须是布尔值")
            ollama_model = _require_str(body, "ollama_model", label="本地模型名称", default="qwen3.5:9b")
            with Storage(self.server.db_path) as db:
                extracted = MemoryStore(db).extract(
                    repo_path,
                    commit=commit,
                    from_run=from_run,
                    from_pipeline=from_pipeline,
                    diff_text=diff_text,
                    use_ollama=use_ollama,
                    ollama_model=ollama_model,
                )
            self._send_json(HTTPStatus.OK, extracted)
            return

        mem_del_match = re.fullmatch(r"/api/memory/([0-9a-f]{32})", clean_path)
        if mem_del_match:
            if method != "DELETE":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 DELETE /api/memory/{fact_id}")
            fact_id = mem_del_match.group(1)
            hard = query.get("hard", ["0"])[0] in ("1", "true")
            self._read_json_body(allow_empty=True)
            with Storage(self.server.db_path) as db:
                pruned = MemoryStore(db).prune(fact_id, hard=hard)
            self._send_json(HTTPStatus.OK, pruned)
            return

        if clean_path == "/api/ledger/summary":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/ledger/summary")
            category = query.get("category", [None])[0]
            with Storage(self.server.db_path) as db:
                all_rows = db.ledger_summary()
            self._send_json(HTTPStatus.OK, _aggregate_ledger(all_rows, category))
            return

        if clean_path == "/api/ledger/stats":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/ledger/stats")
            raw_cat = query.get("category", [None])[0]
            cat_filter = None if raw_cat in (None, "", "all") else raw_cat.strip()
            with Storage(self.server.db_path) as db:
                routes = db.route_stats(cat_filter)
            tier_counts = {"reliable": 0, "preliminary": 0, "insufficient": 0}
            for item in routes:
                tier = item.get("confidence_tier", "insufficient")
                if tier in tier_counts:
                    tier_counts[tier] += 1
            self._send_json(HTTPStatus.OK, {
                "selected_category": cat_filter or "all",
                "routes": routes,
                "summary": {
                    "total_routes": len(routes),
                    "reliable_count": tier_counts["reliable"],
                    "preliminary_count": tier_counts["preliminary"],
                    "insufficient_count": tier_counts["insufficient"],
                    "policy_note": "样本数 < 3 标记为 insufficient（样本不足，不作自动路由推荐），3–9 为 preliminary，≥ 10 为 reliable。",
                },
            })
            return

        if clean_path == "/api/ledger/recommend":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", "仅支持 GET /api/ledger/recommend")
            raw_cat = query.get("category", [None])[0]
            if isinstance(raw_cat, str) and (len(raw_cat) > 200 or "\x00" in raw_cat):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "任务类别参数超出长度上限或包含非法控制字符")
            cat_filter = None if raw_cat in (None, "", "all") else raw_cat.strip() or None
            raw_bias = query.get("bias", ["balanced"])[0]
            if not isinstance(raw_bias, str) or "\x00" in raw_bias:
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "路由偏好参数无效")
            bias = raw_bias.strip() or "balanced"
            if bias not in WEIGHTS:
                raise ApiError(
                    HTTPStatus.BAD_REQUEST,
                    "bad_request",
                    f"不支持的路由偏好：{bias}（可选：{', '.join(WEIGHTS)}）",
                )
            has_db = self.server.db_path.is_file() and self.server.db_path.stat().st_size > 0
            runners_snapshot = self.server.probe_runners(force=False)
            conn_ctx = Storage(self.server.db_path, readonly=True) if has_db else nullcontext(None)
            with conn_ctx as db:
                rec = ModelRouter(db).recommend(
                    cat_filter,
                    bias=bias,
                    available_runners=runners_snapshot,
                )
            self._send_json(HTTPStatus.OK, rec)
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
