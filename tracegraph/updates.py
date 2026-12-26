"""Optional signed offline update feed. Never launches an installer."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

from . import __version__, proof

def require(ok):
    if not ok:
        raise ValueError("UNTRUSTED_RELEASE")


def version(v):
    require(isinstance(v,str) and re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}",v))
    return tuple(int(n) for n in v.split("."))


def stage(feed,target,public,current):
    from nacl.signing import VerifyKey
    path=feed/"release.json"
    require(not feed.is_symlink() and not path.is_symlink() and path.stat().st_size<=4096)
    raw=path.read_bytes()
    manifest=json.loads(raw)
    require(proof.encode(manifest)==raw)
    body=manifest["body"]
    VerifyKey(bytes.fromhex(public)).verify(proof.encode(body),bytes.fromhex(manifest["signature"]))
    require(body["format"]=="TraceGraph.release/1" and type(body["expires"]) is int
            and body["expires"]>time.time() and version(body["release"])>version(current))
    name=body["file"]
    require(re.fullmatch(r"TraceGraph_"+re.escape(body["release"])+r"_(aarch64\.dmg|amd64\.deb|x64-setup\.exe)",name))
    src=feed/name
    require(not src.is_symlink() and src.is_file() and body["size"]==src.stat().st_size<=512*1024**2)
    require(not target.is_symlink() and target.is_dir() and not (target/name).exists())
    with tempfile.TemporaryDirectory(dir=target) as temp:
        staged=Path(temp)/name
        shutil.copyfile(src,staged)
        require(proof.digest(staged)==body["sha256"])
        os.link(staged,target/name)
    return body



def auto_stage():
    """The operator pins the key independently of the removable or mounted feed."""
    feed,target,key=(os.getenv("TRACEGRAPH_UPDATE_"+k) for k in ("FEED","STAGING","PUBLIC"))
    if not all((feed,target,key)):
        return
    if not (Path(feed).is_absolute() and Path(target).is_absolute()):
        raise ValueError("UNTRUSTED_RELEASE")
    stage(Path(feed),Path(target),key,__version__)
