"""Append-only encrypted checkpoints on mounted volumes and explicit cold failover."""
import argparse
from contextlib import closing
from getpass import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from . import locker, store, service, adapters


def require(ok):
    if not ok:
        raise ValueError("INVALID_CHECKPOINT")


def _dir(path):
    path=Path(path)
    require(not path.is_symlink() and path.is_dir())
    return path.resolve()


def _sync(path):
    if os.name=="posix":
        fd=os.open(path,os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _make(src,dest):
    require(not src.is_symlink() and src.is_file())
    with src.open("rb") as source,dest.open("xb") as out:
        shutil.copyfileobj(source,out,1024*1024)
        out.flush()
        os.fsync(out.fileno())


def _validate(directory,case,receipt):
    base=_dir(directory)
    path=base/"manifest.json"
    require(not path.is_symlink() and path.stat().st_size<4096)
    raw=path.read_bytes()
    require(sha256(raw).hexdigest()==receipt)
    data=json.loads(raw)
    require(data["version"]==1 and data["case"]==case and locker.ARCHIVE.fullmatch(data["archive"])
            and set(data["files"])=={data["archive"],"policy.sqlite"})
    for name, expected in data["files"].items():
        f=base/name
        require(not f.is_symlink() and f.is_file() and store._file_hash(f)==expected)
    return data


def checkpoint(root,case,volumes):
    root=_dir(root)
    targets=[_dir(v) for v in volumes]
    require(targets and len(set(targets))==len(targets) and locker.exists(root,case))
    require(all(not d.is_relative_to(root) and not root.is_relative_to(d) for d in targets))
    first=targets[0]
    folder=locker._folder(root,case)
    with tempfile.TemporaryDirectory(dir=first) as temp:
        local=Path(temp)/"stage"
        local.mkdir(mode=0o700)
        # The writer transaction protects both the archive pointer and the old archive
        # from replacement until the second, read-only connection completes its backup.
        with locker._transaction(folder) as (_,state):
            archive=state["file"]
            require(state["case"]==case and locker.ARCHIVE.fullmatch(archive))
            _make(folder/archive,local/archive)
            require(store._file_hash(local/archive)==state["digest"])
            url=(folder/"policy.sqlite").resolve().as_uri()+"?mode=ro"
            with closing(sqlite3.connect(url,uri=True)) as src,closing(sqlite3.connect(local/"policy.sqlite")) as dst:
                src.backup(dst)
                require(dst.execute("pragma quick_check").fetchone()[0]=="ok")
        body=adapters.canonical(dict(version=1,case=case,snapshot=state["snapshot"],
            archive=archive,updated=state["updated"],files={archive:state["digest"],
            "policy.sqlite":store._file_hash(local/"policy.sqlite")})).encode()
        receipt=sha256(body).hexdigest()
        (local/"manifest.json").write_bytes(body)
        for suffix in ("manifest.json","policy.sqlite"):
            with (local/suffix).open("r+b") as f:
                os.fsync(f.fileno())
        for target in targets:
            final=target/receipt
            if not final.exists():
                if target==first:
                    _sync(local)
                    local.rename(final)
                else:
                    with tempfile.TemporaryDirectory(dir=target) as work:
                        rep=Path(work)/"replica"
                        rep.mkdir(mode=0o700)
                        for name in ("manifest.json","policy.sqlite",archive):
                            _make(first/receipt/name,rep/name)
                        _validate(rep,case,receipt)
                        _sync(rep)
                        rep.rename(final)
                _sync(target)
            _validate(final,case,receipt)
    return dict(receipt=receipt,replicas=len(targets),snapshot_id=state["snapshot"])


def recover(root,case,volumes,receipt,admin,password,*,publish=False):
    """Verify an externally pinned generation and restore to a new root only."""
    require(store.ID.fullmatch(receipt))
    root=Path(root).absolute()
    require(not root.exists() and not root.is_symlink() and root.parent.is_dir() and not root.parent.is_symlink())
    for i,volume in enumerate(volumes):
        try:
            src=_dir(volume)/receipt
            data=_validate(src,case,receipt)
        except (ValueError, OSError, TypeError, KeyError):
            continue
        with tempfile.TemporaryDirectory(dir=root.parent) as workspace:
            scratch=Path(workspace)/"recovered"
            folder=locker._folder(scratch,case)
            folder.mkdir(mode=0o700,parents=True)
            for name,expected in data["files"].items():
                _make(src/name,folder/name)
                require(store._file_hash(folder/name)==expected)
            with locker._transaction(folder) as (_,state):
                actor=locker._auth(scratch,case,state,dict(user=admin,password=password))
                require(actor["role"]=="admin" and state["snapshot"]==data["snapshot"] and
                        state["file"]==data["archive"])
                with locker._scratch() as temp:
                    base=Path(temp)
                    locker._open(base,folder,state,actor["master"],lambda:False)
                    service.dispatch(base,"attest",{"case_id":case})
            if publish:
                require(not root.exists() and not root.is_symlink())
                _sync(folder)
                scratch.rename(root)
                _sync(root.parent)
        return dict(receipt=receipt,source=i,published=publish,verified=True)
    raise ValueError("NO_VALID_REPLICA")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=["backup","drill","promote"])
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--case",required=True)
    p.add_argument("--volume",type=Path,action="append",required=True)
    p.add_argument("--receipt")
    p.add_argument("--admin")
    p.add_argument("--repeat",type=int,default=1)
    p.add_argument("--interval",type=int,default=3600)
    a=p.parse_args()
    if a.action=="backup":
        require(1<=a.repeat<=100000 and a.interval>=10)
        for i in range(a.repeat):
            if i:
                time.sleep(a.interval)
            print(json.dumps(checkpoint(a.root,a.case,a.volume)),flush=True)
    else:
        require(a.receipt and a.admin)
        print(json.dumps(recover(a.root,a.case,a.volume,a.receipt,a.admin,
                                  getpass("Member passphrase: "),publish=a.action=="promote")))


if __name__=="__main__":
    main()
