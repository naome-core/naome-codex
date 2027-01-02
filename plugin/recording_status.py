"""Report whether this MCP request has an available local evidence destination."""

import os

from protocol_cli import DeliveryError, UnsupportedArchiveLayout, UnsupportedRuntime


def recording_status(bridge, binding, issue):
    if not binding:
        return {"view": "recording", "project": None, "lab": None, "recording": issue}
    lab = binding["lab"]
    state = "lab_unselected"
    if bridge.paused(binding["project"]):
        state = "paused"
    elif lab:
        try:
            path = bridge.require_lab(lab, allow_initializing=True)
            runtime = bridge.configured_lab(binding)["nao"]
            if path is None:
                # Check the selected executable again, without installing it or initializing an archive.
                bridge.capabilities(lab, executable=runtime)
                state = "setup_approved"
            else:
                bridge.call(lab, "status", executable=runtime)
                if os.access(path, os.R_OK | os.W_OK) and os.access(lab, os.W_OK):
                    state = "ready" if bridge.shared_lab(binding).targets else "manual_only"
                else:
                    state = "archive_unavailable"
        except UnsupportedArchiveLayout:
            state = "archive_unsupported"
        except UnsupportedRuntime:
            state = "protocol_mismatch"
        except DeliveryError:
            state = "archive_unavailable"
    return {"view": "recording", "project": binding["project_name"], "lab": binding["lab_name"], "recording": state}
