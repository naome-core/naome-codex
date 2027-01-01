"""Bind a local MCP request to the Codex thread, turn and enrolled workspace."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from threading import Timer

from automatic_setup import ensure_workspace, setup_approved


def host_command():
    """A macOS desktop install can supply Codex even without a shell installation."""
    cli = shutil.which("codex")
    if not cli and sys.platform == "darwin":
        for path in ("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
                     "/Applications/Codex.app/Contents/Resources/codex"):
            cli = shutil.which(path)
            if cli:
                break
    return cli


def thread_directory(thread):
    """Ask the local host for this thread's directory when Git metadata is absent."""
    cli = host_command()
    if not cli:
        return None
    try:
        with subprocess.Popen([cli, "app-server", "--stdio"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, encoding="utf-8") as host:
            timeout = Timer(5, host.kill)
            timeout.start()
            try:
                def request(i, method, params):
                    host.stdin.write(json.dumps({"id": i, "method": method, "params": params}) + "\n")
                    host.stdin.flush()
                    for line in host.stdout:
                        message = json.loads(line)
                        if message.get("id") == i:
                            return message["result"]
                    raise ValueError("The host did not return the requested thread.")

                request(1, "initialize", {"clientInfo": {"name": "naome_context", "version": "1"}})
                host.stdin.write('{"method":"initialized"}\n')
                result = request(2, "thread/read", {"threadId": thread, "includeTurns": False})["thread"]
                if result["id"] == thread and isinstance(result["cwd"], str):
                    return result["cwd"]
            finally:
                timeout.cancel()
                host.kill()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def bind_request(bridge, meta, *, write=False, setup=False):
    # The model supplies research arguments only. Never take a workspace,
    # session, route token or a turn ID from those arguments.
    context = meta.get("x-codex-turn-metadata") if isinstance(meta, dict) else None
    if not isinstance(context, dict):
        return bridge, None, "turn_unbound"
    thread, turn = context.get("thread_id"), context.get("turn_id")
    started = context.get("turn_started_at_unix_ms")
    if (not all(isinstance(v, str) and 0 < len(v.strip()) <= 160 and "\0" not in v for v in (thread, turn))
            or meta.get("threadId", thread) != thread
            or started is not None and (type(started) is not int or not 0 <= started < 2 ** 63)):
        return bridge, None, "turn_unbound"
    roots = context.get("workspaces", {})
    if not isinstance(roots, dict) or len(roots) > 1:
        return bridge, None, "turn_unbound"
    readonly = context.get("sandbox_mode") == "read-only"
    if not bridge.projects:
        if readonly:
            return bridge, None, "read_only"
        if bridge.recording_paused:
            return bridge, None, "paused"
        if not bridge.approved_workspaces:
            return bridge, None, "workspace_unenrolled"
    if roots:
        cwd, = roots
    else:
        cwd = bridge.turn_directory(thread, turn) or thread_directory(thread)
    if not isinstance(cwd, str) or "\0" in cwd or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
        return bridge, None, "turn_unbound"
    directory = Path(cwd).resolve()
    if setup:
        bridge = ensure_workspace(bridge, directory, thread, turn, started)
    matches = bridge.matching_projects(directory, descendants=True)
    if len(matches) != 1:
        if not matches and not readonly and setup_approved(bridge, directory):
            return bridge, None, "setup_approved"
        return bridge, None, "read_only" if readonly else "workspace_unenrolled"
    project, = matches
    if not write:
        return bridge, bridge.begin_read(project, thread, turn, cwd, started), None
    if bridge.paused(project) or not bridge.configuration_current():
        raise ValueError("Recording is paused or its approval changed. Review the local research settings.")
    binding, issue = bridge.begin_turn(project, thread, turn, cwd, started)
    if issue:
        raise ValueError(issue)
    return bridge, binding, None
