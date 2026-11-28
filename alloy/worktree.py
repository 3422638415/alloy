"""基于不可变基准提交的候选工作区与补丁回收。"""

import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .process import git, repo_root, run

PATCH_LIMIT = 16 * 1024 * 1024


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
                shutil.copyfile(index, copy)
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
