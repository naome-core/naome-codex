"""Stage the pinned Protocol release for integration tests without changing PATH."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "plugin")]

from package_plugin import cached_asset
from runtime_install import EXE, LIMIT, asset_name, download, release_digests, target, verified_executable


def stage(directory, cache, *, offline=False):
    triple = target()
    release_digests(triple)
    cache.mkdir(parents=True, exist_ok=True)
    name = asset_name(triple)
    payload = cached_asset(cache, name, LIMIT, lambda: download(triple),
                           lambda data: verified_executable(triple, data), offline)
    directory.mkdir()
    path = directory / EXE
    path.write_bytes(verified_executable(triple, payload))
    path.chmod(0o700)
    return path.resolve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    print(stage(args.directory, args.cache, offline=args.offline))
