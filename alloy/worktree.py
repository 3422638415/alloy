"""基于不可变基准提交的候选工作区与补丁回收。"""

import codecs
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .process import git, repo_root, run

PATCH_LIMIT = 16 * 1024 * 1024
_CONFLICT_RE = re.compile(
    r"with conflicts|conflict|patch does not apply|patch failed|already exists in working directory|corrupt patch|unrecognized input",
    re.IGNORECASE,
)


def safe_child_path(base: Path, *parts: str, label: str = "受控目录") -> Path:
    """逐级校验受控子路径，拦截路径穿越与任意层级的符号链接重定向。"""
    if base.is_symlink():
        raise ValueError(f"{label}包含符号链接")
    resolved_base = base.resolve()
    current = base
    for part in parts:
        if (not isinstance(part, str) or not part or part in (".", "..")
                or "/" in part or "\\" in part or "\0" in part):
            raise ValueError(f"{label}路径段无效")
        current = current / part
        if current.is_symlink():
            raise ValueError(f"{label}包含符号链接")
    resolved = current.resolve()
    expected = resolved_base.joinpath(*parts)
    if resolved != expected or not resolved.is_relative_to(resolved_base):
        raise ValueError(f"{label}包含符号链接")
    return resolved


def _decode_git_path(raw: str, *, strict=False, strip_prefix=True) -> str:
    """解析 Git diff 头中的路径（正确解码 UTF-8 八进制转义与引号包裹）。"""
    path = raw.strip()
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        inner = path[1:-1]
        try:
            decoded_bytes, _ = codecs.escape_decode(inner.encode("utf-8"))
            path = decoded_bytes.decode("utf-8", errors="strict" if strict else "replace")
        except ValueError:
            if strict:
                raise ValueError("自动补丁路径编码无效") from None
            path = inner
    if strip_prefix and path.startswith(("a/", "b/")):
        path = path[2:]
    return path


def _validate_patch_relpath(rel: str) -> str:
    if not rel or rel == "/dev/null":
        return ""
    if "\0" in rel or rel.startswith("/") or rel.startswith("\\") or "\\" in rel:
        raise ValueError(f"补丁包含越界或非法路径：{rel}")
    parts = Path(rel).parts
    if not parts or any(p.casefold() in ("..", "", ".git", ".alloy_worktrees") for p in parts):
        raise ValueError(f"补丁包含越界或受保护路径：{rel}")
    return Path(*parts).as_posix()


def _ensure_no_symlink_ancestors(root: Path, files: list[str]) -> None:
    """确认补丁涉及的目标路径及其现有父目录均不为符号链接，防止符号链接跳板改写外部文件。"""
    for rel in files:
        parts = Path(rel).parts
        cur = root
        for part in parts:
            cur = cur / part
            if cur.is_symlink():
                raise ValueError(f"补丁目标路径包含符号链接：{rel}")


def _inspect_patch(patch_bytes: bytes, *, text_only=False) -> list[str]:
    """静态检查补丁安全性并提取影响文件列表。"""
    if not isinstance(patch_bytes, (bytes, bytearray)):
        raise ValueError("补丁内容必须是字节串")
    raw = bytes(patch_bytes)
    if len(raw) > PATCH_LIMIT:
        raise ValueError("补丁大小超过上限")
    files: list[str] = []
    seen: set[str] = set()
    for line_bytes in raw.splitlines():
        line = line_bytes.decode("utf-8", errors="strict" if text_only else "replace")
        if text_only:
            if "\0" in line or line.startswith(("GIT binary patch", "Binary files ")):
                raise ValueError("自动节点仅接受 UTF-8 文本补丁")
            mode = re.fullmatch(r"(?:old mode|new mode|new file mode|deleted file mode|index \S+)\s+(\S+)", line)
            if mode and mode[1] not in ("100644", "100755"):
                raise ValueError("自动补丁仅支持普通文件模式")
        if re.match(r"^(?:new (?:file )?mode|old mode|index [^ ]+)\s+(?:120000|160000)\b", line):
            raise ValueError("补丁包含符号链接或子模块改动，已拦截")
        candidate_paths: list[str] = []
        if line.startswith("diff --git "):
            rest = line[len("diff --git "):]
            # 优先匹配标准 "a/... b/..." 或带引号路径
            match = re.match(r'^(".*?"|\S+)\s+(".*?"|\S+)$', rest)
            if match:
                candidate_paths.extend(_decode_git_path(item, strict=text_only) for item in match.groups())
            elif rest.startswith("a/") and rest.count(" b/") == 1:
                # Git 默认不为含普通空格的文件名加引号。
                left, right = rest.split(" b/")
                candidate_paths.extend((left[2:], right))
            elif text_only:
                raise ValueError("自动补丁的 Git 路径头不明确")
        elif line.startswith("--- ") or line.startswith("+++ "):
            target = line[4:].split("\t", 1)[0].strip()
            if target != "/dev/null":
                candidate_paths.append(_decode_git_path(target, strict=text_only))
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            candidate_paths.append(_decode_git_path(line.split(" ", 2)[2], strict=text_only, strip_prefix=False))
        for item in candidate_paths:
            clean = _validate_patch_relpath(item)
            if text_only and (len(Path(clean).parts) > 64 or len(clean.encode()) > 4096
                              or any(ord(ch) < 32 or ord(ch) == 127 for ch in clean)):
                raise ValueError("自动补丁路径超出长度、深度或字符范围")
            if clean and clean not in seen:
                seen.add(clean)
                files.append(clean)
    if text_only and not files:
        raise ValueError("自动补丁缺少明确的目标路径")
    return files


def _dirty_worktree_files(root: Path) -> list[str]:
    """检查目标仓库主工作区是否存在未提交修改（忽略未跟踪的 .alloy_worktrees）。"""
    raw = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=normal")
    if not raw:
        return []
    tokens = raw.split(b"\0")
    dirty: list[str] = []
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry:
            continue
        text = os.fsdecode(entry)
        if len(text) < 4:
            continue
        code = text[:2]
        rel = text[3:]
        if code[0] in ("R", "C") or code[1] in ("R", "C"):
            # -z 模式下重命名/复制后紧跟原路径 token
            idx += 1
        normalized = rel.rstrip("/")
        if code == "??" and (normalized == ".alloy_worktrees" or normalized.startswith(".alloy_worktrees/")):
            continue
        dirty.append(rel)
    return dirty


def _copy_index(root: Path, tmp_dir: Path) -> tuple[Path, Path]:
    index = Path(os.fsdecode(git(root, "rev-parse", "--path-format=absolute", "--git-path", "index")).strip())
    copy_path = tmp_dir / "index"
    if index.exists():
        # 保留原索引 mtime，确保 macOS Git (NO_NSEC=1) 的 racy-git 同秒等长修改检测不失效。
        shutil.copy2(index, copy_path)
    return index, copy_path


def preview_apply_patch(repo_path: str | Path, patch_bytes: bytes) -> dict:
    """在不修改工作区与索引的前提下，检查主工作区干净度并执行 git apply --check --3way 预检。"""
    root = repo_root(repo_path)
    raw = bytes(patch_bytes) if isinstance(patch_bytes, (bytes, bytearray)) else None
    if raw is None:
        raise ValueError("补丁内容必须是字节串")
    files = _inspect_patch(raw)
    _ensure_no_symlink_ancestors(root, files)
    dirty = _dirty_worktree_files(root)
    if dirty:
        preview_list = ", ".join(dirty[:10]) + (" 等" if len(dirty) > 10 else "")
        return {
            "repo_path": str(root),
            "clean_worktree": False,
            "applicable": False,
            "dirty_files": dirty,
            "files": files,
            "conflicts": [f"主工作区存在未提交修改：{preview_list}"],
            "diagnostic": "",
            "message": "目标仓库主工作区存在未提交修改，已拒绝预检与应用，请先提交或暂存改动后再试",
        }
    if not raw.strip():
        return {
            "repo_path": str(root),
            "clean_worktree": True,
            "applicable": False,
            "dirty_files": [],
            "files": [],
            "conflicts": ["补丁内容为空，没有可应用的改动"],
            "diagnostic": "",
            "message": "补丁内容为空，没有可应用的改动",
        }
    index = Path(os.fsdecode(git(root, "rev-parse", "--path-format=absolute", "--git-path", "index")).strip())
    with tempfile.TemporaryDirectory(dir=index.parent) as tmp:
        copy_path = Path(tmp) / "index"
        if index.exists():
            shutil.copy2(index, copy_path)
        output = run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "-c", "color.ui=false", "apply", "--check", "--3way"],
            root, timeout=30, limit=128 * 1024,
            git_env={"GIT_INDEX_FILE": str(copy_path)},
            separate_stderr=True, input_data=raw,
        )
    if output.timed_out:
        raise ValueError("补丁预检超时")
    diag = (output.stderr or output.data).decode("utf-8", errors="replace").strip()
    has_conflict = output.code != 0 or bool(_CONFLICT_RE.search(diag))
    if not has_conflict:
        return {
            "repo_path": str(root),
            "clean_worktree": True,
            "applicable": True,
            "dirty_files": [],
            "files": files,
            "conflicts": [],
            "diagnostic": diag,
            "message": f"预检通过，可干净三方应用（影响 {len(files)} 个文件）",
        }
    conflicts = [line.strip() for line in diag.splitlines() if line.strip()][:20]
    if not conflicts:
        conflicts = ["补丁无法在当前基线上干净应用"]
    return {
        "repo_path": str(root),
        "clean_worktree": True,
        "applicable": False,
        "dirty_files": [],
        "files": files,
        "conflicts": conflicts,
        "diagnostic": diag,
        "message": "补丁存在冲突或无法干净应用：" + conflicts[0],
    }


def _tracked_head_files(root: Path, files: list[str]) -> set[str]:
    if not files:
        return set()
    output = run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
         "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", *files],
        root, timeout=30, limit=1024 * 1024, separate_stderr=True,
    )
    if output.code != 0 or not output.data:
        return set()
    return {os.fsdecode(item) for item in output.data.split(b"\0") if item}


def _rollback_applied_patch(root: Path, index_path: Path, saved_index: bytes | None,
                            files: list[str], tracked: set[str], existed: set[str],
                            saved_ns: tuple[int, int] | None = None) -> None:
    """三方应用异常或冲突时精准回滚工作区与索引，不使用破坏性 git reset --hard。"""
    if saved_index is not None:
        with tempfile.NamedTemporaryFile(dir=index_path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(saved_index)
                stream.flush()
                if saved_ns is not None:
                    os.utime(tmp, ns=saved_ns)
                os.replace(tmp, index_path)
            finally:
                tmp.unlink(missing_ok=True)
    elif index_path.exists():
        index_path.unlink(missing_ok=True)
    tracked_targets = [f for f in files if f in tracked]
    if tracked_targets:
        run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "checkout", "--", *tracked_targets],
            root, timeout=30, limit=64 * 1024, separate_stderr=True,
        )
    for rel in files:
        if rel not in existed:
            target = root / rel
            if target.is_symlink() or target.is_file():
                target.unlink(missing_ok=True)
            parent = target.parent
            while parent != root and parent.is_relative_to(root):
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent


def apply_patch_3way(repo_path: str | Path, patch_bytes: bytes) -> dict:
    """在主工作区干净且通过预检后，执行 git apply --3way；任何失败或冲突自动精准回滚。"""
    preview = preview_apply_patch(repo_path, patch_bytes)
    if not preview["clean_worktree"] or not preview["applicable"]:
        raise ValueError(preview["message"])
    root = Path(preview["repo_path"])
    raw = bytes(patch_bytes)
    files = preview["files"]
    tracked = _tracked_head_files(root, files)
    existed = {rel for rel in files if (root / rel).exists() or (root / rel).is_symlink()}
    index_path = Path(os.fsdecode(git(root, "rev-parse", "--path-format=absolute", "--git-path", "index")).strip())
    saved_stat = index_path.stat() if index_path.exists() else None
    saved_ns = (saved_stat.st_atime_ns, saved_stat.st_mtime_ns) if saved_stat is not None else None
    saved_index = index_path.read_bytes() if saved_stat is not None else None
    try:
        output = run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "-c", "color.ui=false", "apply", "--3way"],
            root, timeout=30, limit=128 * 1024,
            separate_stderr=True, input_data=raw,
        )
        diag = (output.stderr or output.data).decode("utf-8", errors="replace").strip()
        unmerged = git(root, "ls-files", "-u")
        if output.timed_out or output.code != 0 or _CONFLICT_RE.search(diag) or unmerged:
            _rollback_applied_patch(root, index_path, saved_index, files, tracked, existed, saved_ns)
            detail = "补丁应用超时" if output.timed_out else (diag or "三方合并产生冲突")
            raise ValueError(f"三方应用补丁失败，已自动回滚工作区：{detail}")
    except ValueError:
        raise
    except Exception:
        _rollback_applied_patch(root, index_path, saved_index, files, tracked, existed, saved_ns)
        raise ValueError("三方应用补丁时发生异常，已自动回滚工作区") from None
    return {
        "repo_path": str(root),
        "clean_worktree": True,
        "applicable": True,
        "applied": True,
        "dirty_files": [],
        "files": files,
        "conflicts": [],
        "diagnostic": diag,
        "message": f"已通过三方合并安全应用补丁（影响 {len(files)} 个文件）",
    }


@dataclass
class Collection:
    test_exit_code: int
    duration_ms: int
    test_output: str
    diff_stat: str
    patch: bytes


class Worktrees:
    def __init__(self, repo_path):
        self.root = repo_root(repo_path)

    def head(self):
        return git(self.root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()

    def path(self, run_id, slot):
        if slot is None and re.fullmatch(r"pipe_[a-f0-9]{32}", run_id):
            path = self.root / ".alloy_worktrees" / run_id
        elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", run_id) and slot in ("slot_a", "slot_b"):
            path = self.root / ".alloy_worktrees" / run_id / slot
        else:
            raise ValueError("工作区标识无效")
        if path.resolve() != path:
            raise ValueError("受控工作区路径包含符号链接")
        return path

    @staticmethod
    def branch(run_id, slot):
        return f"alloy/{run_id}" if slot is None else f"alloy/{run_id}/{slot}"

    def _registered(self):
        records = git(self.root, "worktree", "list", "--porcelain", "-z")
        result = {}
        for row in records.split(b"\0\0"):
            fields = dict(item.partition(b" ")[::2] for item in row.split(b"\0") if item)
            if b"worktree" in fields:
                result[Path(os.fsdecode(fields[b"worktree"]))] = os.fsdecode(fields.get(b"branch", b""))
        return result

    @staticmethod
    def _marker(path):
        marker = path.parent / (path.name + ".owner")
        if marker.is_symlink():
            raise ValueError("工作区归属记录异常")
        return marker

    def create(self, run_id, slot, base):
        path = self.path(run_id, slot)
        branch = self.branch(run_id, slot)
        if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", base):
            raise ValueError("基准必须是完整提交哈希")
        path.parent.mkdir(parents=True, exist_ok=True)
        marker = self._marker(path)
        if path.exists() or marker.exists() or path in self._registered() or self._branch_exists(branch):
            raise ValueError("候选路径或分支已被占用")
        with marker.open("x") as stream:
            json.dump({"branch": branch, "base": base}, stream)
        try:
            git(self.root, "worktree", "add", "--quiet", "-b", branch, str(path), base)
        except Exception:
            # Git 可能留下注册记录，保留归属凭据以便重试清理。
            if not path.exists() and path not in self._registered() and not self._branch_exists(branch):
                marker.unlink()
            raise
        return path

    def _branch_exists(self, branch):
        return bool(git(self.root, "branch", "--list", "--format=%(refname)", branch).strip())

    def _owned(self, run_id, slot, base=None):
        path = self.path(run_id, slot)
        branch = self.branch(run_id, slot)
        marker = self._marker(path)
        registered = self._registered()
        if not marker.is_file():
            if path.exists() or path in registered or self._branch_exists(branch):
                raise ValueError("发现无归属记录的工作区或分支")
            return None
        record = json.loads(marker.read_text())
        if record["branch"] != branch or (base and record["base"] != base):
            raise ValueError("工作区归属或基准不匹配")
        if path.exists() or path in registered:
            if registered.get(path) != "refs/heads/" + branch:
                raise ValueError("工作区注册信息与临时分支不匹配")
        if path.exists():
            link = path / ".git"
            if link.is_symlink() or not link.is_file():
                raise ValueError("候选工作区的 Git 指针无效")
            prefix = "gitdir: "
            pointer = link.read_text().rstrip("\n")
            admin = (path / pointer.removeprefix(prefix)).resolve()
            common = Path(os.fsdecode(git(self.root, "rev-parse", "--path-format=absolute",
                                          "--git-common-dir")).strip()).resolve()
            if (not pointer.startswith(prefix) or admin.parent != common / "worktrees"
                    or (admin / "gitdir").is_symlink()
                    or Path((admin / "gitdir").read_text().strip()).resolve() != link):
                raise ValueError("候选工作区的 Git 双向指针无效")
        return path

    def collect(self, run_id, slot, base, argv, *, timeout=60, output_limit=65536, keep_tail=False):
        path = self._owned(run_id, slot, base)
        if path is None or not path.is_dir():
            raise ValueError("候选工作区不存在")
        if not argv or not all(isinstance(a, str) for a in argv) or isinstance(argv, str):
            raise ValueError("验收命令必须是非空 argv 数组")
        stat, patch = self._snapshot(path, base)
        try:
            output = run(argv, path, timeout=timeout, limit=output_limit, keep_tail=keep_tail, separate_stderr=keep_tail)
            raw = output.data + (b"\n" + output.stderr if output.stderr else b"")
            suffix = ("\n[输出已截断]" if output.truncated or len(raw) > output_limit else "") + ("\n[验收超时]" if output.timed_out else "")
            tail = suffix.encode()[:output_limit]
            size = output_limit - len(tail)
            raw = raw.decode(errors="replace").encode()
            prefix = raw[-size:] if keep_tail and size else raw[:size]
            message = prefix.decode(errors="ignore") + tail.decode(errors="ignore")
            code, duration = output.code, output.duration_ms
        except (FileNotFoundError, PermissionError) as exc:
            code, duration = 127, 0
            message = f"无法启动验收命令：{exc}".encode()[:output_limit].decode(errors="ignore")
        self._owned(run_id, slot, base)
        return Collection(code, duration, message, stat.decode(errors="replace"), patch)

    def _snapshot(self, path, base):
        # 复制候选索引后在副本内暂存最终文件，包括未跟踪文件和二进制。
        # 原索引保留暂存状态；比较基准始终是开赛提交，包含候选后续提交。
        index = Path(os.fsdecode(git(path, "rev-parse", "--path-format=absolute", "--git-path", "index")).strip())
        with tempfile.TemporaryDirectory(dir=index.parent) as tmp:
            copy = Path(tmp) / "index"
            if index.exists():
                shutil.copy2(index, copy)
            env = {"GIT_INDEX_FILE": str(copy)}
            git(path, "add", "-A", "--", ".", git_env=env)
            args = ("diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-color",
                    "--src-prefix=a/", "--dst-prefix=b/")
            stat = git(path, *args, "--stat", base, "--", git_env=env)
            patch = git(path, *args, "--binary", "--full-index", base, "--", limit=PATCH_LIMIT, git_env=env)
        return stat, patch

    def cleanup(self, run_id, slot):
        path = self._owned(run_id, slot)
        if path is None:
            return
        if path in self._registered():
            git(self.root, "worktree", "remove", "--force", str(path))
        branch = self.branch(run_id, slot)
        if self._branch_exists(branch):
            git(self.root, "branch", "-D", "--", branch)
        self._marker(path).unlink()
        folders = (path.parent,) if slot is None else (path.parent, path.parent.parent)
        for folder in folders:
            try:
                folder.rmdir()
            except OSError:
                break
