"""Optional signed offline update feed. Never launches an installer."""
from contextlib import closing
import json
import os
from pathlib import Path
import platform
import re
import sqlite3
import sys
import tempfile
import time

from . import __version__, proof


def require(ok):
    if not ok:
        raise ValueError("UNTRUSTED_RELEASE")


def version(v):
    require(isinstance(v,str) and re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}",v))
    return tuple(int(n) for n in v.split("."))


def _read(path,public):
    from nacl.exceptions import BadSignatureError
    from nacl.signing import VerifyKey
    try:
        require(not path.is_symlink() and path.is_file() and 0<path.stat().st_size<=4096)
        with path.open("rb") as source:
            raw=source.read(4097)
        manifest=json.loads(raw)
        require(len(raw)<=4096 and proof.encode(manifest)==raw and set(manifest)=={"body","signature"})
        body=manifest["body"]
        require(re.fullmatch("[0-9A-Fa-f]{64}",public))
        VerifyKey(bytes.fromhex(public)).verify(proof.encode(body),bytes.fromhex(manifest["signature"]))
        require(body["format"]=="TraceGraph.release/1" and type(body["expires"]) is int)
        version(body["release"])
        require(type(body["size"]) is int and 0<body["size"]<=512*1024**2
                and re.fullmatch("[0-9a-f]{64}",body["sha256"]))
        require(re.fullmatch(r"TraceGraph_"+re.escape(body["release"])+r"_(aarch64\.dmg|amd64\.deb|x64-setup\.exe)",
                             body["file"]))
        return body,raw
    except (ValueError,KeyError,TypeError,RecursionError,BadSignatureError):
        raise ValueError("UNTRUSTED_RELEASE") from None


def _check(path,body):
    require(not path.is_symlink() and path.is_file() and path.stat().st_size==body["size"]
            and proof.digest(path)==body["sha256"])


def _publish(feed,target,body,*,reuse):
    src=feed/body["file"]
    dest=target/body["file"]
    require(not target.is_symlink() and target.is_dir() and not dest.is_symlink())
    require(not src.is_symlink() and src.is_file() and body["size"]==src.stat().st_size)
    if dest.exists():
        require(reuse and not dest.samefile(src))
        _check(src,body)
        _check(dest,body)
        return
    with tempfile.TemporaryDirectory(dir=target) as temp:
        staged=Path(temp)/body["file"]
        with src.open("rb") as source, staged.open("xb") as out:
            remaining=body["size"]
            while remaining:
                chunk=source.read(min(1024**2,remaining))
                require(chunk)
                out.write(chunk)
                remaining-=len(chunk)
            require(not source.read(1))
            out.flush()
            os.fsync(out.fileno())
        _check(staged,body)
        require(body["expires"]>time.time())
        os.link(staged,dest)


def stage(feed,target,public,current):
    """Explicit publisher workflow. Keep cross-platform, exclusive creation."""
    require(not feed.is_symlink())
    body,_=_read(feed/"release.json",public)
    require(body["expires"]>time.time() and version(body["release"])>version(current))
    _publish(feed,target,body,reuse=False)
    return body


def _suffix():
    machine=platform.machine().lower()
    if sys.platform=="darwin" and machine in {"arm64","aarch64"}:
        return "aarch64.dmg"
    if machine in {"amd64","x86_64"}:
        if sys.platform=="linux":
            return "amd64.deb"
        if sys.platform=="win32":
            return "x64-setup.exe"
    raise ValueError("UNSUPPORTED_UPDATE_HOST")


def _sync(folder):
    if os.name!="nt":
        fd=os.open(folder,os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _advance(feed,target,key,suffix):
    body,raw=_read(feed/"release.json",key)
    release=version(body["release"])
    require(body["file"]==f'TraceGraph_{body["release"]}_{suffix}'
            and release>version(__version__) and body["expires"]>time.time())
    pointer=target/"staged.json"
    require(not pointer.is_symlink())
    prior=None
    if pointer.exists():
        # The previous signed manifest sets a floor even after it expires.
        old,prior=_read(pointer,key)
        require(old["file"].endswith("_"+suffix) and release>=version(old["release"]))
        if release==version(old["release"]):
            require(old["sha256"]==body["sha256"] and old["size"]==body["size"]
                    and body["expires"]>=old["expires"])
    # Include validly named orphans from a process exit between link and replace.
    # A local file may raise the floor but never authorizes a package.
    for path in target.iterdir():
        m=re.fullmatch(r"TraceGraph_([0-9.]+)_"+re.escape(suffix),path.name)
        if m:
            require(release>=version(m[1]))
    _publish(feed,target,body,reuse=True)
    require(body["expires"]>time.time())
    if prior!=raw:
        _sync(target)
        with tempfile.TemporaryDirectory(dir=target) as temp:
            pending=Path(temp)/"staged.json"
            with pending.open("xb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(pending,pointer)
            _sync(target)
    return body


def auto_stage():
    """Check a mounted, pinned feed. Publish the signed pointer last, never launch."""
    feed,target,key=(os.getenv("TRACEGRAPH_UPDATE_"+k) for k in ("FEED","STAGING","PUBLIC"))
    if not all((feed,target,key)):
        return
    feed,target=Path(feed),Path(target)
    require(all(p.is_absolute() and p.is_dir() and not p.is_symlink() for p in (feed,target))
            and not target.resolve().is_relative_to(feed.resolve())
            and not feed.resolve().is_relative_to(target.resolve()))
    suffix=_suffix()
    # An OS-released writer lock survives competing startups, not process death.
    lock=target/".update-lock.sqlite"
    require(all(not (target/(lock.name+s)).is_symlink() for s in ("","-journal","-wal","-shm")))
    with closing(sqlite3.connect(lock,timeout=5)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        return _advance(feed,target,key,suffix)
