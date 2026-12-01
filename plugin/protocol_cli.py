"""Shared command paths and errors for the standalone Protocol CLI."""

import json
from pathlib import Path


PROTOCOL_VERSION = json.loads(Path(__file__).with_name("protocol-release.json").read_text())["protocol_version"]


class DeliveryError(Exception):
    pass


class UnsupportedArchiveLayout(DeliveryError):
    def __init__(self):
        super().__init__("Unsupported archive layout. Keep this archive with its matching CLI. "
                         f"For nao v{PROTOCOL_VERSION}, initialize archive.sqlite in a new lab directory.")


def unsupported_archive(failure):
    return isinstance(failure, dict) and (
        failure.get("code") == "unsupported_archive_schema" or failure.get("error") == "unsupported archive layout"
    )


def archive_file(lab):
    return Path(lab) / "archive.sqlite"


def archive_command(executable, lab, *args):
    return [str(executable), "--db", str(archive_file(lab)), *args]


def wrong_cli(executable):
    return (f"The executable at {executable} does not provide the standalone NAOME Protocol CLI. "
            f"Install nao v{PROTOCOL_VERSION} or set nao to a compatible standalone executable in the Naome Codex config.")
