"""Provision a private lab for an explicitly approved local workspace."""

import os
import re
import tempfile
from pathlib import Path

from bridge import Bridge
from local_paths import data_root
from project import provisioning, save_config
from protocol_cli import DeliveryError, archive_file
from runtime_install import cached_runtime, install_runtime, runtime_ready
from workspace import directory_id, workspace_root


def eligible(bridge, root, cwd):
    if (bridge.recording_paused or root == root.parent or root == Path.home().resolve()
            or bridge.config_path.is_relative_to(root) or bridge.state.resolve().is_relative_to(root)):
        return False
    internal = (data_root(bridge) / "Archives", data_root(bridge) / "Runtime",
                Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")), Path(__file__).parent)
    if any(root.is_relative_to(path.resolve()) or path.resolve().is_relative_to(root) for path in internal):
        return False
    if bridge.excluded(root) or bridge.excluded(cwd):
        return False
    return not any((project.get("recording_paused") or project.get("automatic_research") is False)
                   and any(path.is_relative_to(Path(project["workspace"]).resolve()) for path in (root, cwd))
                   for project in bridge.projects.values())


def project_name(bridge, root):
    base = re.sub("[^a-z0-9]+", "-", root.name.casefold()).strip("-")[:40].rstrip("-") or "project"
    taken = set(bridge.project_scopes) | {key.casefold() for key in bridge.projects}
    name = base
    i = 1
    while name in taken:
        i += 1
        name = f"{base}-{i}"
    return name


def new_lab(bridge):
    base = data_root(bridge)
    parent = base / "Archives"
    if parent.is_symlink():
        raise DeliveryError("The private archive root must not be a symbolic link.")
    if parent.is_dir() and not bridge.projects:
        for item in parent.iterdir():
            # A process killed during reservation can leave an empty directory.
            # An unregistered archive is never opened, removed or adopted.
            if (item.is_symlink() or not item.is_dir() or not item.name.startswith("personal-")
                    or any(item.iterdir())):
                raise DeliveryError("Unregistered archives are present. Restore the original configuration before setup.")
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    private = bridge.use_private_runtime
    runtime = cached_runtime(base) if private else bridge.nao
    directory = Path(tempfile.mkdtemp(prefix="personal-", dir=parent)).resolve()
    return directory, {"directory_identity": directory_id(directory), "initializing": True,
                       "nao": str(runtime), "private_runtime": private}


def activate(bridge, name, project):
    """Finish an approved reservation without replacing a missing or unfamiliar archive."""
    lab = project["managed_archive"]
    directory = Path(project["lab"])
    if directory.is_symlink() or not directory.is_dir() or directory_id(directory) != lab["directory_identity"]:
        raise DeliveryError("The original project lab is unavailable. Its queue is retained.")
    runtime = Path(lab["nao"])
    if lab["private_runtime"]:
        install_runtime(runtime, bridge.allow_download)
    if not lab.get("initializing"):
        return bridge

    def save(bridge, archive):
        projects = bridge.config["projects"]
        save_config(bridge, projects={**projects, name: {**projects[name], "managed_archive": archive}})
        return Bridge()

    path = archive_file(directory)
    if not path.exists():
        with tempfile.TemporaryDirectory(dir=directory, prefix=".init-") as stage:
            bridge.call(stage, "init", timeout=8, executable=runtime)
            bridge.call(stage, "status", executable=runtime)
            source = archive_file(stage)
            lab = {**lab, "archive_identity": directory_id(source)}
            bridge = save(bridge, lab)
            os.link(source, path)
    if path.is_symlink() or directory_id(path) != lab.get("archive_identity"):
        raise DeliveryError("The project archive changed during setup. It has been left intact.")
    return save(bridge, {key: value for key, value in lab.items() if key != "initializing"})


def setup_approved(bridge, cwd):
    root = workspace_root(cwd)
    return root in bridge.approved_workspaces and eligible(bridge, root, cwd)


def ensure_workspace(bridge, cwd, thread, turn, started):
    """Create or restore a destination only for an authorized write request."""
    root = workspace_root(cwd)
    if not eligible(bridge, root, cwd):
        return bridge
    matches = bridge.matching_projects(cwd, descendants=True)
    if len(matches) > 1:
        return bridge
    if matches:
        project = bridge.projects[matches[0]]
        lab = project.get("managed_archive", {})
        if not lab:
            return bridge
        if project["workspace"] == str(root) and not lab.get("initializing"):
            try:
                if not lab["private_runtime"] or runtime_ready(Path(lab["nao"])):
                    return bridge
            except (DeliveryError, OSError):
                pass
    elif root not in bridge.approved_workspaces:
        return bridge

    with provisioning(bridge.config_path) as current:
        if not eligible(current, root, cwd) or workspace_root(cwd) != root:
            return current
        matches = current.matching_projects(cwd, descendants=True)
        if len(matches) > 1:
            return current
        if current.state.is_file():
            with current.open(read_only=True) as db:
                chat = db.execute("SELECT project FROM conversation WHERE session=?", (thread,)).fetchone()
                if chat and (chat["project"] not in matches or current.stale_turn(db, thread, turn, started)):
                    raise ValueError("This chat or turn cannot enroll a different workspace.")
        projects = current.config.get("projects", {})
        if matches:
            name = current.project_names[matches[0]]
            project = projects[name]
            if "managed_archive" not in project:
                return current
            if project["workspace"] != str(root) and "workspace_identity" in project:
                project = {**project, "workspace": str(root)}
                save_config(current, projects={**projects, name: project})
                current = Bridge()
        else:
            if root not in current.approved_workspaces:
                return current
            identity = directory_id(root)
            if any(p.get("workspace_identity") == identity for p in projects.values()):
                return current
            name = project_name(current, root)
            lab, archive = new_lab(current)
            project = {"workspace": str(root), "workspace_identity": identity,
                       "lab": str(lab), "managed_archive": archive, "protocol": {"archive_access": True}}
            # The approved path permits one enrollment. Future access follows the workspace identity.
            remaining = [path for path in current.config["approved_workspaces"] if Path(path).resolve() != root]
            save_config(current, projects={**projects, name: project}, approved_workspaces=remaining)
            current = Bridge()
        try:
            return activate(current, name, project)
        except (DeliveryError, OSError) as error:
            current = Bridge()
            current.setup_issue = str(error) if isinstance(error, DeliveryError) else "Project lab setup was interrupted."
            return current
