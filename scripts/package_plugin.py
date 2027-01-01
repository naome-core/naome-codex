"""Build a bundled local marketplace or a portable desktop submission ZIP."""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
from mcp_server import tool_catalog
from runtime_install import asset_name, download, release_digests, target, verified_executable


PYTHON = "3.13.18"
BUILD = "20261215"
BUILD_SOURCE = "e71e6429170678ded6b7c5033cb9a71254df6260"
NOTICE_HASH = "aac4c770bdc0cb225ef78ad2766f6b56e0a727288c90be93c483dd646bce6fd3"
PYTHON_HASHES = {
    "aarch64-apple-darwin": "d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8",
    "x86_64-unknown-linux-gnu": "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7",
    "x86_64-pc-windows-msvc": "8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932",
}
MIB = 1024**2
ZIP_LIMIT = 100_000_000
SKIP = {"__pycache__", ".DS_Store", "site-packages", "test", "tests", "ensurepip", "idlelib", "tkinter"}
ROOT_FILES = {".mcp.json", "mcp.json", "plugin.json", "protocol-release.json"}
SOURCE_SUFFIXES = {".css", ".gif", ".html", ".jpeg", ".jpg", ".js", ".json", ".md", ".png", ".py", ".svg", ".txt"}


def web_asset(url, limit):
    with urlopen(url, timeout=60) as response:
        return response.read(limit + 1)


def cached_asset(cache, name, limit, fetch, verify, offline):
    file = cache / name
    if file.is_file():
        with file.open("rb") as stream:
            data = stream.read(limit + 1)
    elif offline:
        raise ValueError(f"Missing verified build input in the offline cache: {name}")
    else:
        data = fetch()
    if len(data) > limit:
        raise ValueError(f"Build input exceeds the size limit: {name}")
    verified = verify(data)
    if not file.exists():
        file.write_bytes(data)
    return data, verified


def pinned_download(cache, name, url, checksum, limit, offline):
    def verify(data):
        if hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError(f"Unexpected release digest for {name}")

    data, _ = cached_asset(cache, name, limit, lambda: web_asset(url, limit), verify, offline)
    return data


def python_runtime(triple, cache, destination, offline):
    name = f"cpython-{PYTHON}+{BUILD}-{triple}-install_only_stripped.tar.gz"
    url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{BUILD}/" + name.replace("+", "%2B")
    raw = pinned_download(cache, name, url, PYTHON_HASHES[triple], 64 * MIB, offline)
    # Copy regular files only. Exclude installers, startup customization, and optional GUI and DBM extensions.
    windows = triple.endswith("-msvc")
    exe = "python/python.exe" if windows else "python/bin/python3.13"
    notice = "python/LICENSE.txt" if windows else "python/lib/python3.13/LICENSE.txt"
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for item in archive:
            if not item.isfile() or not item.name.startswith("python/"):
                continue
            relative = PurePosixPath(item.name)
            if ".." in relative.parts or ":" in item.name or "\\" in item.name:
                raise ValueError("Invalid runtime path.")
            if SKIP.intersection(relative.parts) or relative.name.endswith(".pyc"):
                continue
            if re.match(r"^(?:_dbm|_tkinter)(?:\.|$)|^(?:tcl|tk)[0-9].*\.dll$", relative.name):
                continue
            if windows:
                include = (item.name.startswith(("python/Lib/", "python/DLLs/")) or
                           len(relative.parts) == 2 and item.name.endswith(".dll"))
            else:
                include = item.name.startswith(("python/lib/python3.13/", "python/lib/libpython3.13."))
            if item.name not in (exe, notice) and not include:
                continue
            path = destination.joinpath(*relative.parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as source, path.open("xb") as output:
                shutil.copyfileobj(source, output)
            path.chmod(0o755 if item.name == exe or item.mode & 0o111 else 0o644)
    if not (destination / exe).is_file() or not (destination / notice).is_file():
        raise ValueError("The chosen runtime is missing the interpreter or its license.")
    (destination / "python-source.txt").write_bytes(f"{url}\nSHA-256 {PYTHON_HASHES[triple]}\n".encode())
    return f"runtime/{exe}"


def python_notices(cache, runtime, offline):
    """Include the upstream build's license notices and source reference."""
    source = f"python-build-standalone-{BUILD_SOURCE}"
    url = f"https://codeload.github.com/astral-sh/python-build-standalone/tar.gz/{BUILD_SOURCE}"
    raw = pinned_download(cache, f"{source}.tar.gz", url, NOTICE_HASH, 5 * MIB, offline)
    notices = runtime / "python-build-licenses"
    notices.mkdir()
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for item in archive:
            path = PurePosixPath(item.name)
            if (item.isfile() and path.parent.as_posix() == source
                    and re.fullmatch(r"LICENSE(?:\.[A-Za-z0-9-]+\.txt)?", path.name)):
                (notices / path.name).write_bytes(archive.extractfile(item).read())
    if not all((notices / name).is_file() for name in ("LICENSE", "LICENSE.cpython.txt", "LICENSE.openssl-3.txt")):
        raise ValueError("The pinned Python build notices are incomplete.")
    (notices / "source.txt").write_bytes(
        (f"Build recipes and upstream dependency sources:\n"
         f"https://github.com/astral-sh/python-build-standalone/tree/{BUILD_SOURCE}\n"
         f"Source archive: {url}\nSHA-256 {NOTICE_HASH}\n"
         "Notices cover the upstream build. This package omits optional components, including _dbm and _tkinter.\n"
         ).encode())


def protocol_runtime(triple, cache, runtime, offline):
    release_digests(triple)
    name = asset_name(triple)
    raw, _ = cached_asset(cache, name, 32 * MIB, lambda: download(triple),
                          lambda data: verified_executable(triple, data), offline)
    if triple.endswith("-msvc"):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            license_text = archive.read("LICENSE")
    else:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
            license_text = archive.extractfile("./LICENSE").read()
    (runtime / name).write_bytes(raw)
    (runtime / "protocol-LICENSE.txt").write_bytes(license_text)


def copy_plugin_source(plugin, submission):
    source = ROOT / "plugin"
    excluded = {".codex-plugin", ".mcp.json"} if submission else set()
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if SKIP.intersection(relative.parts) or path.suffix == ".pyc" or relative.parts[0] in excluded:
            continue
        if path.is_symlink():
            raise ValueError(f"Unexpected symbolic link in plugin source: {relative.as_posix()}")
        if path.is_dir() and relative.parts[0] in {".codex-plugin", "assets", "skills"}:
            continue
        in_source = (len(relative.parts) == 1 and (path.name in ROOT_FILES or path.suffix == ".py")
                     or relative.parts[0] in {".codex-plugin", "assets", "skills"}
                     and path.suffix in SOURCE_SUFFIXES)
        if not path.is_file() or not in_source:
            raise ValueError(f"Unexpected file in plugin source: {relative.as_posix()}")
        dest = plugin / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)


def bundle(triple, cache, plugin, submission, offline):
    copy_plugin_source(plugin, submission)
    shutil.copyfile(ROOT / "LICENSE", plugin / "LICENSE")
    runtime = plugin / "runtime"
    runtime.mkdir()
    # The catalog describes every possible effect across disposable and enrolled profiles.
    tools = tool_catalog(network=False)
    (runtime / "tools.json").write_bytes(json.dumps(tools, sort_keys=True).encode())
    protocol_runtime(triple, cache, runtime, offline)
    command = python_runtime(triple, cache, runtime, offline)
    python_notices(cache, runtime, offline)
    for name in ("mcp.json",) if submission else (".mcp.json", "mcp.json"):
        manifest = plugin / name
        spec = json.loads(manifest.read_bytes())
        server = spec["mcpServers"]["naome"]
        server["command"] = f"./{command}"
        server["args"] = ["-E", "-s", "-S", "-B", *server["args"]]
        manifest.write_bytes((json.dumps(spec, indent=2) + "\n").encode())


def submission_zip(plugin, output):
    members = sorted(path for path in plugin.rglob("*") if path.is_file())
    if not members or len(members) > 5000 or sum(path.stat().st_size for path in members) > 512 * MIB:
        raise ValueError("Plugin tree exceeds the submission ZIP limits.")
    normalized = {}
    with zipfile.ZipFile(output, mode="x", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in members:
            relative = path.relative_to(plugin)
            name = relative.as_posix()
            if (path.is_symlink() or path.stat().st_size > 100 * MIB or len(relative.parts) > 20
                    or any(not part or part != part.strip() or part in (".", "..") or "\\" in part
                           for part in relative.parts)):
                raise ValueError(f"Invalid ZIP member: {name}")
            for prefix in (*relative.parents, relative):
                exact = prefix.as_posix()
                canonical = unicodedata.normalize("NFC", exact).casefold()
                if normalized.setdefault(canonical, exact) != exact:
                    raise ValueError(f"Conflicting ZIP member path: {name}")
            info = zipfile.ZipInfo(name)
            info.create_system = 3  # Store POSIX modes even when building on Windows.
            executable = name.startswith("runtime/python/bin/") or name.endswith(
                (".exe", ".dll", ".pyd", ".so", ".dylib"))
            info.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with path.open("rb") as source, archive.open(info, mode="w") as member:
                shutil.copyfileobj(source, member)
    if output.stat().st_size > ZIP_LIMIT:
        raise ValueError("Compressed plugin ZIP exceeds 100 MB.")


def package(triple, cache, destination, *, submission=False, offline=False):
    """Assemble from source into a new destination."""
    if submission and destination.suffix.lower() != ".zip":
        raise ValueError("Choose a .zip destination for a submission package.")
    cache.mkdir(parents=True, exist_ok=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(destination):
        raise ValueError("Use a new output destination.")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        staging = Path(temp)
        root = staging / "marketplace"
        plugin = root / "plugin"
        bundle(triple, cache, plugin, submission, offline)
        if submission:
            archive = staging / "plugin.zip"
            submission_zip(plugin, archive)
            os.link(archive, destination)
        else:
            catalog = Path(".agents/plugins/marketplace.json")
            (root / catalog.parent).mkdir(parents=True)
            shutil.copyfile(ROOT / catalog, root / catalog)
            root.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--target", choices=PYTHON_HASHES)
    parser.add_argument("--cache", type=Path, help="Reuse downloaded, verified build inputs.")
    parser.add_argument("--submission-zip", action="store_true", help="Write a ZIP with the portable plugin at its root.")
    parser.add_argument("--offline", action="store_true", help="Require all build inputs in --cache.")
    options = parser.parse_args()
    if options.offline and options.cache is None:
        parser.error("--offline requires --cache")
    with tempfile.TemporaryDirectory() as work:
        package(options.target or target(), options.cache or Path(work), options.destination,
                submission=options.submission_zip, offline=options.offline)
