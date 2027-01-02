"""Install the pinned Protocol release privately. Never replace a system executable."""

import hashlib
import os
import platform
import sys
import tempfile
from pathlib import Path

from protocol_cli import DeliveryError, PROTOCOL_VERSION, RELEASE

TARGETS = {
    ("darwin", "arm64"): ("aarch64-apple-darwin", "macos_arm64_sha256"),
    ("linux", "x86_64"): ("x86_64-unknown-linux-gnu", "linux_x64_sha256"),
    ("win32", "amd64"): ("x86_64-pc-windows-msvc", "windows_x64_sha256"),
}
EXE = "nao.exe" if os.name == "nt" else "nao"
LIMIT = 32 * 1024 * 1024


def target():
    choice = TARGETS.get((sys.platform, platform.machine().lower()))
    if choice is None:
        raise DeliveryError("No packaged Protocol runtime for this platform. Configure a compatible nao.")
    return choice[0]


def asset_name(triple):
    extension = "zip" if triple.endswith("-msvc") else "tar.gz"
    return f"nao-v{PROTOCOL_VERSION}-{triple}.{extension}"


def release_digests(triple):
    key = next((key for name, key in TARGETS.values() if name == triple), None)
    package = RELEASE.get(key)
    executable = RELEASE["executables"].get(triple)
    if not package or not executable:
        raise DeliveryError(f"No verified Protocol {PROTOCOL_VERSION} package is pinned for {triple}.")
    return package, executable


def verified_executable(triple, archive):
    """Read only the named regular binary from a digest-verified release archive."""
    import io
    import tarfile
    import zipfile

    package, executable = release_digests(triple)
    if len(archive) > LIMIT or hashlib.sha256(archive).hexdigest() != package:
        raise DeliveryError("Protocol release checksum mismatch. The download was discarded.")
    if triple.endswith("-msvc"):
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            data = bundle.read("nao.exe")
    else:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
            info = bundle.getmember("./nao")
            if not info.isfile():
                raise DeliveryError("The Protocol package has no regular executable.")
            data = bundle.extractfile(info).read(LIMIT + 1)
    if hashlib.sha256(data).hexdigest() != executable:
        raise DeliveryError("Protocol executable checksum mismatch.")
    return data


def download(triple):
    """Only the fixed public release URL is requested. No workspace information is sent."""
    import time
    from http.client import HTTPException
    from urllib.request import HTTPRedirectHandler, build_opener
    from urllib.parse import urlsplit

    release_digests(triple)

    class SecureRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if urlsplit(newurl).scheme != "https":
                raise DeliveryError("The Protocol release requires an HTTPS connection.")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    url = f"https://github.com/naome-core/naome-protocol/releases/download/v{PROTOCOL_VERSION}/{asset_name(triple)}"
    payload = bytearray()
    deadline = time.monotonic() + 40
    try:
        with build_opener(SecureRedirect).open(url, timeout=10) as response:
            while chunk := response.read(128 * 1024):
                payload.extend(chunk)
                if len(payload) > LIMIT or time.monotonic() > deadline:
                    raise TimeoutError
    except (OSError, HTTPException, ValueError) as error:
        raise DeliveryError("The pinned Protocol release is unavailable. Setup will retry on later work.") from error
    return bytes(payload)


def cached_runtime(root):
    _, executable = release_digests(target())
    return root / "Runtime" / executable / EXE


def runtime_ready(path):
    if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
        raise DeliveryError("The private Protocol runtime directory must not use symbolic links.")
    if not path.is_file() or path.stat().st_size > LIMIT or not os.access(path, os.X_OK):
        return False
    digest = hashlib.sha256()
    with path.open("rb") as binary:
        for chunk in iter(lambda: binary.read(256 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == RELEASE["executables"][target()]


def install_runtime(path, allow_download):
    if runtime_ready(path):
        return
    triple = target()
    bundle = Path(__file__).with_name("runtime") / asset_name(triple)
    if bundle.is_file():
        raw = bundle.read_bytes()
    elif bundle.parent.exists():
        raise DeliveryError("The offline package is incomplete. Restore the package for this platform.")
    elif allow_download:
        raw = download(triple)
    else:
        raise DeliveryError("No bundled Protocol runtime is available and downloads are disabled.")
    binary = verified_executable(triple, raw)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(binary)
            out.flush()
            os.fsync(out.fileno())
            out.close()
            tmp.chmod(0o700)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
