"""Check the enrolled destination and current Codex hook trust at the start of research."""

import json
import os
import subprocess
from pathlib import Path
from threading import Timer

EVENTS = ("userPromptSubmit", "preToolUse", "postToolUse", "stop", "interrupt")
PLUGIN = "naome-codex@naome-local"


def installed_hooks(workspace):
    try:
        with subprocess.Popen(["codex", "app-server", "--stdio"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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
                    raise ValueError("Codex closed the status connection.")

                request(1, "initialize", {"clientInfo": {"name": "naome_status", "version": "1"},
                                          "capabilities": {"experimentalApi": True}})
                host.stdin.write('{"method":"initialized"}\n')
                hooks = request(2, "hooks/list", {"cwds": [workspace]})["data"][0]["hooks"]
                return {h["eventName"]: {"enabled": h["enabled"], "trust": h["trustStatus"]}
                        for h in hooks if h.get("pluginId") == PLUGIN and h["eventName"] in EVENTS}
            finally:
                timeout.cancel()
                host.kill()
    except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.SubprocessError):
        return None


def recording_status(bridge, binding, workspace):
    if binding:
        workspace = binding["cwd"]
    if not isinstance(workspace, str) or not Path(workspace).is_absolute() or not Path(workspace).is_dir():
        raise ValueError("Provide the absolute workspace directory when this turn has no binding token.")
    scope = bridge.project_at(workspace)
    project = bridge.project_names.get(scope)
    lab = binding["lab_name"] if binding else None
    hooks = installed_hooks(workspace)
    inactive = [] if hooks is None else [
        event for event in EVENTS if not hooks.get(event, {}).get("enabled")
        or hooks[event]["trust"] not in ("trusted", "managed")
    ]
    if not project:
        state = "workspace_unenrolled"
    elif any(event in inactive for event in EVENTS[:3]):
        state = "hooks_inactive"
    elif not binding:
        state = "turn_unbound"
    elif not lab:
        state = "lab_unselected"
    elif not (Path(binding["lab"]) / "archive.sqlite").is_file() or not (
            os.access(Path(binding["lab"]) / "archive.sqlite", os.R_OK | os.W_OK)
            and os.access(binding["lab"], os.W_OK)
            and os.access(bridge.configured_lab(binding)["nao"] or bridge.nao, os.X_OK)):
        state = "archive_unavailable"
    elif inactive:
        state = "hooks_partial"
    elif hooks is None:
        state = "hooks_unverified"
    else:
        state = "ready"
    return {"view": "recording", "project": project, "lab": lab, "recording": state, "hooks": hooks}
