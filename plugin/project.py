"""Create a local project and enroll its lab in Naome."""

import errno
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from bridge import Bridge
from protocol_cli import DeliveryError, archive_file
from local_paths import DATA_DIR, data_root
from runtime_install import cached_runtime, install_runtime
from workspace import directory_id, git_common_dir

PROJECT = r"[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?"
DEFAULT_WORKSPACE_ROOT = Path.home() / "Documents" / "NAOME Projects"
DEFAULT_ARCHIVE_ROOT = DATA_DIR / "Archives"


@contextmanager
def provisioning(path):
    """Serialize all enrollment updates, including simultaneous first requests."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_name("provisioning.lock").open("a") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError as error:
            if error.errno not in (errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                raise
            raise DeliveryError("Another Naome project is being created. Retry in a moment.") from error
        yield Bridge()


def create_project(bridge, arguments):
    name = arguments.get("project")
    if not isinstance(name, str) or not re.fullmatch(PROJECT, name) or set(arguments) != {"project"}:
        raise ValueError("Provide a project name of 1–48 lowercase letters, digits, or internal hyphens.")
    if os.name == "nt" and name in {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                                     *(f"lpt{i}" for i in range(1, 10))}:
        raise ValueError("Choose a project name other than a reserved Windows device name.")
    def allowed(bridge):
        return not bridge.recording_paused and bridge.config.get("provisioning", {}).get("allow_project_creation") is True

    if not allowed(bridge):
        raise ValueError("Project creation requires approval in the local research settings.")
    with provisioning(bridge.config_path) as bridge:
        if not allowed(bridge):
            raise ValueError("Project creation approval changed. Review the local research settings.")
        configured = bridge.config.get("projects", {})
        project = configured.get(name)
        if project is None:
            if name in bridge.projects or name in bridge.project_scopes:
                raise ValueError(f"The project name or archive scope {name} is already registered.")
            project = initialize_project(bridge, name)
            lab = project["lab"]
            created = True
        else:
            if project.get("managed") is not True:
                raise ValueError(f"Project {name} already exists with a different setup.")
            labs, default = bridge.project_labs(project.get("archive_scope", name))
            if default is None:
                raise ValueError(f"Set default_lab to select the archive for managed project {name}.")
            lab = labs[default]["path"]
            created = False
        if not Path(project["workspace"]).is_dir():
            raise DeliveryError(f"The registered workspace for {name} is unavailable.")
        bridge.require_lab(lab)
        if not created:
            bridge.call(lab, "status", executable=labs[default]["nao"])
        return {"project": name, "created": created, "workspace": project["workspace"],
                "lab": {"directory": lab, "archive": str(archive_file(lab))}}


def initialize_project(bridge, name):
    settings = bridge.config.get("provisioning", {})
    workspace_root = Path(settings.get("workspace_root", DEFAULT_WORKSPACE_ROOT))
    archive_root = Path(settings.get("archive_root", DEFAULT_ARCHIVE_ROOT))
    if not workspace_root.is_absolute() or not archive_root.is_absolute():
        raise ValueError("Naome provisioning roots must be absolute paths.")
    workspace, lab = workspace_root.resolve() / name, archive_root.resolve() / name
    if workspace.is_relative_to(lab) or lab.is_relative_to(workspace):
        raise ValueError("The workspace and archive directories must be separate.")
    if any(path.exists() or path.is_symlink() for path in (workspace, lab)):
        raise ValueError(f"An existing workspace or archive directory already uses the name {name}.")
    for enrolled in bridge.projects.values():
        prior = Path(enrolled["workspace"]).resolve()
        if workspace.is_relative_to(prior) or prior.is_relative_to(workspace):
            raise ValueError("The new workspace overlaps an enrolled project.")

    workspace.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lab.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if git_common_dir(workspace.parent) is not None:
        raise ValueError("Create the new project outside an existing Git checkout.")

    with ExitStack() as rollback:
        lab.mkdir(mode=0o700)
        rollback.callback(shutil.rmtree, lab)
        workspace.mkdir(mode=0o700)
        rollback.callback(workspace.rmdir)
        runtime = bridge.nao
        if bridge.use_private_runtime:
            runtime = cached_runtime(data_root(bridge))
            install_runtime(runtime, bridge.allow_download)
        bridge.call(lab, "init", timeout=8, executable=runtime)
        bridge.require_lab(lab)
        project = {"workspace": str(workspace), "lab": str(lab), "managed": True,
                   "protocol": {"archive_access": True}, "managed_archive": {
                       "directory_identity": directory_id(lab), "archive_identity": directory_id(archive_file(lab)),
                       "nao": str(runtime), "private_runtime": bridge.use_private_runtime}}
        save_config(bridge, projects={**bridge.config.get("projects", {}), name: project})
        rollback.pop_all()
    return project


def save_config(bridge, **changes):
    path = bridge.config_path
    amended = {**bridge.config, **changes}
    output = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temporary = Path(output.name)
    try:
        with output:
            json.dump(amended, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        # A Windows reader can briefly block replacement of the configuration.
        for delay in (0.025, 0.05, 0.1, None):
            current = path.read_bytes() if path.is_file() else None
            if bridge.config_bytes != current:
                raise DeliveryError("The Naome configuration changed during setup. Retry the project creation.")
            try:
                os.replace(temporary, path)
            except PermissionError as error:
                if delay is None or getattr(error, "winerror", None) not in (5, 32):
                    raise
                time.sleep(delay)
            else:
                break
    finally:
        temporary.unlink(missing_ok=True)
