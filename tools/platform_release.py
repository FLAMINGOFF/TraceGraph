"""Native build plans and signed offline installer selection. Never run an installer."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import __version__, proof, updates
from tracegraph.updates import require, version
from tools import distribute, release_guard

PLATFORMS = {"darwin": "aarch64.dmg", "linux": "amd64.deb", "win32": "x64-setup.exe"}
NATIVE = {
    "darwin": ("dmg", ("codesign", "spctl", "xcrun")),
    "linux": ("deb", ("gpg",)),
    "win32": ("nsis", ("signtool",)),
}
FORMAT = "TraceGraph.installer-selection/1"


def native(platform, *, sign=False, online=False):
    """Plan by default. Only a provisioned matching publisher host can build."""
    require(platform in NATIVE)
    bundle, tools = NATIVE[platform]
    plan = dict(platform=platform, bundle=bundle, tools=("npm", *tools),
                installer=f"TraceGraph_{__version__}_{PLATFORMS[platform]}",
                needs_network=platform in {"darwin", "win32"}, signed=False)
    if not sign:
        return plan
    require(platform == sys.platform and (not plan["needs_network"] or online))
    # The existing build step owns tool checks, host keychain access, native
    # verification and (where configured) timestamping / notarization.
    cmd = [sys.executable, str(ROOT / "tools" / "distribute.py"), "--sign"]
    subprocess.run(cmd, cwd=ROOT, check=True, timeout=7200, stdout=sys.stderr)
    path = distribute.RELEASE / "bundle" / bundle / plan["installer"]
    require(not path.parent.is_symlink() and not path.is_symlink() and path.is_file())
    return dict(plan, signed=True, sha256=proof.digest(path), size=path.stat().st_size,
                inventory_sha256=sha256(proof.encode(release_guard.inventory())).hexdigest())


def _json(path: Path, limit: int):
    require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= limit)
    raw = path.read_bytes()
    value = json.loads(raw)
    require(isinstance(value, dict) and proof.encode(value) == raw)
    return value


def _sync(path: Path):
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path: Path, value):
    with path.open("xb") as file:
        file.write(proof.encode(value))
        file.flush()
        os.fsync(file.fileno())


@contextmanager
def _writer(root: Path):
    """Single writer. Leave a stale lock on abrupt death for manual review."""
    lock = root / ".writer"
    lock.mkdir(mode=0o700)
    try:
        yield
    finally:
        lock.rmdir()


def _slot(root: Path, item, platform):
    # Derive every local path from validated values rather than from a path
    # supplied by the feed or the cached pointer.
    require(type(item) is dict and set(item) == {"release", "sha256", "manifest"})
    version(item["release"])
    require(all(re.fullmatch("[a-f0-9]{64}", item[k]) for k in ("sha256", "manifest")))
    directory = root / ("package-" + item["manifest"])
    require(not directory.is_symlink())
    filename = f'TraceGraph_{item["release"]}_{PLATFORMS[platform]}'
    return directory, directory / filename


def _pointer(root, public, platform):
    path = root / "selected.json"
    require(not path.is_symlink())
    if not path.exists():
        return None
    state = _json(path, 4096)
    require(state.get("format") == FORMAT and state["platform"] == platform
            and state["publisher"] == sha256(bytes.fromhex(public)).hexdigest())
    _slot(root, state["active"], platform)
    require(version(state["high"]) >= version(state["active"]["release"]))
    if state["previous"] is not None:
        _slot(root, state["previous"], platform)
        require(version(state["previous"]["release"]) < version(state["active"]["release"]))
    return state


def _verify(root, item, public, platform, temp):
    folder, path = _slot(root, item, platform)
    require(proof.digest(folder / "release.json") == item["manifest"])
    # Never use a lower version floor for discovery. This verifies one exact
    # cached selection and rechecks publisher, expiry, length and content.
    with TemporaryDirectory(dir=temp) as check:
        body = updates.stage(folder, Path(check), public, "0.0.0")
    require(body["release"] == item["release"] and body["file"] == path.name
            and body["sha256"] == item["sha256"])
    return path


def _cache(feed, root, public, floor, platform, temp, same=None):
    incoming = temp / "incoming"
    incoming.mkdir()
    # Freeze the exact manifest being checked, even if removable media changes.
    manifest = _json(feed / "release.json", 4096)
    body = updates.stage(feed, incoming, public, floor)
    require(manifest["body"] == body and type(body["size"]) is int and body["size"] > 0)
    if same is not None:
        require(body["release"] == same)
    _write(incoming / "release.json", manifest)
    item = dict(release=body["release"], sha256=body["sha256"],
                manifest=proof.digest(incoming / "release.json"))
    folder, path = _slot(root, item, platform)
    require(path.name == body["file"])
    # Windows requires write access to flush the staged copy. Never open the
    # original feed for writing. Do not truncate or modify verified bytes.
    with (incoming / path.name).open("r+b") as package:
        os.fsync(package.fileno())
    _sync(incoming)
    if not folder.exists():
        incoming.rename(folder)
        _sync(root)
    # An interrupted earlier attempt may have left this immutable slot behind.
    _verify(root, item, public, platform, temp)
    return item


def select(command: str, root: Path, public: str, platform: str, *,
           current: str = __version__, feed: Path | None = None,
           previous: str | None = None, digest: str | None = None):
    """Select a signed installer in the caller's private cache, never an installed binary."""
    require(command in {"enroll", "advance", "rollback", "status"})
    require(root.is_dir() and not root.is_symlink() and platform in PLATFORMS)
    require(re.fullmatch("[a-fA-F0-9]{64}", public))
    version(current)
    with _writer(root), TemporaryDirectory(dir=root) as scratch:
        temp = Path(scratch)
        state = _pointer(root, public, platform)
        if command == "status":
            require(state is not None)
            _verify(root, state["active"], public, platform, temp)
            return state
        if command == "enroll":
            require(state is None and feed is not None)
            active = _cache(feed, root, public, "0.0.0", platform, temp, same=current)
            high, fallback = current, None
        elif command == "advance":
            require(state is not None and feed is not None)
            require(state["active"]["release"] == current)
            # A damaged or expired old package is not a usable fallback.
            _verify(root, state["active"], public, platform, temp)
            active = _cache(feed, root, public, state["high"], platform, temp)
            high, fallback = active["release"], state["active"]
        else:
            require(state is not None and feed is None and state["previous"] is not None)
            require(current == state["active"]["release"] and previous == state["previous"]["release"]
                    and digest == state["previous"]["sha256"])
            active = state["previous"]
            _verify(root, active, public, platform, temp)
            high, fallback = state["high"], None
        result = dict(format=FORMAT, publisher=sha256(bytes.fromhex(public)).hexdigest(),
                      platform=platform, high=high, active=active, previous=fallback)
        pending = temp / "selection"
        _write(pending, result)
        os.replace(pending, root / "selected.json")
        _sync(root)
        return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    for command in ("native", "enroll", "advance", "rollback", "status"):
        cmd = sub.add_parser(command)
        cmd.add_argument("--platform", choices=tuple(PLATFORMS), default=sys.platform)
        if command == "native":
            cmd.add_argument("--sign", action="store_true")
            cmd.add_argument("--online", action="store_true")
            continue
        cmd.add_argument("--root", type=Path, required=True)
        cmd.add_argument("--public", required=True)
        if command != "status":
            cmd.add_argument("--current", required=True)
        if command in ("enroll", "advance"):
            cmd.add_argument("--feed", type=Path, required=True)
        if command == "rollback":
            cmd.add_argument("--previous", required=True)
            cmd.add_argument("--digest", required=True)
    args = vars(p.parse_args())
    if args["command"] == "native":
        args.pop("command")
        result = native(**args)
    else:
        result = select(**args)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
