"""Bounded durable ingestion for one topic, parser profile and case per private spool."""
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from hashlib import sha256

from . import service, store, adapters, cloud


def require(ok, reason="INVALID_STREAM"):
    if not ok:
        raise ValueError(reason)


def profile(src):
    data = json.loads(Path(src).read_bytes(), object_pairs_hook=store._strict_object)
    return cloud.plugin_spec(data)


def preview(spec, rows):
    """Parser SDK. Only field paths are interpreted, never executable plugin code."""
    spec = cloud.plugin_spec(spec)
    for i, row in enumerate(rows):
        normalized = adapters.normalize(row, "plugin", str(i), plugin=spec)
        yield dict(t=normalized[1], action=json.loads(normalized[-1])["action"],
                   identified=bool(normalized[4]), event_id=normalized[0])


class Window:
    def __init__(self, folder, topic, case, kind, *, plugin=None, late_us=5_000_000, capacity=20_000):
        require(type(capacity) is int and 1 <= capacity <= 1_000_000)
        require(type(late_us) is int and 0 <= late_us <= 7*86400_000_000)
        require(isinstance(topic,str) and re.fullmatch(r"[\w.-]{1,249}", topic))
        require(kind in adapters.KINDS and kind not in ("pcap","evtx","ecar-bro"))
        require((plugin is None) == (kind != "plugin"))
        self.spec = cloud.plugin_spec(plugin) if plugin else None
        self.home = Path(folder)
        store._case(self.home, case)
        self.case, self.kind, self.topic = case, kind, topic
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        require(not self.home.is_symlink() and not (self.home/"stream.sqlite").is_symlink())
        if os.name=="posix":
            require(not self.home.stat().st_mode & 0o077,"PRIVATE_DIRECTORY_REQUIRED")
        self.capacity,self.late = capacity,late_us
        db = self.db = sqlite3.connect(self.home/"stream.sqlite", timeout=60)
        try:
            db.executescript("""
              PRAGMA trusted_schema=OFF;
              PRAGMA synchronous=FULL;
              PRAGMA journal_mode=WAL;
              CREATE TABLE IF NOT EXISTS profile(id INTEGER PRIMARY KEY, value TEXT);
              CREATE TABLE IF NOT EXISTS messages(seq INTEGER PRIMARY KEY, part INT, off INT, digest TEXT,
                body BLOB, t INT, late INT, scope TEXT, lo INT, hi INT, sid TEXT, UNIQUE(part,off));
              CREATE INDEX IF NOT EXISTS queue ON messages(sid,t);
              CREATE INDEX IF NOT EXISTS byscope ON messages(scope,lo,seq);
              CREATE TABLE IF NOT EXISTS candidates(src INT, dst INT PRIMARY KEY, scope TEXT);
              CREATE INDEX IF NOT EXISTS bydomain ON candidates(scope);
              CREATE TABLE IF NOT EXISTS progress(part INTEGER PRIMARY KEY, last_off INT, max_t INT);
            """)
            self.identity = adapters.canonical([topic,case,kind,self.spec,late_us])
            with db:
                db.execute("INSERT OR IGNORE INTO profile VALUES(1,?)",(self.identity,))
                require(db.execute("SELECT value FROM profile WHERE id=1").fetchone()[0]==self.identity,
                        "STREAM_PROFILE_CHANGED")
        except BaseException:
            db.close()
            raise

    def close(self):
        self.db.close()

    def _edges(self,scope):
        # Update the affected actor only. Overlaps cannot imply an order.
        self.db.execute("DELETE FROM candidates WHERE scope=?", (scope,))
        pending, prev, bound = None, None, None
        def link():
            if prev is not None and pending is not None:
                self.db.execute("INSERT INTO candidates VALUES(?,?,?)",(prev,pending,scope))
        for seq,lo,hi in self.db.execute(
                "SELECT seq,lo,hi FROM messages WHERE scope=? ORDER BY lo,seq",(scope,)):
            if bound is not None and lo <= bound:
                pending=prev=None
                bound=max(hi,bound)
            else:
                link()
                prev,pending,bound=pending,seq,hi
        link()

    def push(self, messages):
        """In a single local transaction, accept a finite batch or leave the offsets untouched."""
        db = self.db
        affected, added, repeated, octets = set(),0,0,0
        with db:
            db.execute("BEGIN IMMEDIATE")
            count,bytes_pending=db.execute(
                "SELECT count(*),COALESCE(sum(length(body)),0) FROM messages WHERE sid IS NULL").fetchone()
            for i,(part,offset,raw) in enumerate(messages):
                require(i<5000 and type(part) is int and type(offset) is int and
                        0<=part<2**31 and 0<=offset<2**63 and isinstance(raw,bytes))
                require(0 < len(raw) <= 1024**2 and b"\n" not in raw and b"\r" not in raw)
                fingerprint=sha256(raw).hexdigest()
                old=db.execute("SELECT digest FROM messages WHERE part=? AND off=?",(part,offset)).fetchone()
                if old:
                    require(old[0]==fingerprint, "STREAM_CONFLICT")
                    repeated+=1
                    continue
                octets+=len(raw)
                require(count+added<self.capacity and bytes_pending+octets<=128*1024**2, "BACKPRESSURE")
                row=json.loads(raw.decode("utf-8"), object_pairs_hook=store._strict_object)
                record=adapters.normalize(row,self.kind,f"{self.topic}:{part}:{offset}",plugin=self.spec)
                require(len(record)==12)
                _,t,lo,hi,host,actor,_,_,op,*_=record
                prev=db.execute("SELECT last_off,max_t FROM progress WHERE part=?",(part,)).fetchone()
                require(not prev or offset>prev[0],"STALE_OFFSET")
                late = int(prev is not None and t < prev[1]-self.late)
                scope=None
                if actor and op!="other":
                    scope=sha256(adapters.canonical([self.kind,host,actor]).encode()).hexdigest()
                    affected.add(scope)
                db.execute("""INSERT INTO messages(part,off,digest,body,t,late,scope,lo,hi)
                              VALUES (?,?,?,?,?,?,?,?,?)""",(part,offset,fingerprint,raw,t,late,scope,lo,hi))
                db.execute("INSERT OR REPLACE INTO progress VALUES(?,?,?)",
                           (part,offset,max(t,prev[1]) if prev else t))
                added+=1
            for scope in affected:
                self._edges(scope)
        return dict(added=added,duplicates=repeated,**self.status())

    def status(self):
        watermark=self.db.execute("SELECT min(max_t) FROM progress").fetchone()[0]
        count,size,late=self.db.execute(
            "SELECT count(*),COALESCE(sum(length(body)),0),coalesce(sum(late),0) FROM messages WHERE sid IS NULL"
        ).fetchone()
        return dict(pending=count,bytes=size,late=late,watermark_us=watermark-self.late if watermark is not None else None,
                    partitions=[dict(part=p,offset=o) for p,o in self.db.execute(
                        "SELECT part,last_off FROM progress ORDER BY part")],
                    candidate_links=self.db.execute("SELECT count(*) FROM candidates").fetchone()[0],
                    paused=count>=self.capacity or size>=128*1024**2)

    def publish(self,root,*,drain=False):
        """Freeze original messages in their original byte representation, separated by LF."""
        require(not self.home.resolve().is_relative_to(Path(root).resolve()))
        db=self.db
        with db, tempfile.TemporaryDirectory(dir=self.home) as tmp:
            db.execute("BEGIN IMMEDIATE")
            bound=self.status()["watermark_us"]
            if bound is None:
                return dict(published=0)
            cap=2**63-1 if drain else bound
            src=Path(tmp)/"range"
            total=0
            with src.open("xb") as out:
                for body,digest in db.execute(
                        "SELECT body,digest FROM messages WHERE sid IS NULL AND t<=? ORDER BY t,part,off",(cap,)):
                    require(sha256(body).hexdigest()==digest,"STREAM_CONFLICT")
                    out.write(body+b"\n")
                    total+=1
            if not total:
                return dict(published=0)
            request=dict(case_id=self.case,kind=self.kind,path=src)
            if self.spec:
                request["plugin"]=self.spec
            result=service.dispatch(Path(root),"import",request)
            sid=result["snapshot_id"]
            db.execute("UPDATE messages SET body=NULL,sid=? WHERE sid IS NULL AND t<=?",(sid,cap))
            return dict(published=total,snapshot_id=sid)


def consume(queue, settings, seconds=30, *, factory=None):
    """Opt-in, TLS-only Kafka/Redpanda consumer. Commit to broker after local commit."""
    allowed={"bootstrap.servers","group.id","ssl.ca.location","ssl.certificate.location","ssl.key.location"}
    require(set(settings)<=allowed and all(isinstance(v,str) and v for v in settings.values())
            and {"bootstrap.servers","group.id","ssl.ca.location"} <= set(settings)
            and type(seconds) is int and 1<=seconds<=86400)
    if factory is None:
        from confluent_kafka import Consumer
        factory=Consumer
    consumer=factory({**settings,"enable.auto.commit":False,"enable.auto.offset.store":False,
                      "auto.offset.reset":"earliest","security.protocol":"ssl",
                      "enable.ssl.certificate.verification":True,"ssl.endpoint.identification.algorithm":"https"})
    deadline=time.monotonic()+seconds
    try:
        consumer.subscribe([queue.topic])
        while time.monotonic()<deadline:
            stat=queue.status()
            if stat["paused"]:
                break
            batch=consumer.consume(num_messages=min(128,queue.capacity-stat["pending"]), timeout=1)
            if not batch:
                continue
            require(all(not item.error() and item.topic()==queue.topic for item in batch),"BROKER_MESSAGE_ERROR")
            queue.push((item.partition(),item.offset(),item.value()) for item in batch)
            last={item.partition():item for item in batch}
            for item in last.values():
                committed=consumer.commit(message=item,asynchronous=False)
                require(all(not c.error for c in committed),"BROKER_COMMIT_FAILED")
        return queue.status()
    finally:
        consumer.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=["receive","publish","status","enqueue","preview"])
    p.add_argument("--spool",type=Path)
    p.add_argument("--case")
    p.add_argument("--topic")
    p.add_argument("--kind")
    p.add_argument("--plugin",type=Path)
    p.add_argument("--root",type=Path)
    p.add_argument("--drain",action="store_true")
    p.add_argument("--broker-config",type=Path)
    p.add_argument("--seconds",type=int,default=30)
    p.add_argument("--start-offset",type=int,default=0)
    a=p.parse_args()
    spec=profile(a.plugin) if a.plugin else None
    if a.action=="preview":
        for row in preview(spec,(json.loads(line) for line in sys.stdin)):
            print(json.dumps(row))
        return
    with closing(Window(a.spool,a.topic,a.case,a.kind,plugin=spec)) as q:
        if a.action=="receive":
            result=consume(q,json.loads(a.broker_config.read_bytes()),a.seconds)
        elif a.action=="publish":
            require(a.root is not None)
            result=q.publish(a.root,drain=a.drain)
        elif a.action=="enqueue":
            result=q.push((0,i,line.rstrip(b"\r\n")) for i,line in enumerate(sys.stdin.buffer,a.start_offset))
        else:
            result=q.status()
        print(json.dumps(result))


if __name__=="__main__":
    main()
