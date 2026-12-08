"""Read explicitly selected research files from an enrolled workspace or a configured research directory."""

import hashlib
import json
import os
import re
import stat
from pathlib import Path

from evidence import TEXT, measurement, object_schema, text_field

MAX_MEASUREMENT_BYTES = 16 * 1024
MAX_ARTIFACT_BYTES = 256 * 1024
# RFC 6838 restricted names, with the recommended 64-character component limit.
MEDIA_NAME = r"[A-Za-z0-9][A-Za-z0-9!#$&.^_+-]{0,63}"
MEDIA_TYPE = rf"^{MEDIA_NAME}/{MEDIA_NAME}$"
ARTIFACT_FILE = object_schema({
    "root": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$",
             "description": "Optional project artifact_roots name for a separate research directory."},
    "file": {"type": "string", "minLength": 1, "maxLength": 500},
    "media_type": {"type": "string", "pattern": MEDIA_TYPE},
    "locator": {**TEXT, "description": "Relevant section, passage, table, or range in the cited source."},
}, ["file", "media_type"])


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON keys in the measurement file.")
        result[key] = value
    return result


def open_workspace_file(root, path):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        return os.open(path, flags)
    # Open the checked path from the workspace so a swapped child directory cannot redirect the read.
    directories = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parts = path.relative_to(root).parts
    parent = os.open(root, directories)
    try:
        for part in parts[:-1]:
            child = os.open(part, directories, dir_fd=parent)
            os.close(parent)
            parent = child
        return os.open(parts[-1], flags, dir_fd=parent)
    finally:
        os.close(parent)


def read_workspace_file(bridge, binding, filename, limit, *, root_name=None):
    if not isinstance(filename, str) or not filename or len(filename) > 500:
        raise ValueError("Provide a workspace-relative file path.")
    relative = Path(filename)
    if relative.anchor or ".." in relative.parts or ":" in filename:
        raise ValueError("Use a workspace-relative file path.")
    if not binding["cwd"]:
        raise ValueError("Start a new turn in the enrolled workspace to capture a file.")
    root = Path(binding["cwd"]).resolve(strict=True)
    if root_name is not None:
        roots = bridge.projects[binding["project"]].get("artifact_roots", {})
        if (not isinstance(root_name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", root_name)
                or not isinstance(roots, dict) or not isinstance(roots.get(root_name), str)
                or not Path(roots[root_name]).is_absolute()):
            raise ValueError("Select an artifact root configured for the current project.")
        root = Path(roots[root_name]).resolve(strict=True)
    path = (root / relative).resolve(strict=True)
    if root not in path.parents or not path.is_file():
        raise ValueError("The research file must be a regular file inside the enrolled workspace.")
    if root_name is not None:
        from bridge import git_common_dir
        if any(bridge.owns_workspace(project, path.parent, git_common_dir)
               for scope, project in bridge.projects.items() if scope != binding["project"]):
            raise ValueError("The research file belongs to a different workspace.")
    elif bridge.project_at(str(path.parent)) != binding["project"]:
        raise ValueError("The research file belongs to a different workspace.")
    with os.fdopen(open_workspace_file(root, path), "rb") as source:
        opened = os.fstat(source.fileno())
        resolved = (root / relative).resolve(strict=True)
        if resolved != path or not stat.S_ISREG(opened.st_mode) or not os.path.samestat(opened, resolved.stat()):
            raise ValueError("The research file changed during capture.")
        if opened.st_size > limit:
            raise ValueError(f"The research file exceeds {limit // 1024} KiB.")
        raw = source.read(limit + 1)
        if len(raw) > limit:
            raise ValueError(f"The research file exceeds {limit // 1024} KiB.")
        complete = os.fstat(source.fileno())
        if (len(raw), complete.st_mtime_ns, complete.st_ctime_ns) != (
            opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns
        ):
            raise ValueError("The research file changed during capture.")
    return raw, {"file": relative.as_posix(), "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def read_measurement_file(bridge, binding, filename):
    if not isinstance(filename, str) or Path(filename).suffix.lower() != ".json":
        raise ValueError("Use a workspace-relative .json file.")
    raw, artifact = read_workspace_file(bridge, binding, filename, MAX_MEASUREMENT_BYTES)
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except RecursionError as error:
        raise ValueError("The measurement file is nested too deeply.") from error
    return raw, measurement(document), artifact


def read_artifact_file(bridge, binding, spec):
    if (not isinstance(spec, dict) or not set(ARTIFACT_FILE["required"]) <= spec.keys() <= ARTIFACT_FILE["properties"].keys()
            or not isinstance(spec["media_type"], str) or not re.fullmatch(MEDIA_TYPE, spec["media_type"])
            or ("locator" in spec and not text_field(spec["locator"]))):
        raise ValueError("Provide an artifact file, a type/subtype media type, and an optional source locator.")
    if "root" in spec and not isinstance(spec["root"], str):
        raise ValueError("Select a configured artifact root by name.")
    raw, artifact = read_workspace_file(bridge, binding, spec["file"], MAX_ARTIFACT_BYTES, root_name=spec.get("root"))
    if "root" in spec:
        artifact["root"] = spec["root"]
    artifact["media_type"] = spec["media_type"].lower()
    if "locator" in spec:
        artifact["locator"] = spec["locator"].strip()
    return raw, artifact
