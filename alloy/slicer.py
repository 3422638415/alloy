"""Python AST 与多语言轻量静态切片。所有位置均为原文件的一基闭区间。"""

import ast
import copy
import os
import tokenize
from concurrent.futures import CancelledError
from dataclasses import dataclass
from pathlib import Path

from .embeddings import hybrid_rank
from .lang_slicers import MultiLangSource, _is_test_file, collect_multilang_context, language_family
from .memory import MAX_SLICE_FACTS, _tokenize_keywords, format_slice_memory, select_relevant_facts
from .models import Section, SlicePack, SliceRequest
from .process import cancel_scope, git, repo_root
from .runners.ollama_http import DEFAULT_EMBED_MODEL, OllamaHttpRunner
from .storage import DATA_DIR, Storage

MAX_SEMANTIC_SECTIONS = 5
MAX_SEMANTIC_CANDIDATES = 160

DEFINITIONS = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
SKIP = {".git", ".alloy_worktrees", ".venv", "venv", "__pycache__", "node_modules",
        ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache"}


def module_name(path: str) -> str:
    parts = list(Path(path).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def first_line(node) -> int:
    return min([node.lineno, *(d.lineno for d in node.decorator_list)])


def signature(node) -> str:
    # 浅拷贝保留参数、装饰器、泛型与返回注解，仅替换实现体。
    stub = copy.copy(node)
    stub.body = [node.body[0]] if ast.get_docstring(node, clean=False) is not None else []
    stub.body.append(ast.Expr(value=ast.Constant(value=Ellipsis)))
    return ast.unparse(stub)


@dataclass
class Call:
    scope: tuple[str, ...]
    node: ast.expr
    callee: ast.expr


class Source(ast.NodeVisitor):
    def __init__(self, path: str, text: str):
        self.path = path
        self.module = module_name(path)
        self.text = text
        self.lines = text.splitlines(keepends=True)
        self.defs = {}
        self.imports = {}
        self.locals = set()
        self.calls = []
        self.scope = ()
        self.error = None
        try:
            self.visit(ast.parse(text, filename=path))
        except (SyntaxError, ValueError, RecursionError) as exc:
            self.error = f"{path}：无法建立 AST（{type(exc).__name__}）"

    def definition(self, node):
        outer = self.scope
        for expr in node.decorator_list:
            if isinstance(expr, (ast.Name, ast.Attribute)):
                self.calls.append(Call(outer, expr, expr))
            self.visit(expr)
        if isinstance(node, ast.ClassDef):
            for expr in [*node.bases, *node.keywords]:
                self.visit(expr)
        else:
            self.visit(node.args)
        self.scope += (node.name,)
        self.defs[self.scope] = node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in ast.walk(node.args):
                if isinstance(arg, ast.arg):
                    self.locals.add((self.scope, arg.arg))
        for child in node.body:
            self.visit(child)
        self.scope = outer

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = definition

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Store):
            self.locals.add((self.scope, node.id))

    def visit_Import(self, node):
        for alias in node.names:
            name = alias.asname or alias.name.split(".")[0]
            self.imports[self.scope, name] = alias.name if alias.asname else name

    def visit_ImportFrom(self, node):
        parts = self.module.split(".")
        if Path(self.path).name != "__init__.py":
            parts.pop()
        prefix = parts[:len(parts) + 1 - node.level] if node.level else []
        if node.module:
            prefix.append(node.module)
        for alias in node.names:
            self.imports[self.scope, alias.asname or alias.name] = ".".join([*prefix, alias.name])

    def visit_Call(self, node):
        self.calls.append(Call(self.scope, node, node.func))
        self.generic_visit(node)

    def resolve(self, expr, scope, symbols, classes):
        tail = []
        while isinstance(expr, ast.Attribute):
            tail.insert(0, expr.attr)
            expr = expr.value
        if isinstance(expr, ast.Call):
            receiver = self.resolve(expr.func, scope, symbols, classes)
            if receiver in classes:
                path, owner = receiver
                key = ".".join(filter(None, (module_name(path), *owner, *tail)))
                return symbols.get(key)
        if not isinstance(expr, ast.Name):
            return None
        name = expr.id
        for length in range(len(scope), -1, -1):
            current = scope[:length]
            if name in {"self", "cls"} and isinstance(self.defs.get(current), ast.ClassDef):
                return symbols.get(".".join(filter(None, (self.module, *current, *tail))))
            binding = self.imports.get((current, name))
            if binding:
                return symbols.get(".".join((binding, *tail)))
            if (*current, name) in self.defs:
                return symbols.get(".".join(filter(None, (self.module, *current, name, *tail))))
            if (current, name) in self.locals and name not in {"self", "cls"}:
                break
        return None

    def excerpt(self, start, end):
        return "".join(self.lines[start - 1:end]).rstrip("\r\n")


def _check_cancel():
    event = cancel_scope.get()
    if event and event.is_set():
        raise CancelledError


def load_sources(root):
    sources, warnings = {}, []
    for folder, dirs, files in os.walk(root):
        parent = Path(folder)
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not (parent / d).is_symlink()
                          and not (parent / d / ".git").exists())
        for name in sorted(files):
            _check_cancel()
            path = parent / name
            if not name.endswith(".py") or path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            try:
                with tokenize.open(path) as stream:
                    source = Source(rel, stream.read())
            except (OSError, UnicodeError, SyntaxError, LookupError):
                warnings.append(f"{rel}：无法读取 Python 源码")
                continue
            sources[rel] = source
            if source.error:
                warnings.append(source.error)
    return sources, warnings


def load_multilang_sources(root: Path, families: set[str]):
    sources, warnings = {}, []
    for folder, dirs, files in os.walk(root):
        parent = Path(folder)
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not (parent / d).is_symlink()
                          and not (parent / d / ".git").exists())
        for name in sorted(files):
            _check_cancel()
            path = parent / name
            family = language_family(name)
            if family not in families or path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                warnings.append(f"{rel}：无法读取源码文件")
                continue
            source = MultiLangSource(rel, text, family)
            sources[rel] = source
            if source.error:
                warnings.append(source.error)
    return sources, warnings


def _load_memory_section(
    root: Path,
    request: SliceRequest,
    *,
    storage: Storage | None,
    db_path: str | Path | None,
    use_semantic: bool = False,
    embed_model: str = DEFAULT_EMBED_MODEL,
    embed_runner: OllamaHttpRunner | None = None,
) -> tuple[Section | None, int, dict | None]:
    facts: list[dict] = []
    meta: dict | None = None
    if storage is not None:
        facts, meta = select_relevant_facts(
            storage, root, request.targets, error_stack=request.error_stack,
            query_text=request.query_hint, limit=MAX_SLICE_FACTS,
            use_semantic=use_semantic, embed_model=embed_model,
            runner=embed_runner, return_meta=True,
        )
    else:
        candidate_db = Path(db_path) if db_path is not None else (DATA_DIR / "alloy.db")
        if candidate_db.is_file():
            with Storage(candidate_db) as db:
                facts, meta = select_relevant_facts(
                    db, root, request.targets, error_stack=request.error_stack,
                    query_text=request.query_hint, limit=MAX_SLICE_FACTS,
                    use_semantic=use_semantic, embed_model=embed_model,
                    runner=embed_runner, return_meta=True,
                )
    if not facts:
        return None, 0, meta
    formatted = format_slice_memory(facts)
    if not formatted:
        return None, 0, meta
    return Section("memory", "项目记忆", formatted), len(facts), meta


def _collect_semantic_sections(
    root: Path,
    request: SliceRequest,
    target_sections: list[Section],
    py_sources: dict[str, Source],
    ml_sources: dict[str, MultiLangSource],
    py_selected: set[tuple[str, tuple[str, ...]]],
    ml_selected: set[tuple[str, tuple[str, ...]]],
    existing_dep_sources: set[str],
    *,
    storage: Storage | None,
    db_path: str | Path | None,
    embed_model: str,
    embed_runner: OllamaHttpRunner | None,
) -> tuple[list[Section], dict]:
    """对同仓非直接依赖的函数/类签名做增量向量缓存与 RRF 检索，最多补充 5 条跨文件符号签名。"""
    query_chunks: list[str] = []
    if request.query_hint.strip():
        query_chunks.append(request.query_hint.strip())
    if request.targets:
        query_chunks.append(" ".join(request.targets))
    if request.error_stack.strip():
        query_chunks.append(request.error_stack.strip()[:400])
    for sec in target_sections[:2]:
        query_chunks.append(sec.text[:600])
    query_text = "\n".join(query_chunks).strip()
    query_tokens = _tokenize_keywords(query_text)

    candidate_meta: dict[str, Section] = {}
    candidates: list[dict] = []

    def _add_candidate(cid: str, path: str, sig: str, start: int, end: int):
        if cid in existing_dep_sources or cid in candidate_meta:
            return
        summary_text = f"{cid}\n{sig[:600]}"
        cand_tokens = _tokenize_keywords(summary_text)
        overlap = query_tokens & cand_tokens
        lex_score = min(8.0, len(overlap) * 1.5) if overlap else 0.0
        candidate_meta[cid] = Section("semantic", cid, sig, start, end)
        candidates.append({
            "id": cid,
            "text": summary_text,
            "lexical_score": lex_score,
            "tie_breaker": cid,
        })

    for rel, src in sorted(py_sources.items()):
        _check_cancel()
        name = Path(rel).name
        if name.startswith("test_") or rel.endswith("_test.py"):
            continue
        for scope, node in src.defs.items():
            if (rel, scope) in py_selected:
                continue
            cid = f"{rel}:{'.'.join(scope)}"
            _add_candidate(cid, rel, signature(node), first_line(node), node.end_lineno)

    for rel, src in sorted(ml_sources.items()):
        _check_cancel()
        if _is_test_file(rel, src.family):
            continue
        for scope, sym in src.defs.items():
            if (rel, scope) in ml_selected:
                continue
            cid = f"{rel}:{'.'.join(scope)}"
            _add_candidate(cid, rel, sym.signature, sym.start_line, sym.end_line)

    if not candidates or not query_text:
        return [], {
            "match_mode": "hybrid",
            "model": embed_model,
            "cache_hits": 0,
            "cache_misses": 0,
            "fallback_reason": None,
        }

    if len(candidates) > MAX_SEMANTIC_CANDIDATES:
        candidates.sort(key=lambda c: (c["lexical_score"], c["id"]), reverse=True)
        candidates = candidates[:MAX_SEMANTIC_CANDIDATES]

    def _run_rank(active_db: Storage | None):
        return hybrid_rank(
            query_text,
            candidates,
            db=active_db,
            use_semantic=True,
            model=embed_model,
            runner=embed_runner,
            top_k=MAX_SEMANTIC_SECTIONS,
            repo_path=root,
        )

    if storage is not None:
        ranked = _run_rank(storage)
    else:
        candidate_db = Path(db_path) if db_path is not None else (DATA_DIR / "alloy.db")
        if db_path is not None or candidate_db.is_file():
            with Storage(candidate_db) as temp_db:
                ranked = _run_rank(temp_db)
        else:
            ranked = _run_rank(None)

    sections = [candidate_meta[hit.id] for hit in ranked.hits if hit.id in candidate_meta]
    return sections, ranked.meta()


def build_slice(
    request: SliceRequest,
    *,
    include_memory: bool | None = None,
    semantic_assist: bool | None = None,
    query_hint: str | None = None,
    storage: Storage | None = None,
    db_path: str | Path | None = None,
    embed_runner: OllamaHttpRunner | None = None,
    embed_model: str = DEFAULT_EMBED_MODEL,
) -> SlicePack:
    if not request.targets or min(request.max_chars, request.token_budget) <= 0:
        raise ValueError("至少指定一个目标，字符与 Token 预算必须为正数")
    use_memory = request.include_memory if include_memory is None else bool(include_memory)
    use_semantic = request.semantic_assist if semantic_assist is None else bool(semantic_assist)
    hint = request.query_hint if query_hint is None else str(query_hint)
    if (request.include_memory != use_memory or request.semantic_assist != use_semantic
            or request.query_hint != hint):
        request = SliceRequest(
            request.repo_path, list(request.targets), request.error_stack,
            request.max_chars, request.token_budget,
            include_memory=use_memory, semantic_assist=use_semantic, query_hint=hint,
        )
    root = repo_root(request.repo_path)

    # 先校验目标路径并判定所需语言切片器
    parsed_targets: list[tuple[str, str, str, str | None]] = []
    need_py = False
    ml_families: set[str] = set()
    for target in dict.fromkeys(request.targets):
        name, _, symbol = target.partition(":")
        path = Path(name)
        if path.is_absolute():
            if not path.is_relative_to(root):
                raise ValueError(f"目标超出仓库：{name}")
            path = path.relative_to(root)
        if ".." in path.parts:
            raise ValueError(f"目标超出仓库：{name}")
        rel = path.as_posix()
        if rel.endswith(".py"):
            need_py = True
            parsed_targets.append((target, rel, symbol, "python"))
        else:
            family = language_family(rel)
            if family is None:
                raise ValueError(f"无效或不支持的源码文件：{name}")
            ml_families.add(family)
            parsed_targets.append((target, rel, symbol, family))

    py_sources, warnings = load_sources(root) if need_py else ({}, [])
    ml_sources: dict[str, MultiLangSource] = {}
    if ml_families:
        ml_sources, ml_warnings = load_multilang_sources(root, ml_families)
        warnings.extend(ml_warnings)

    symbols, classes = {}, set()
    for source in py_sources.values():
        _check_cancel()
        for scope in source.defs:
            key = ".".join(filter(None, (source.module, *scope)))
            symbols[key] = (source.path, scope)
            if isinstance(source.defs[scope], ast.ClassDef):
                classes.add(symbols[key])
            if key.startswith("src.") and key[4:] not in symbols:
                symbols[key[4:]] = (source.path, scope)

    sections: list[Section] = []
    memory_hits = 0
    memory_meta: dict | None = None
    if use_memory:
        mem_section, memory_hits, memory_meta = _load_memory_section(
            root, request, storage=storage, db_path=db_path,
            use_semantic=use_semantic, embed_model=embed_model, embed_runner=embed_runner,
        )
        if mem_section is not None:
            sections.append(mem_section)

    py_selected, py_ranges = set(), {}
    ml_selected, ml_ranges = set(), {}
    target_sections: list[Section] = []

    for target, rel, symbol, kind in parsed_targets:
        if kind == "python":
            if rel not in py_sources:
                raise ValueError(f"无效或不可读的 Python 文件：{rel}")
            source = py_sources[rel]
            if symbol:
                scope = tuple(symbol.split("."))
                if scope not in source.defs:
                    raise ValueError(f"未找到符号：{target}")
                node = source.defs[scope]
                start, end = first_line(node), node.end_lineno
                text = source.excerpt(start, end)
            else:
                start, end, text = 1, len(source.lines), source.text
            for scope, node in source.defs.items():
                if start <= node.lineno <= end:
                    py_selected.add((rel, scope))
            py_ranges.setdefault(rel, []).append((start, end))
            sec = Section("target", target, text, start, end)
            target_sections.append(sec)
            sections.append(sec)
        else:
            if rel not in ml_sources:
                raise ValueError(f"无效或不可读的源码文件：{rel}")
            source = ml_sources[rel]
            if symbol:
                norm_scope = tuple(p for p in symbol.replace("::", ".").split(".") if p)
                sym = source.defs.get(norm_scope)
                if sym is None:
                    # 允许仅传末段名且在同文件唯一命中
                    matches = [d for sc, d in source.defs.items() if sc[-1:] == norm_scope]
                    if len(matches) == 1:
                        sym = matches[0]
                if sym is None:
                    raise ValueError(f"未找到符号：{target}")
                start, end = sym.start_line, sym.end_line
                text = source.excerpt(start, end)
            else:
                start, end, text = 1, len(source.lines), source.text
            for scope, sym in source.defs.items():
                if start <= sym.start_line <= end:
                    ml_selected.add((rel, scope))
            ml_ranges.setdefault(rel, []).append((start, end))
            sec = Section("target", target, text, start, end)
            target_sections.append(sec)
            sections.append(sec)

    if request.error_stack:
        sections.append(Section("stack", "", request.error_stack))

    dependencies, callers, tests = {}, {}, {}
    if need_py:
        test_names = {pattern.format(Path(rel).stem) for rel in py_ranges for pattern in ("test_{}", "{}_test")}
        for source in py_sources.values():
            _check_cancel()
            is_test = Path(source.path).name.startswith("test_") or source.path.endswith("_test.py")
            related = Path(source.path).stem in test_names
            for call in source.calls:
                ref = source.resolve(call.callee, call.scope, symbols, classes)
                if ref is None:
                    continue
                line = call.node.lineno
                inside = any(a <= line <= b for a, b in py_ranges.get(source.path, []))
                if inside and ref not in py_selected:
                    other, scope = ref
                    node = py_sources[other].defs[scope]
                    dependencies[ref] = Section("dependency", other + ":" + ".".join(scope),
                                                 signature(node), first_line(node), node.end_lineno)
                if ref in py_selected and not inside:
                    related = True
                    a, b = max(1, line-5), min(len(source.lines), call.node.end_lineno+5)
                    callers[source.path, a, b] = Section("caller", f"{source.path}:{a}-{b}",
                                                          source.excerpt(a, b), a, b)
            if is_test and related:
                for scope, node in source.defs.items():
                    if scope[-1].startswith("test") and (source.path, scope) not in py_selected:
                        tests[source.path, scope] = Section("test", source.path + ":" + ".".join(scope),
                                                             signature(node), first_line(node), node.end_lineno)

    ml_deps, ml_callers, ml_tests = ([], [], [])
    if ml_sources:
        ml_deps, ml_callers, ml_tests = collect_multilang_context(ml_sources, ml_selected, ml_ranges)

    semantic_sections: list[Section] = []
    sem_meta: dict | None = None
    if use_semantic:
        existing_deps = {s.source for s in [*dependencies.values(), *ml_deps]}
        semantic_sections, sem_meta = _collect_semantic_sections(
            root, request, target_sections, py_sources, ml_sources,
            py_selected, ml_selected, existing_deps,
            storage=storage, db_path=db_path,
            embed_model=embed_model, embed_runner=embed_runner,
        )
        if sem_meta.get("fallback_reason"):
            warnings.append(f"语义检索已降级为词法模式：{sem_meta['fallback_reason']}")

    sections.extend([
        *dependencies.values(), *ml_deps,
        *callers.values(), *ml_callers,
        *semantic_sections,
        *tests.values(), *ml_tests,
    ])
    try:
        history = git(root, "log", "-3", "--oneline", "--no-decorate").decode(errors="replace").strip()
        if history:
            sections.append(Section("history", "Git", history))
    except ValueError:
        warnings.append("无法读取 Git 提交历史")

    limit = min(request.max_chars, request.token_budget * 4)
    kept, used, truncated = [], 0, False
    for section in sections:
        overhead = len(section.header()) + (2 if kept else 0)
        available = limit - used - overhead
        if available < len(section.text):
            truncated = True
            if available > 0:
                section.text = section.text[:available]
                kept.append(section)
                used += overhead + available
            break
        kept.append(section)
        used += overhead + len(section.text)

    semantic_added = sum(1 for sec in kept if sec.kind == "semantic")
    cache_hits = (sem_meta["cache_hits"] if sem_meta else 0) + (memory_meta["cache_hits"] if memory_meta else 0)
    cache_misses = (sem_meta["cache_misses"] if sem_meta else 0) + (memory_meta["cache_misses"] if memory_meta else 0)
    mode = sem_meta["match_mode"] if sem_meta else "lexical"
    fallback_reason = (sem_meta or {}).get("fallback_reason") or (memory_meta or {}).get("fallback_reason")
    retrieval_meta = {
        "mode": mode,
        "model": embed_model if use_semantic else None,
        "cache_hits": cache_hits,
        "cache_misses": cache_misses,
        "semantic_added": semantic_added,
        "memory_hits": memory_hits,
        "memory_mode": memory_meta["match_mode"] if memory_meta else None,
        "fallback_reason": fallback_reason,
    }

    full = sum(len(s.text) for s in py_sources.values()) + sum(len(s.text) for s in ml_sources.values())
    full_tokens, tokens = (full + 3) // 4, (used + 3) // 4
    return SlicePack(request, kept, full, used, full_tokens, tokens,
                     1 - tokens / full_tokens if full_tokens else 0.0, truncated, warnings,
                     retrieval_meta=retrieval_meta)
