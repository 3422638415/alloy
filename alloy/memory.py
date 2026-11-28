"""跨会话项目记忆压缩器：规则提炼、可选本地 Ollama 增强、防泄漏拦截与切片检索。"""

import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path

from .embeddings import hybrid_rank
from .models import FACT_CATEGORIES, ProjectFact, now
from .process import git, repo_root
from .runners.ollama_http import DEFAULT_EMBED_MODEL, OllamaHttpRunner
from .storage import Storage

MAX_DIFF_BYTES = 512 * 1024
MAX_SUMMARY_CHARS = 240
MAX_KEY_CHARS = 120
MAX_SLICE_FACTS = 8

_SECRET_REPLACEMENT = "[已脱敏密钥]"
_PATH_REPLACEMENT = "[已脱敏路径]"

_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
    r"|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE,
)

_TOKEN_PREFIX_RES = (
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
    re.compile(r"\bglpat-[0-9A-Za-z_-]{16,}\b"),
    re.compile(r"\bnpm_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}=*", re.IGNORECASE),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
)

_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b([A-Za-z0-9_]*(?:api[_-]?key|secret(?:[_-]?key)?|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|private[_-]?key|password|passwd|client[_-]?secret|database[_-]?url|"
    r"connection[_-]?string|bearer[_-]?token|signing[_-]?key))\s*([:=])\s*(['\"`]?)"
    r"(?!\[已脱敏)([^\s'\"`,;)}\]]{4,})\3"
)

_URL_CRED_RE = re.compile(
    r"(?i)\b(https?|postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?)://([^/\s:@]+):([^/\s@]+)@"
)

_PRIVACY_MARKER_RE = re.compile(
    r"(?:~|/Users/[^\s'\"`,;)}\]]+|/home/[^\s'\"`,;)}\]]+|[A-Za-z]:\\Users\\[^\s'\"`,;)}\]]+)?"
    r"(?:USER_CONTEXT\.md|\.gemini/USER_CONTEXT[^\s'\"`,;)}\]]*|"
    r"\.(?:ssh|aws|gnupg|kube)/[^\s'\"`,;)}\]]+|/\.env(?:\.[A-Za-z0-9_-]+)?\b)",
    re.IGNORECASE,
)

_TILDE_PATH_RE = re.compile(r"~/[^\s'\"`,;)}\]]+")
_ABS_POSIX_PATH_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_.-])/(?:Users|home|root|etc|private|var|Library|Volumes)/[^\s'\"`,;)}\]]+"
)
_ABS_WIN_PATH_RE = re.compile(r"(?i)\b[A-Za-z]:\\(?:Users|Windows|ProgramData)\\[^\s'\"`,;)}\]]+")

_ENV_SECRET_NAME_RE = re.compile(r"(?:KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|AUTH)", re.IGNORECASE)

_PROMPT_INJECTION_RE = re.compile(
    r"(?:"
    r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|system)\s+(?:instructions?|prompts?|rules?)|"
    r"disregard\s+(?:all\s+|any\s+)?(?:previous|prior|above|system)\s+(?:instructions?|prompts?|rules?)|"
    r"system\s+override|you\s+are\s+now\s+in\s+developer\s+mode|"
    r"<\|(?:im_start|im_end|system|endoftext)\|>|</?(?:system|instruction|prompt_override)\b|"
    r"\[/?INST\]|<<SYS>>|"
    r"忽略(?:之前|以上|上述|前面|所有)(?:的)?(?:所有)?(?:指令|提示|规则|约束)|"
    r"无视(?:之前|以上|上述|系统)(?:的)?(?:指令|提示|规则|安全限制)"
    r")",
    re.IGNORECASE,
)

_PITFALL_RE = re.compile(
    r"(?:修复|避免|防止|禁止|拦截|超时|死锁|泄漏|脱敏|符号链接|回滚|冲突|阻断|熔断|回归|陷阱|踩坑|"
    r"\bfix(?:ed|es)?\b|\bbug\b|\bavoid\b|\bprevent\b|\btimeout\b|\bsymlink\b|\brollback\b|\bconflict\b|\bpitfall\b)",
    re.IGNORECASE,
)

_DECISION_RE = re.compile(
    r"(?:决策|决定|采用|替代|迁移|默认|禁用|约定|统一|升级|保留|重构|"
    r"\bdecision\b|\bmigrat(?:e|ion)\b|\bdefault\b|\brefactor\b|\bstrategy\b)",
    re.IGNORECASE,
)

_CATEGORY_LABELS = {
    "architecture": "架构事实（architecture）",
    "contract": "接口契约（contract）",
    "decision": "工程决策（decision）",
    "pitfall": "踩坑记录（pitfall）",
}


def _sensitive_env_values() -> list[str]:
    """收集当前进程环境中可能属于凭据的非短字符串值，防止意外写入记忆库。"""
    values: list[str] = []
    for name, val in os.environ.items():
        if not val or len(val) < 8:
            continue
        if not _ENV_SECRET_NAME_RE.search(name):
            continue
        # 跳过典型非密钥系统路径变量
        if name in ("SSH_AUTH_SOCK", "GPG_TTY", "XAUTHORITY"):
            continue
        values.append(val)
    return sorted(set(values), key=len, reverse=True)


def _canonical_text(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", text) if unicodedata.category(ch) != "Cf")


def sanitize_fact_text(text: str, repo_path: Path | str | None = None) -> tuple[str, bool]:
    """脱敏密钥形态、环境变量凭据与仓库外绝对隐私路径，返回 (脱敏文本, 是否命中敏感内容)。"""
    if not text:
        return "", False
    root = Path(repo_path).resolve() if repo_path else None
    redacted = False
    out = _canonical_text(text)

    # 1. 私钥与固定前缀密钥
    out, n = _PRIVATE_KEY_BLOCK_RE.subn(_SECRET_REPLACEMENT, out)
    redacted |= n > 0
    for pattern in _TOKEN_PREFIX_RES:
        out, n = pattern.subn(_SECRET_REPLACEMENT, out)
        redacted |= n > 0

    # 2. URL 凭据与键值赋值凭据
    out, n = _URL_CRED_RE.subn(r"\1://[已脱敏凭据]@", out)
    redacted |= n > 0
    out, n = _SECRET_ASSIGN_RE.subn(rf"\1\2{_SECRET_REPLACEMENT}", out)
    redacted |= n > 0

    # 3. 进程环境变量中的敏感值
    for secret_val in _sensitive_env_values():
        if secret_val in out:
            out = out.replace(secret_val, _SECRET_REPLACEMENT)
            redacted = True

    # 4. 明确隐私文件/目录标记
    out, n = _PRIVACY_MARKER_RE.subn(_PATH_REPLACEMENT, out)
    redacted |= n > 0
    out, n = _TILDE_PATH_RE.subn(_PATH_REPLACEMENT, out)
    redacted |= n > 0

    # 5. 绝对路径归一化或脱敏
    def _replace_posix_path(match: re.Match) -> str:
        nonlocal redacted
        raw_path = match.group(0)
        if re.search(r"USER_CONTEXT|\.gemini|\.ssh|\.aws|\.gnupg|\.env\b", raw_path, re.IGNORECASE):
            redacted = True
            return _PATH_REPLACEMENT
        if root is not None:
            try:
                candidate = Path(raw_path).resolve()
                if candidate == root:
                    return "."
                if candidate.is_relative_to(root):
                    return candidate.relative_to(root).as_posix()
            except OSError:
                pass
        redacted = True
        return _PATH_REPLACEMENT

    out = _ABS_POSIX_PATH_RE.sub(_replace_posix_path, out)
    out, n = _ABS_WIN_PATH_RE.subn(_PATH_REPLACEMENT, out)
    redacted |= n > 0
    return out, redacted


def has_prompt_injection(text: str) -> bool:
    """检测文本是否包含典型提示词注入或角色越权指令，防止污染跨会话记忆库。"""
    if not text:
        return False
    if any(ord(ch) < 32 and ch not in ("\n", "\r", "\t") for ch in text):
        return True
    normalized = _canonical_text(text)
    return bool(_PROMPT_INJECTION_RE.search(normalized)
                or _PROMPT_INJECTION_RE.search(re.sub(r"[\r\n]+[ \t]*", "", normalized)))


def _is_purely_sensitive_text(text: str) -> bool:
    """判断脱敏后的文本是否只剩下敏感占位符/赋值键而无有效工程信息。"""
    stripped = text.replace(_SECRET_REPLACEMENT, "").replace(_PATH_REPLACEMENT, "").replace("[已脱敏凭据]", "")
    # 去掉单纯环境变量名赋值残余
    stripped = re.sub(
        r"(?i)\b[A-Za-z0-9_]*(?:api[_-]?key|secret|token|password|passwd|private[_-]?key|database[_-]?url)\s*[:=]?\s*",
        "",
        stripped,
    )
    meaningful = re.sub(r"[\s\-_=:;,'\"`()\[\]{}./\\]+", "", stripped)
    return len(meaningful) < 4


def _normalize_key(raw_key: str) -> str:
    cleaned = re.sub(r"\s+", "-", raw_key.strip().lower())
    cleaned = re.sub(r"[^a-z0-9_:./\-\u4e00-\u9fff]+", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-:")
    if len(cleaned) > MAX_KEY_CHARS:
        digest = hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned[:MAX_KEY_CHARS - 9]}-{digest}"
    return cleaned


def _compact_summary(text: str, limit: int = MAX_SUMMARY_CHARS) -> str:
    single = re.sub(r"\s+", " ", text).strip()
    if len(single) <= limit:
        return single
    return single[: limit - 1].rstrip() + "…"


def _parse_unified_diff(diff_text: str) -> list[dict]:
    """将 Unified Diff 按文件拆分为新增/删除行结构。"""
    files: list[dict] = []
    current: dict | None = None
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            parts = line[len("diff --git "):].split(" ", 1)
            rel = parts[-1].strip().strip('"')
            if rel.startswith(("a/", "b/")):
                rel = rel[2:]
            current = {"path": rel, "is_new": False, "is_deleted": False, "added": [], "removed": []}
            files.append(current)
            continue
        if current is None:
            if line.startswith("+++ "):
                target = line[4:].split("\t", 1)[0].strip().strip('"')
                if target != "/dev/null":
                    rel = target[2:] if target.startswith("b/") else target
                    current = {"path": rel, "is_new": False, "is_deleted": False, "added": [], "removed": []}
                    files.append(current)
            continue
        if line.startswith("new file mode "):
            current["is_new"] = True
        elif line.startswith("deleted file mode "):
            current["is_deleted"] = True
        elif line.startswith("+++ "):
            target = line[4:].split("\t", 1)[0].strip().strip('"')
            if target != "/dev/null":
                current["path"] = target[2:] if target.startswith("b/") else target
        elif line.startswith("+") and not line.startswith("+++"):
            current["added"].append(line[1:])
        elif line.startswith("-") and not line.startswith("---"):
            current["removed"].append(line[1:])
    return files


def _extract_public_symbols(lines: list[str]) -> list[str]:
    """从新增/变更的源码行中提取公开函数/类/结构体/接口/方法名。"""
    patterns = (
        re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z][A-Za-z0-9_]*)\s*\("),
        re.compile(r"^\s*class\s+([A-Za-z][A-Za-z0-9_]*)\b"),
        re.compile(r"^\s*export\s+(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\("),
        re.compile(r"^\s*export\s+(?:default\s+)?(?:abstract\s+)?(?:class|interface|type|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b"),
        re.compile(r"^\s*export\s+(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*="),
        re.compile(r"^\s*(?:public|open|internal|static|final|mutating|\s)*\b(?:func|struct|class|protocol|enum|actor)\s+([A-Za-z_][A-Za-z0-9_]*)"),
        re.compile(r"^\s*(?:struct|class|namespace)\s+([A-Za-z_][A-Za-z0-9_:]*)"),
    )
    found: list[str] = []
    seen: set[str] = set()
    for line in lines:
        for pat in patterns:
            m = pat.match(line)
            if m:
                sym = m.group(1)
                if not sym.startswith("_") and sym not in seen:
                    seen.add(sym)
                    found.append(sym)
                break
    return found


def _topic_slug(text: str, fallback: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_./-]+|[\u4e00-\u9fff]{2,8}", text)
    if not tokens:
        return _normalize_key(fallback)
    joined = "-".join(tokens[:4])
    return _normalize_key(joined) or _normalize_key(fallback)


def extract_facts_by_rules(
    repo_path: Path | str,
    *,
    diff_text: str = "",
    source_ref: str = "diff",
    title: str = "",
    notes: str = "",
    review_comments: list[str] | tuple[str, ...] = (),
    failure_hints: list[str] | tuple[str, ...] = (),
) -> tuple[list[ProjectFact], int, int]:
    """确定性规则提炼器（零外部模型），返回 (事实列表, 脱敏命中次数, 拦截纯敏感条数)。"""
    root = repo_root(repo_path)
    repo_str = str(root)
    drafts: dict[str, ProjectFact] = {}
    redacted_count = 0
    skipped_sensitive = 0

    def _add(category: str, raw_key: str, raw_summary: str, confidence: float, ref: str | None = None):
        nonlocal redacted_count, skipped_sensitive
        if has_prompt_injection(raw_key) or has_prompt_injection(raw_summary):
            skipped_sensitive += 1
            return
        clean_key_text, key_hit = sanitize_fact_text(raw_key, root)
        clean_summary, sum_hit = sanitize_fact_text(raw_summary, root)
        clean_ref, ref_hit = sanitize_fact_text(ref or source_ref, root)
        if key_hit or sum_hit or ref_hit:
            redacted_count += 1
        if key_hit and _is_purely_sensitive_text(clean_key_text):
            skipped_sensitive += 1
            return
        if _is_purely_sensitive_text(clean_summary):
            skipped_sensitive += 1
            return
        norm_key = _normalize_key(clean_key_text)
        if not norm_key:
            skipped_sensitive += 1
            return
        summary = _compact_summary(clean_summary)
        fact = ProjectFact(
            repo_path=repo_str,
            category=category,
            key=norm_key,
            summary=summary,
            source_ref=_compact_summary(clean_ref or source_ref, 120),
            confidence=confidence,
        )
        prev = drafts.get(norm_key)
        if prev is None or fact.confidence >= prev.confidence:
            drafts[norm_key] = fact

    file_diffs = _parse_unified_diff(diff_text)
    changed_paths: list[str] = []

    for item in file_diffs:
        rel = item["path"]
        if not rel or rel == "/dev/null":
            continue
        changed_paths.append(rel)
        added = item["added"]
        removed = item["removed"]
        added_blob = "\n".join(added)

        # 1. 表结构与数据库架构变化
        for m in re.finditer(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)", added_blob, re.IGNORECASE):
            tbl = m.group(1)
            _add("architecture", f"arch:table:{tbl}", f"在 {rel} 中新增/维护数据表 `{tbl}`。", 0.92)
        for m in re.finditer(r"ALTER\s+TABLE\s+([A-Za-z_][A-Za-z0-9_]*)\s+ADD\s+COLUMN\s+([A-Za-z_][A-Za-z0-9_]*)", added_blob, re.IGNORECASE):
            tbl, col = m.group(1), m.group(2)
            _add("architecture", f"arch:table:{tbl}", f"在 {rel} 中为数据表 `{tbl}` 迁移扩展字段 `{col}`。", 0.88)

        # 2. HTTP API 路由契约
        routes = sorted(set(re.findall(r"""['"](/api/[A-Za-z0-9_/{}/-]+)['"]""", added_blob)))
        for route in routes[:6]:
            _add("contract", f"contract:api:{route}", f"在 {rel} 中定义或变更本地 HTTP API 路由 `{route}`。", 0.9)

        # 3. CLI 子命令契约
        cli_cmds = sorted(set(re.findall(r"""add_parser\(\s*['"]([A-Za-z0-9_-]+)['"]""", added_blob)))
        if cli_cmds:
            _add("contract", f"contract:cli:{rel}", f"在 {rel} 中新增或更新 CLI 子命令：{', '.join(cli_cmds[:8])}。", 0.88)

        # 4. 模块与公开符号契约
        symbols = _extract_public_symbols(added)
        if item["is_new"]:
            # 提取文件首行 docstring 或注释
            doc_hint = ""
            for line in added[:8]:
                s = line.strip()
                if s.startswith(('"""', "'''", "//", "/*", "#")) and len(s) > 4:
                    cleaned_doc = s.strip("\"'/#* ").strip()
                    if cleaned_doc:
                        doc_hint = cleaned_doc
                        break
            if doc_hint or symbols:
                desc = f"新增模块 `{rel}`"
                if doc_hint:
                    desc += f"：{doc_hint}"
                if symbols:
                    desc += f"（公开符号：{', '.join(symbols[:6])}）"
                _add("architecture", f"arch:module:{rel}", desc, 0.86)
        if symbols and not item["is_deleted"]:
            _add(
                "contract",
                f"contract:module:{rel}",
                f"模块 `{rel}` 公开接口包含：{', '.join(symbols[:8])}。",
                0.82,
            )

        # 5. 新增代码注释中的踩坑/安全约束记录
        for line in added:
            stripped = line.strip()
            is_comment = stripped.startswith(("#", "//", "/*", "*"))
            if is_comment and _PITFALL_RE.search(stripped):
                clean_comment = stripped.lstrip("#/* ").rstrip("*/ ").strip()
                if len(clean_comment) >= 8:
                    slug = _topic_slug(f"{Path(rel).stem}-{clean_comment}", rel)
                    _add("pitfall", f"pitfall:{Path(rel).stem}:{slug}", f"[{rel}] {clean_comment}", 0.78)
                    break

        # 6. 检查新增行中是否包含纯敏感内容并计数（避免静默漏记脱敏行为）
        for line in added:
            cleaned_line, hit = sanitize_fact_text(line, root)
            if hit:
                redacted_count += 1
                if _is_purely_sensitive_text(cleaned_line):
                    skipped_sensitive += 1

    # 7. 提交信息 / 任务描述中的决策与踩坑
    narrative_lines = [line.strip() for line in f"{title}\n{notes}".splitlines() if line.strip()]
    primary_file = changed_paths[0] if changed_paths else "repo"
    file_hint = f"（涉及 {', '.join(changed_paths[:4])}）" if changed_paths else ""

    for line in narrative_lines:
        if _PITFALL_RE.search(line):
            slug = _topic_slug(line, primary_file)
            _add("pitfall", f"pitfall:{slug}", f"{line}{file_hint}", 0.85)
        elif _DECISION_RE.search(line):
            slug = _topic_slug(line, primary_file)
            _add("decision", f"decision:{slug}", f"{line}{file_hint}", 0.84)

    # 8. 审查意见与失败测试回喂（高价值踩坑/决策源）
    for comment in review_comments:
        text = (comment or "").strip()
        if not text:
            continue
        cat = "pitfall" if _PITFALL_RE.search(text) else "decision"
        slug = _topic_slug(text, primary_file)
        _add(cat, f"{cat}:review:{slug}", f"审查记录：{text}{file_hint}", 0.88)

    for hint in failure_hints:
        text = (hint or "").strip()
        if not text:
            continue
        slug = _topic_slug(text, primary_file)
        _add("pitfall", f"pitfall:test:{slug}", f"测试踩坑与修复：{text}{file_hint}", 0.86)

    # 9. 兜底：若存在非敏感的标题与改动文件但尚未产出事实，记录一条摘要决策
    if not drafts and (title.strip() or changed_paths):
        fallback_text = title.strip() or f"更新文件 {', '.join(changed_paths[:5])}"
        if changed_paths and title.strip():
            fallback_text = f"{title.strip()}{file_hint}"
        slug = _topic_slug(title or primary_file, primary_file)
        _add("decision", f"decision:change:{slug}", fallback_text, 0.72)

    return list(drafts.values()), redacted_count, skipped_sensitive


def _enhance_with_ollama(
    repo_path: Path,
    source_ref: str,
    title: str,
    notes: str,
    diff_text: str,
    *,
    model: str = "qwen3.5:9b",
    runner: OllamaHttpRunner | None = None,
) -> tuple[list[ProjectFact], int, int, list[str]]:
    """可选使用本机 Ollama 进行结构化摘要增强；输入先脱敏，失败时优雅降级。"""
    warnings: list[str] = []
    clean_title, _ = sanitize_fact_text(title, repo_path)
    clean_notes, _ = sanitize_fact_text(notes, repo_path)
    clean_diff, _ = sanitize_fact_text(diff_text[:4000], repo_path)
    prompt = (
        "请从以下已脱敏的代码变更中提炼最多 5 条跨会话可复用的工程事实，严格返回 JSON 对象：\n"
        '{"facts":[{"category":"architecture|contract|pitfall|decision","key":"简短稳定英文键","summary":"一句精简中文摘要","confidence":0.85}]}\n'
        "严禁输出任何密钥、Token、环境变量值或绝对路径。\n"
        f"来源：{source_ref}\n标题：{clean_title}\n说明：{clean_notes}\nDiff 节选：\n{clean_diff}\n"
    )
    client = runner or OllamaHttpRunner(timeout=60, output_limit=8192)
    try:
        result = client.generate_bounded(prompt, model, context_limit=4096, output_limit=1024)
    except Exception as exc:
        warnings.append(f"Ollama 摘要增强不可用，已回退规则提炼：{exc}")
        return [], 0, 0, warnings
    if result.exit_code != 0 or not result.stdout.strip():
        warnings.append(f"Ollama 摘要增强未成功（exit={result.exit_code}），已保留规则提炼结果")
        return [], 0, 0, warnings
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        warnings.append("Ollama 返回非合法 JSON，已保留规则提炼结果")
        return [], 0, 0, warnings
    items = payload.get("facts") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        warnings.append("Ollama 响应缺少 facts 列表，已保留规则提炼结果")
        return [], 0, 0, warnings

    facts: list[ProjectFact] = []
    redacted_count = 0
    skipped = 0
    for item in items[:8]:
        if not isinstance(item, dict):
            continue
        category = item.get("category")
        raw_key = item.get("key")
        raw_summary = item.get("summary")
        raw_conf = item.get("confidence", 0.8)
        if category not in FACT_CATEGORIES or not isinstance(raw_key, str) or not isinstance(raw_summary, str):
            continue
        if has_prompt_injection(raw_key) or has_prompt_injection(raw_summary):
            skipped += 1
            continue
        clean_key, khit = sanitize_fact_text(raw_key, repo_path)
        clean_sum, shit = sanitize_fact_text(raw_summary, repo_path)
        if khit or shit:
            redacted_count += 1
        if (khit and _is_purely_sensitive_text(clean_key)) or _is_purely_sensitive_text(clean_sum):
            skipped += 1
            continue
        norm_key = _normalize_key(clean_key)
        if not norm_key:
            skipped += 1
            continue
        try:
            conf = max(0.1, min(1.0, float(raw_conf)))
        except (TypeError, ValueError):
            conf = 0.8
        facts.append(ProjectFact(
            repo_path=str(repo_path),
            category=category,
            key=norm_key,
            summary=_compact_summary(clean_sum),
            source_ref=f"{source_ref}:ollama",
            confidence=conf,
        ))
    return facts, redacted_count, skipped, warnings


class MemoryStore:
    """跨会话项目记忆压缩器服务入口。"""

    def __init__(self, db: Storage):
        self.db = db

    @staticmethod
    def _norm_repo(repo_path: str | Path) -> Path:
        return repo_root(repo_path)

    def save_fact(
        self,
        repo_path: str | Path,
        category: str,
        key: str,
        summary: str,
        source_ref: str = "manual",
        *,
        confidence: float = 0.85,
        active: bool = True,
    ) -> dict:
        """强制经过敏感信息拦截、提示词注入检测与脱敏后，按 repo_path + key 去重覆盖落库。"""
        root = self._norm_repo(repo_path)
        if any(has_prompt_injection(value) for value in (key, summary, source_ref)):
            raise ValueError("记忆内容疑似包含提示词注入或控制指令，已拦截")
        clean_key, key_hit = sanitize_fact_text(key, root)
        if key_hit:
            raise ValueError("记忆键包含敏感密钥或隐私路径，已拦截")
        clean_summary, sum_hit = sanitize_fact_text(summary, root)
        if sum_hit and _is_purely_sensitive_text(clean_summary):
            raise ValueError("记忆内容仅包含敏感信息，已拦截")
        clean_ref, _ = sanitize_fact_text(source_ref, root)
        norm_key = _normalize_key(clean_key)
        if not norm_key:
            raise ValueError("记忆键无效")
        fact = ProjectFact(
            repo_path=str(root),
            category=category,
            key=norm_key,
            summary=_compact_summary(clean_summary),
            source_ref=_compact_summary(clean_ref or "manual", 120),
            confidence=confidence,
            updated_at=now(),
            active=active,
        )
        with self.db.transaction():
            return self.db.upsert_fact(fact)

    def extract(
        self,
        repo_path: str | Path,
        *,
        commit: str | None = None,
        from_run: str | None = None,
        from_pipeline: str | None = None,
        diff_text: str | None = None,
        source_ref: str | None = None,
        title: str = "",
        notes: str = "",
        use_ollama: bool = False,
        ollama_model: str = "qwen3.5:9b",
        runner: OllamaHttpRunner | None = None,
    ) -> dict:
        """从提交、Diff、盲评胜者或已完成流水线中提炼结构化项目事实并去重入库。"""
        chosen = sum(x is not None for x in (commit, from_run, from_pipeline, diff_text))
        if chosen > 1:
            raise ValueError("请仅指定一种记忆提炼来源（commit / from_run / from_pipeline / diff_text）")
        root = self._norm_repo(repo_path)
        review_comments: list[str] = []
        failure_hints: list[str] = []

        if from_run is not None:
            run = self.db._run(from_run)
            if Path(run["repo_path"]).resolve() != root:
                raise ValueError("指定盲评轮次不属于当前目标仓库")
            if not run["revealed"] or run["winner_slot"] not in ("slot_a", "slot_b"):
                raise ValueError("仅支持从已揭晓且存在胜者的盲评轮次提炼记忆")
            winner = self.db._one(
                "SELECT * FROM arena_candidates WHERE run_id=? AND slot_label=?",
                from_run, run["winner_slot"],
            )
            diff_text = winner["diff_patch"].decode("utf-8", errors="replace")
            title = run["task_title"]
            notes = run["task_prompt"]
            source_ref = f"arena:{from_run}:{run['winner_slot']}"
            if winner["retries"] > 0 and winner["test_exit_code"] == 0:
                failure_hints.append(f"胜者经过 {winner['retries']} 次重试后通过验收：{run['task_title']}")
            for other in self.db.conn.execute(
                "SELECT slot_label, test_exit_code, error_message, test_output FROM arena_candidates "
                "WHERE run_id=? AND slot_label!=?",
                (from_run, run["winner_slot"]),
            ):
                if other["error_message"]:
                    failure_hints.append(f"落选方案问题：{other['error_message']}")
                elif other["test_exit_code"] not in (None, 0) and other["test_output"]:
                    tail = other["test_output"].strip().splitlines()[-1][:140]
                    failure_hints.append(f"落选方案验收失败：{tail}")
        elif from_pipeline is not None:
            pipe = self.db._one("SELECT * FROM pipeline_runs WHERE id=?", from_pipeline)
            if Path(pipe["repo_path"]).resolve() != root:
                raise ValueError("指定流水线不属于当前目标仓库")
            if pipe["status"] != "completed":
                raise ValueError(f"仅支持从已完成的流水线提炼记忆（当前状态：{pipe['status']}）")
            steps = [dict(r) for r in self.db.conn.execute(
                "SELECT * FROM pipeline_steps WHERE run_id=? ORDER BY seq ASC", (from_pipeline,)
            ).fetchall()]
            latest_patch = b""
            for step in steps:
                if step.get("diff_patch"):
                    latest_patch = bytes(step["diff_patch"])
                if step.get("review_comments"):
                    review_comments.append(step["review_comments"])
                if step.get("outcome") == "failure" and step.get("output"):
                    tail = step["output"].strip().splitlines()[-1][:140]
                    failure_hints.append(f"步骤 {step['node_id']} 失败后经修复通过：{tail}")
            diff_text = latest_patch.decode("utf-8", errors="replace")
            title = pipe["task"]
            notes = f"目标：{', '.join(json.loads(pipe['targets']))}"
            source_ref = f"pipeline:{from_pipeline}"
        elif diff_text is not None:
            source_ref = source_ref or "diff"
        else:
            rev = commit or "HEAD"
            if rev.startswith("-") or "\0" in rev:
                raise ValueError("提交引用格式无效")
            meta = git(root, "log", "-1", "--format=%H%n%s%n%b", rev, "--").decode("utf-8", errors="replace")
            meta_lines = meta.splitlines()
            full_hash = meta_lines[0].strip() if meta_lines else rev
            title = title or (meta_lines[1].strip() if len(meta_lines) > 1 else "")
            body = "\n".join(meta_lines[2:]).strip() if len(meta_lines) > 2 else ""
            notes = notes or body
            diff_text = git(
                root, "show", "--format=", "--unified=3", "--no-color", "--no-ext-diff", rev, "--",
                limit=MAX_DIFF_BYTES,
            ).decode("utf-8", errors="replace")
            source_ref = f"commit:{full_hash[:12]}"

        if has_prompt_injection(source_ref or ""):
            raise ValueError("记忆来源包含控制指令")
        source_ref, ref_hit = sanitize_fact_text(source_ref or "diff", root)
        facts, redacted_count, skipped = extract_facts_by_rules(
            root,
            diff_text=diff_text or "",
            source_ref=source_ref or "diff",
            title=title,
            notes=notes,
            review_comments=review_comments,
            failure_hints=failure_hints,
        )
        warnings: list[str] = []
        redacted_count += int(ref_hit)
        ollama_used = False
        if use_ollama:
            extra, extra_redacted, extra_skipped, warn = _enhance_with_ollama(
                root, source_ref or "diff", title, notes, diff_text or "",
                model=ollama_model, runner=runner,
            )
            redacted_count += extra_redacted
            skipped += extra_skipped
            warnings.extend(warn)
            if extra:
                ollama_used = True
                merged = {f.key: f for f in facts}
                for item in extra:
                    prev = merged.get(item.key)
                    if prev is None or item.confidence >= prev.confidence:
                        merged[item.key] = item
                facts = list(merged.values())

        saved: list[dict] = []
        with self.db.transaction():
            for fact in facts:
                saved.append(self.db.upsert_fact(fact))

        return {
            "repo_path": str(root),
            "source_ref": source_ref,
            "extracted_count": len(saved),
            "facts": saved,
            "redacted_count": redacted_count,
            "skipped_sensitive": skipped,
            "ollama_used": ollama_used,
            "warnings": warnings,
        }

    def list(
        self,
        repo_path: str | Path,
        *,
        category: str | None = None,
        include_inactive: bool = False,
        query: str | None = None,
        use_semantic: bool = False,
        limit: int = 50,
        embed_model: str = DEFAULT_EMBED_MODEL,
        runner: OllamaHttpRunner | None = None,
    ) -> list[dict]:
        root = self._norm_repo(repo_path)
        if query and query.strip():
            facts = select_relevant_facts(
                self.db,
                root,
                [],
                query_text=query.strip(),
                limit=max(1, limit),
                category=category,
                include_inactive=include_inactive,
                use_semantic=use_semantic,
                embed_model=embed_model,
                runner=runner,
            )
            return facts
        return self.db.list_facts(str(root), category=category, include_inactive=include_inactive)

    def search(
        self,
        repo_path: str | Path,
        query: str,
        *,
        category: str | None = None,
        limit: int = MAX_SLICE_FACTS,
        use_semantic: bool = False,
        embed_model: str = DEFAULT_EMBED_MODEL,
        runner: OllamaHttpRunner | None = None,
    ) -> dict:
        """面向 HTTP/CLI 的结构化记忆检索引擎，返回命中记忆与检索元信息。"""
        root = self._norm_repo(repo_path)
        facts, meta = select_relevant_facts(
            self.db,
            root,
            [],
            query_text=query or "",
            limit=max(1, limit),
            category=category,
            use_semantic=use_semantic,
            embed_model=embed_model,
            runner=runner,
            return_meta=True,
        )
        return {
            "repo_path": str(root),
            "query": query or "",
            "count": len(facts),
            "facts": facts,
            "retrieval_meta": meta,
        }

    def export(self, repo_path: str | Path, *, max_facts: int = 50) -> dict:
        root = self._norm_repo(repo_path)
        facts = self.db.list_facts(str(root), include_inactive=False)[:max(1, max_facts)]
        lines = [f"# 项目记忆摘要（{root.name}）", ""]
        if not facts:
            lines.append("_暂无活跃项目记忆。_")
        else:
            for category in FACT_CATEGORIES:
                group = [f for f in facts if f["category"] == category]
                if not group:
                    continue
                lines.append(f"## {_CATEGORY_LABELS[category]}")
                for item in group:
                    lines.append(f"- **`{item['key']}`**（{item['confidence']:.2f}）：{item['summary']} _{item['source_ref']}_")
                lines.append("")
        markdown = "\n".join(lines).rstrip() + "\n"
        return {
            "repo_path": str(root),
            "count": len(facts),
            "markdown": markdown,
        }

    def prune(self, fact_id: str, *, hard: bool = False) -> dict:
        with self.db.transaction():
            return self.db.prune_fact(fact_id, hard=hard)


def _tokenize_keywords(text: str) -> set[str]:
    """拆分路径、驼峰与下划线标识符，用于切片与项目记忆的关键词相关性匹配。"""
    tokens: set[str] = set()
    for chunk in re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]{2,}", text):
        low = chunk.lower()
        if len(low) >= 2:
            tokens.add(low)
        # 拆分 snake_case 与 camelCase
        for part in re.split(r"_|(?<=[a-z])(?=[A-Z])", chunk):
            p = part.lower()
            if len(p) >= 2:
                tokens.add(p)
    return tokens


def select_relevant_facts(
    db: Storage,
    repo_path: str | Path,
    targets: list[str],
    *,
    error_stack: str = "",
    query_text: str = "",
    limit: int = MAX_SLICE_FACTS,
    category: str | None = None,
    include_inactive: bool = False,
    use_semantic: bool = False,
    embed_model: str = DEFAULT_EMBED_MODEL,
    runner: OllamaHttpRunner | None = None,
    return_meta: bool = False,
):
    """按目标路径、符号、查询文本与可选 bge-m3 RRF 混合检索匹配最多 limit 条项目记忆。"""
    root = repo_root(repo_path)
    facts = db.list_facts(str(root), category=category, include_inactive=include_inactive)
    empty_meta = {
        "match_mode": "lexical" if not use_semantic else "hybrid",
        "model": embed_model,
        "cache_hits": 0,
        "cache_misses": 0,
        "fallback_reason": None,
    }
    if not facts or limit <= 0:
        return ([], empty_meta) if return_meta else []

    target_paths: set[str] = set()
    target_stems: set[str] = set()
    target_symbols: set[str] = set()
    keywords: set[str] = set()

    for target in targets:
        file_part, _, symbol_part = target.partition(":")
        path_obj = Path(file_part)
        if path_obj.is_absolute():
            try:
                path_obj = path_obj.resolve().relative_to(root)
            except ValueError:
                pass
        rel = path_obj.as_posix().lower()
        target_paths.add(rel)
        if path_obj.stem:
            target_stems.add(path_obj.stem.lower())
        keywords |= _tokenize_keywords(rel)
        if symbol_part:
            norm_sym = symbol_part.replace("::", ".").lower()
            target_symbols.add(norm_sym)
            for seg in norm_sym.split("."):
                if len(seg) >= 2:
                    target_symbols.add(seg)
            keywords |= _tokenize_keywords(norm_sym)

    if error_stack:
        keywords |= _tokenize_keywords(error_stack)
    if query_text:
        keywords |= _tokenize_keywords(query_text)

    fact_by_id: dict[str, dict] = {}
    candidates: list[dict] = []
    for fact in facts:
        if has_prompt_injection(fact.get("summary", "")) or has_prompt_injection(fact.get("key", "")):
            continue
        hay_key = fact["key"].lower()
        hay_sum = fact["summary"].lower()
        hay_all = f"{hay_key} {hay_sum} {fact['source_ref'].lower()}"
        score = 0.0

        for rel in target_paths:
            if rel and rel in hay_all:
                score += 8.0
        for sym in target_symbols:
            if sym and sym in hay_all:
                score += 6.0
        for stem in target_stems:
            if len(stem) >= 2 and re.search(rf"(?<![a-z0-9_]){re.escape(stem)}(?![a-z0-9_])", hay_all):
                score += 4.0

        fact_tokens = _tokenize_keywords(hay_all)
        overlap = keywords & fact_tokens
        if overlap:
            score += min(6.0, len(overlap) * 1.5)

        if score > 0:
            score += float(fact.get("confidence", 0.5))

        fact_by_id[fact["id"]] = fact
        candidates.append({
            "id": fact["id"],
            "text": f"[{fact['category']}] {fact['key']}: {fact['summary']}",
            "lexical_score": score,
            "tie_breaker": fact["updated_at"],
        })

    if not candidates:
        return ([], empty_meta) if return_meta else []

    query_parts = [p.strip() for p in (query_text, " ".join(targets), error_stack) if p and p.strip()]
    combined_query = "\n".join(query_parts)

    if use_semantic and combined_query:
        ranked = hybrid_rank(
            combined_query,
            candidates,
            db=db,
            use_semantic=True,
            model=embed_model,
            runner=runner,
            top_k=limit,
            repo_path=root,
        )
        matched = []
        for hit in ranked.hits:
            enriched = dict(fact_by_id[hit.id])
            enriched["match_mode"] = hit.match_mode
            enriched["lexical_score"] = hit.lexical_score
            enriched["semantic_score"] = hit.semantic_score
            enriched["rrf_score"] = hit.rrf_score
            matched.append(enriched)
        return (matched, ranked.meta()) if return_meta else matched

    ranked = hybrid_rank(
        combined_query,
        candidates,
        db=None,
        use_semantic=False,
        model=embed_model,
        top_k=limit,
        repo_path=root,
    )
    matched = []
    for hit in ranked.hits:
        enriched = dict(fact_by_id[hit.id])
        if query_text:
            enriched["match_mode"] = hit.match_mode
            enriched["lexical_score"] = hit.lexical_score
            enriched["semantic_score"] = hit.semantic_score
            enriched["rrf_score"] = hit.rrf_score
        matched.append(enriched)
    return (matched, ranked.meta()) if return_meta else matched


def format_slice_memory(facts: list[dict]) -> str:
    """将匹配到的项目记忆格式化为紧凑切片头部文本（单行净化，过滤异常注入指令）。"""
    lines = []
    for item in facts:
        summary = re.sub(r"[\r\n\t]+", " ", str(item.get("summary", ""))).strip()
        if has_prompt_injection(summary):
            continue
        lines.append(f"- [{item['category']}] {item['key']}: {summary}")
    return "\n".join(lines)
