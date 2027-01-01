"""Read explicitly selected research files from an enrolled workspace or a configured research directory."""

import mimetypes
import os
import re
import stat
import subprocess
from pathlib import Path

import wire_json
from evidence import TEXT, measurement, object_schema, text_field
from research_privacy import check_research_bytes, check_research_input, check_source_name, stage_research_bytes
from source_ranges import SELECTION_FIELDS, SELECTORS, checksum, select_bytes

MAX_MEASUREMENT_BYTES = 16 * 1024
MAX_ARTIFACT_BYTES = 256 * 1024
MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_SOURCES = 16
# A comparison often needs several small scripts and their independent inputs.
# Keep the previous total read and storage limits, regardless of file count.
MAX_INPUT_BYTES = 128 * 1024 * 1024
MAX_RETAINED_BYTES = 2 * 1024 * 1024
REVISION = r"^(?:HEAD|[0-9a-f]{40}|[0-9a-f]{64})$"
# RFC 6838 restricted names, with the recommended 64-character component limit.
MEDIA_NAME = r"[A-Za-z0-9][A-Za-z0-9!#$&.^_+-]{0,63}"
MEDIA_TYPE = rf"^{MEDIA_NAME}/{MEDIA_NAME}$"
ARTIFACT_FILE = object_schema({
    "root": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$",
             "description": "Named project artifact_roots entry."},
    "file": {"type": "string", "minLength": 1, "maxLength": 500},
    "media_type": {"type": "string", "pattern": MEDIA_TYPE},
    "locator": {**TEXT, "description": "Unverified label. Select exact bytes separately."},
    "revision": {"type": "string", "pattern": REVISION,
                 "description": "Git HEAD or full commit ID."},
    **SELECTION_FIELDS,
}, ["file", "media_type"])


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


def check_size(size, limit):
    if size <= limit:
        return
    message = f"The research file exceeds {limit // 1024} KiB ({size} bytes)."
    if limit == MAX_ARTIFACT_BYTES and size <= MAX_SOURCE_BYTES:
        message += (" Select authorized portions with lines or byte_range [start,end). "
                    "To keep a complete authorized input, use {file:'path',split:true} in record_finding.artifacts "
                    "(up to 2 MiB total). Link the run with study_head. Table import needs a complete small output.")
    raise ValueError(message)


def read_revision(bridge, binding, root, relative, revision, limit):
    """Pin one tracked file without checkout, filters or a network fetch."""
    if (not isinstance(revision, str) or not re.fullmatch(REVISION, revision)
            or bridge.project_at(str(root)) != binding["project"]):
        raise ValueError("Select HEAD or a full commit ID from the enrolled repository.")

    def git(*args):
        result = subprocess.run(["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(root), *args],
                                env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL=""),
                                capture_output=True, timeout=3)
        if result.returncode:
            raise ValueError("The exact local Git revision or blob is unavailable.")
        return result.stdout

    commit = git("rev-parse", "--verify", revision + "^{commit}").decode("ascii").strip()
    if revision != "HEAD" and revision != commit:
        raise ValueError("Select the commit itself.")
    entry = git("ls-tree", "-z", commit, "--", relative.as_posix())
    header, _, name = entry.partition(b"\t")
    if name != os.fsencode(relative.as_posix()) + b"\0" or not header.startswith((b"100644 blob ", b"100755 blob ")):
        raise ValueError("Select a single regular file tracked at that commit.")
    mode, _, blob = header.decode("ascii").split()
    size = int(git("cat-file", "-s", blob))
    check_size(size, limit)
    raw = git("cat-file", "blob", blob)
    if len(raw) != size:
        raise ValueError("The selected Git blob is incomplete.")
    return raw, {"file": relative.as_posix(), "sha256": checksum(raw), "bytes": size,
                 "commit": commit, "git_blob": blob, "git_mode": mode}


def read_workspace_file(bridge, binding, filename, limit, *, root_name=None, revision=None, sink=None):
    if not isinstance(filename, str) or not filename or len(filename) > 500 or "\0" in filename:
        raise ValueError("Provide a workspace-relative file path.")
    relative = Path(filename)
    if not relative.parts or relative.anchor or ".." in relative.parts or ":" in filename:
        raise ValueError("Use a workspace-relative file path.")
    check_source_name(relative)
    if not binding["cwd"]:
        raise ValueError("Start a new turn in the enrolled workspace to capture a file.")
    root = Path(binding["cwd"]).resolve(strict=True)
    if revision is not None:
        if root_name is not None:
            raise ValueError("Git revisions apply only to the active workspace.")
        return read_revision(bridge, binding, root, relative, revision, limit)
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
    check_source_name(path.relative_to(root))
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
        check_size(opened.st_size, limit)
        if sink is None:
            raw = source.read(limit + 1)
            size, digest = len(raw), checksum(raw)
        else:
            # Classify the original before staging, with the same regular file open for both passes.
            raw, size = None, opened.st_size
            digest = stage_research_bytes(bridge, binding, source, sink, size)
        complete = os.fstat(source.fileno())
        if (size, complete.st_size, complete.st_mtime_ns, complete.st_ctime_ns) != (
            opened.st_size, opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns
        ):
            raise ValueError("The research file changed during capture.")
    return raw, {"file": relative.as_posix(), "sha256": digest, "bytes": size}


def read_measurement_file(bridge, binding, filename):
    if not isinstance(filename, str) or Path(filename).suffix.lower() != ".json":
        raise ValueError("Use a workspace-relative .json file.")
    raw, artifact = read_workspace_file(bridge, binding, filename, MAX_MEASUREMENT_BYTES)
    try:
        document = wire_json.loads(raw.decode("utf-8"), object_pairs_hook=wire_json.unique_fields)
    except RecursionError as error:
        raise ValueError("The measurement file is nested too deeply.") from error
    check_research_input(document)
    return raw, measurement(document), artifact


def read_artifact_file(bridge, binding, spec, *, file_limit=MAX_ARTIFACT_BYTES, read_limit=MAX_SOURCE_BYTES, sink=None):
    if (not isinstance(spec, dict) or not set(ARTIFACT_FILE["required"]) <= spec.keys() <= ARTIFACT_FILE["properties"].keys()
            or not isinstance(spec["media_type"], str) or not re.fullmatch(MEDIA_TYPE, spec["media_type"])
            or ("locator" in spec and not text_field(spec["locator"]))):
        raise ValueError("Provide an artifact file, a type/subtype media type, and an optional source locator.")
    if "root" in spec and not isinstance(spec["root"], str):
        raise ValueError("Select a configured artifact root by name.")
    if "revision" in spec and not isinstance(spec["revision"], str):
        raise ValueError("Select a Git revision by name.")
    if sink is not None and (not isinstance(spec.get("expected_sha256"), str)
                             or not re.fullmatch(r"[a-f0-9]{64}", spec["expected_sha256"])
                             or (SELECTORS.keys() | {"revision", "retain_file", "occurrence"}) & spec.keys()):
        raise ValueError("Direct capture needs a whole workspace file and its expected_sha256.")
    limit = MAX_SOURCE_BYTES if SELECTORS.keys() & spec.keys() else file_limit
    raw, artifact = read_workspace_file(bridge, binding, spec["file"], min(limit, read_limit),
                                        root_name=spec.get("root"), revision=spec.get("revision"), sink=sink)
    if "root" in spec:
        artifact["root"] = spec["root"]
    artifact["media_type"] = spec["media_type"].lower()
    if "locator" in spec:
        artifact["locator"] = spec["locator"].strip()
    selected, artifact = select_bytes(raw, artifact, spec, MAX_ARTIFACT_BYTES)
    if selected is not None:
        check_research_bytes(bridge, binding, selected)
    return selected, artifact


def acquisition_kind(artifact):
    if "commit" in artifact:
        return "git_blob"
    return "research_file" if "root" in artifact else "workspace_file"


def finding_artifact(bridge, binding, selection, *, file_limit=MAX_ARTIFACT_BYTES, read_limit=MAX_SOURCE_BYTES):
    spec = {"file": selection} if isinstance(selection, str) else selection
    if not isinstance(spec, dict) or not isinstance(spec.get("file"), str):
        raise ValueError("Select each file by relative path or a file selection object.")
    if "media_type" not in spec:
        name = spec["file"]
        guessed = mimetypes.guess_type(name)[0]
        if not guessed and (Path(name).suffix in {".log", ".rs", ".toml", ".patch", ".diff"}
                            or Path(name).name == "Makefile" or {"lines", "quote"} & spec.keys()):
            guessed = "text/plain"
        spec = {**spec, "media_type": guessed or "application/octet-stream"}
    return read_artifact_file(bridge, binding, spec, file_limit=file_limit, read_limit=read_limit)


def finding_attachments(bridge, binding, selections):
    """Split only an explicitly selected whole file, from a single verified read."""
    attachments = []
    available = MAX_RETAINED_BYTES
    unread = MAX_INPUT_BYTES
    for spec in selections:
        if not unread:
            raise ValueError("Reading the original inputs for a finding is limited to 128 MiB.")
        remaining = MAX_SOURCES - len(attachments)
        if not remaining:
            raise ValueError(f"Select up to {MAX_SOURCES} evidence files or parts in total.")
        limit = MAX_ARTIFACT_BYTES
        if isinstance(spec, dict) and "split" in spec:
            if spec["split"] is not True or (SELECTION_FIELDS.keys() - {"expected_sha256"}) & spec.keys():
                raise ValueError("Use split=true only for a complete authorized file without an excerpt.")
            spec = {k: v for k, v in spec.items() if k != "split"}
            limit = min(remaining * MAX_ARTIFACT_BYTES, MAX_RETAINED_BYTES)
        raw, meta = finding_artifact(bridge, binding, spec, file_limit=limit, read_limit=unread)
        unread -= meta.get("source_bytes", len(raw))
        available -= len(raw)
        if available < 0:
            raise ValueError("Select up to 2 MiB of evidence per finding, counting all files and parts.")
        if len(raw) <= MAX_ARTIFACT_BYTES:
            attachments.append((raw, meta))
            continue
        start = 0
        while start < len(raw):
            if len(attachments) == MAX_SOURCES:
                raise ValueError(f"The file needs more than the remaining {remaining} parts.")
            end = min(start + MAX_ARTIFACT_BYTES, len(raw))
            if meta["media_type"].startswith("text/") or meta["media_type"] == "application/json":
                while start < end < len(raw) and raw[end] & 0xC0 == 0x80:
                    end -= 1
            attachments.append(select_bytes(raw, dict(meta), {"byte_range": [start, end]}, MAX_ARTIFACT_BYTES))
            start = end
    return attachments
