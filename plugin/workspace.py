"""Recognize local project folders without putting markers in the user's files."""

import os
import subprocess
import sys
from pathlib import Path


def git_root(directory):
    for folder in (directory, *directory.parents):
        marker = folder / ".git"
        if marker.exists() or marker.is_symlink():
            return folder


def git_common_dir(directory):
    """Resolve main checkouts and linked worktrees even on a host without Git."""
    root = git_root(Path(directory))
    if root is None:
        return None
    marker = root / ".git"
    if marker.is_dir() and not marker.is_symlink():
        return marker
    if marker.is_file() and not marker.is_symlink() and marker.stat().st_size <= 8192:
        line = marker.read_text(encoding="utf-8").strip()
        if line.startswith("gitdir: "):
            gitdir = (root / line[8:]).resolve()
            common = gitdir / "commondir"
            if common.is_file() and common.stat().st_size <= 8192:
                # Only a reciprocal worktree link can inherit an existing enrollment.
                backlink = gitdir / "gitdir"
                if (backlink.is_file() and backlink.stat().st_size <= 8192
                        and (gitdir / backlink.read_text(encoding="utf-8").strip()).resolve() == marker):
                    shared = (gitdir / common.read_text(encoding="utf-8").strip()).resolve()
                    if shared.is_dir() and gitdir.parent == shared / "worktrees":
                        return shared
            elif gitdir.is_dir():
                # A submodule or separate git directory is its own workspace.
                return marker
    # Never fall through a broken repository boundary to an enclosing project.
    return marker


def directory_id(path):
    info = path.stat()
    birth = getattr(info, "st_birthtime", None)
    if os.name == "nt":
        birth = info.st_birthtime_ns if hasattr(info, "st_birthtime_ns") else info.st_ctime_ns
    elif birth is None and sys.platform.startswith("linux"):
        # A shell PATH or time-zone change must not change an archive's identity.
        try:
            stamp = subprocess.run(["/usr/bin/stat", "-c", "%w", str(path)], timeout=1,
                                   env={"TZ": "UTC", "LC_ALL": "C"},
                                   capture_output=True, encoding="utf-8")
            if not stamp.returncode and stamp.stdout.strip() != "-":
                birth = stamp.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    if not info.st_ino:
        raise ValueError("This filesystem cannot identify a workspace. Use an explicit enrollment.")
    return [info.st_dev, info.st_ino, birth]


def workspace_root(directory):
    root = git_root(directory)
    if root is None:
        return directory
    common = git_common_dir(root)
    if common.is_dir() and common.name == ".git" and not common.is_symlink():
        return common.parent
    return root


def automatic_matches(projects, directory, *, descendants):
    """Use one filesystem lookup per candidate folder, independent of the number of projects."""
    root = workspace_root(directory)
    options = (root, *root.parents) if descendants and git_root(root) is None else (root,)
    registered = {tuple(p["workspace_identity"]): key for key, p in projects.items()
                  if "workspace_identity" in p}
    for path in options:
        if not registered:
            break
        if path != root and not any(Path(p["workspace"]) == path for p in projects.values()):
            continue
        identity = directory_id(path)
        if tuple(identity) in registered:
            return [k for k, p in projects.items() if p.get("workspace_identity") == identity]
    return []
