"""Read a bounded, explicitly selected measurement artifact in its enrolled workspace."""

import hashlib
import json
import os
import stat
from pathlib import Path

from evidence import measurement

MAX_MEASUREMENT_BYTES = 16 * 1024


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON keys in the measurement file.")
        result[key] = value
    return result


def read_measurement_file(bridge, binding, filename):
    if not isinstance(filename, str) or not filename or len(filename) > 500:
        raise ValueError("Provide a relative JSON measurement file in the enrolled workspace.")
    relative = Path(filename)
    if relative.anchor or ".." in relative.parts or ":" in filename or relative.suffix.lower() != ".json":
        raise ValueError("Use a workspace-relative .json file.")
    if not binding["cwd"]:
        raise ValueError("Start a new turn in the measurement workspace to capture a file.")
    root = Path(binding["cwd"]).resolve(strict=True)
    path = (root / relative).resolve(strict=True)
    if root not in path.parents or not path.is_file():
        raise ValueError("The measurement file must be a regular file inside the enrolled workspace.")
    if bridge.project_at(str(path.parent)) != binding["project"]:
        raise ValueError("The measurement file belongs to a different workspace.")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        opened = os.fstat(source.fileno())
        resolved = (root / relative).resolve(strict=True)
        if root not in resolved.parents or not stat.S_ISREG(opened.st_mode) or not os.path.samestat(opened, resolved.stat()):
            raise ValueError("The measurement file changed during capture.")
        raw = source.read(MAX_MEASUREMENT_BYTES + 1)
    if len(raw) > MAX_MEASUREMENT_BYTES:
        raise ValueError("The measurement file exceeds 16 KiB.")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except RecursionError as error:
        raise ValueError("The measurement file is nested too deeply.") from error
    reading = measurement(document)
    artifact = {"file": relative.as_posix(), "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    return raw, reading, artifact
