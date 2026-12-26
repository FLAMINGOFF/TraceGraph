"""Offline signed hold log. Keep the head in an independent retention system."""
from __future__ import annotations
import argparse
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time
from . import locker, store
from .adapters import canonical

EMPTY="0"*64


def require(value):
    if not value:
        raise ValueError("RETENTION_CHECK_FAILED")


@contextmanager
def _log(root,case):
    store._case(root,case)
    folder=Path(root)/".retention"
    require(not folder.is_symlink())
    folder.mkdir(mode=0o700,exist_ok=True)
    file=folder/(case.casefold()+".sqlite")
    require(not file.is_symlink() and (not file.exists() or file.is_file()))
    with closing(sqlite3.connect(file,timeout=4)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='entries'").fetchone():
            require(not db.execute("SELECT 1 FROM sqlite_master").fetchone())
            db.execute("CREATE TABLE entries (seq INTEGER PRIMARY KEY, entry TEXT NOT NULL)")
            for action in ("DELETE","UPDATE"):
                db.execute(f"""CREATE TRIGGER reject_{action} BEFORE {action} ON entries
                                BEGIN SELECT RAISE(ABORT,'append only'); END""")
        state=dict(head=EMPTY,seq=0,active=False,owner=None,until=0)
        for seq,entry in db.execute("SELECT seq,entry FROM entries ORDER BY seq"):
            data=json.loads(entry,object_pairs_hook=store._strict_object)
            msg=data["body"]
            require(entry==canonical(data) and seq==state["seq"]+1==msg["seq"] and
                    msg["case"]==case.casefold() and msg["format"]=="TraceGraph.hold/1" and
                    msg["previous"]==state["head"] and msg["action"]==("release" if state["active"] else "hold")
                    and msg["until"]>=state["until"] and (not state["owner"] or msg["owner"]==state["owner"]))
            from nacl.signing import VerifyKey
            VerifyKey(bytes.fromhex(msg["owner"])).verify(canonical(msg).encode(),bytes.fromhex(data["signature"]))
            state=dict(head=sha256(entry.encode()).hexdigest(),seq=seq,active=msg["action"]=="hold",
                       owner=msg["owner"],until=msg["until"])
        yield db,state
        db.commit()


@contextmanager
def deletion(root,case):
    with _log(root,case) as (_,state):
        if state["active"] or state["until"]>time.time():
            raise ValueError("CASE_ON_HOLD")
        yield


def change(root,case,action,*,key=None,previous=None,until=0,owner=None):
    with _log(root,case) as (db,state):
        if owner is not None:
            require(state["owner"]==owner)
        if previous is not None:
            require(previous==state["head"])
        if action=="status":
            return state
        from . import privacy
        require(previous==state["head"] and action==("release" if state["active"] else "hold"))
        if not locker.exists(root,case):
            store.current(root,case)
        signer=privacy._key(key,"owner")
        public=bytes(signer.verify_key).hex()
        require((not state["owner"] or state["owner"]==public) and type(until) is int and 0<=until<=253402300799)
        body=dict(format="TraceGraph.hold/1",case=case.casefold(),owner=public,seq=state["seq"]+1,
                  previous=previous,action=action,at=int(time.time()),until=max(until,state["until"]))
        entry=canonical(dict(body=body,signature=signer.sign(canonical(body).encode()).signature.hex()))
        db.execute("INSERT INTO entries VALUES (?,?)",(body["seq"],entry))
        return dict(head=sha256(entry.encode()).hexdigest(),seq=body["seq"],active=action=="hold",
                    owner=public,until=body["until"])


def lock_receipt(client,bucket,head,expiry):
    """Optional operator-provided object store. No case material or names leave the host."""
    import base64
    from datetime import datetime,timezone
    require(store.ID.fullmatch(head) and head!=EMPTY and expiry>datetime.now(timezone.utc))
    data=bytes.fromhex(head)
    checksum=base64.b64encode(sha256(data).digest()).decode()
    key="receipts/"+head
    put=client.put_object(Bucket=bucket,Key=key,Body=data,ChecksumSHA256=checksum,
                          ObjectLockMode="COMPLIANCE",ObjectLockRetainUntilDate=expiry,IfNoneMatch="*")
    version=put["VersionId"]
    require(version and version!="null")
    info=client.head_object(Bucket=bucket,Key=key,VersionId=version,ChecksumMode="ENABLED")
    require(info["ObjectLockMode"]=="COMPLIANCE" and info["ObjectLockRetainUntilDate"]>=expiry
            and info["ChecksumSHA256"]==checksum and info["ContentLength"]==32)
    return dict(version=version,head=head,expires=expiry.isoformat())


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("case")
    p.add_argument("action",choices=("hold","status","release"))
    p.add_argument("--previous")
    p.add_argument("--key",type=Path)
    p.add_argument("--owner")
    p.add_argument("--until",type=int,default=0)
    args=p.parse_args()
    if args.action!="status" and not (args.key and args.previous):
        p.error("a signing key and a trusted previous head are required")
    print(canonical(change(**vars(args))))


if __name__=="__main__":
    main()
