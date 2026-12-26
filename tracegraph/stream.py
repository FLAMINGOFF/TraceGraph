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
from .stream_delta import Projection

BYTE_CAP = 128 * 1024**2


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


def read_status(db, capacity, late_us):
    """Run under a single read transaction so counters and offsets agree."""
    require(type(capacity) is int and 1 <= capacity <= 1_000_000)
    require(type(late_us) is int and 0 <= late_us <= 7*86400_000_000)
    watermark=db.execute("SELECT min(max_t) FROM progress").fetchone()[0]
    (count,size,late,received,published,duplicates,late_total,revised,shifted,dispatches,stage_us,
     last_count,publish_us,last_batch,resumed)=db.execute(
         """SELECT pending,octets,late,received,published,duplicated,late_total,revised,shifted,
            dispatches,last_push,last_count,last_publish,last_batch,repairs FROM metrics WHERE id=1"""
    ).fetchone()
    require(0<=published<=received and received-published==count and 0<=late<=count
            and 0<=size<=BYTE_CAP,"STREAM_LEDGER_CHANGED")
    return dict(pending=count,bytes=size,late=late,watermark_us=watermark-late_us if watermark is not None else None,
                partitions=[dict(part=p,offset=o) for p,o in db.execute(
                    "SELECT part,last_off FROM progress ORDER BY part")],
                candidate_links=db.execute("SELECT count(*) FROM candidates").fetchone()[0],
                paused=count>=capacity or size>=BYTE_CAP, capacity=capacity,
                pressure=max(size/BYTE_CAP,count/capacity), received=received,published=published,
                duplicates_total=duplicates,late_total=late_total,reindexed_scopes=revised,
                overlap_retractions=shifted,dispatches=dispatches,resumed=resumed,
                last_stage_us=stage_us,last_stage_size=last_count,
                last_publish_us=publish_us,last_publish_size=last_batch,
                in_flight=bool(db.execute("SELECT 1 FROM delivery WHERE id=1").fetchone()))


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
              PRAGMA cache_size=-16384;
              PRAGMA journal_mode=WAL;
              CREATE TABLE IF NOT EXISTS profile(id INTEGER PRIMARY KEY, value TEXT);
              CREATE TABLE IF NOT EXISTS messages(seq INTEGER PRIMARY KEY, part INT, off INT, digest TEXT,
                body BLOB, t INT, late INT, scope TEXT, lo INT, hi INT, sid TEXT, UNIQUE(part,off));
              CREATE INDEX IF NOT EXISTS queue ON messages(sid,t);
              CREATE INDEX IF NOT EXISTS byscope ON messages(scope,lo,seq);
              CREATE TABLE IF NOT EXISTS candidates(src INT, dst INT PRIMARY KEY, scope TEXT);
              CREATE INDEX IF NOT EXISTS bydomain ON candidates(scope);
              CREATE TABLE IF NOT EXISTS tail(scope TEXT PRIMARY KEY, last_lo INT, prev INT,
                pending INT, upper INT) WITHOUT ROWID;
              CREATE TABLE IF NOT EXISTS delivery(id INTEGER PRIMARY KEY, ceiling INT NOT NULL,
                cutoff INT NOT NULL, root TEXT NOT NULL, fingerprint TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS metrics(id INTEGER PRIMARY KEY, received INT, published INT,
                duplicated INT, late_total INT, revised INT, shifted INT, dispatches INT,
                last_push INT, last_count INT, last_publish INT, last_batch INT, repairs INT,
                pending INT, octets INT, late INT);
              CREATE TABLE IF NOT EXISTS progress(part INTEGER PRIMARY KEY, last_off INT, max_t INT);
            """)
            self.identity = adapters.canonical([topic,case,kind,self.spec,late_us])
            with db:
                db.execute("INSERT OR IGNORE INTO profile VALUES(1,?)",(self.identity,))
                if not db.execute("SELECT 1 FROM metrics WHERE id=1").fetchone():
                    db.execute("""INSERT INTO metrics SELECT 1,count(*),count(sid),0,coalesce(sum(late),0),
                        0,0,0,0,0,0,0,0,count(*)-count(sid),coalesce(sum(length(body)),0),
                        coalesce(sum(CASE WHEN sid IS NULL THEN late ELSE 0 END),0) FROM messages""")

                require(db.execute("SELECT value FROM profile WHERE id=1").fetchone()[0]==self.identity,
                        "STREAM_PROFILE_CHANGED")
        except BaseException:
            db.close()
            raise

    def close(self):
        self.db.close()

    def _edges(self, scope, rows, fresh=False):
        """Extend the live tail, retract edges on overlap, rebuild only for an out-of-order scope."""
        db = self.db
        old = None if fresh else db.execute("SELECT last_lo,prev,pending,upper FROM tail WHERE scope=?", (scope,)).fetchone()
        rows.sort(key=lambda x:(x[1],x[0]))
        repair = old and rows[0][1] < old[0]
        if fresh:
            prev = pending = upper = None
        elif old is None or repair:
            # A missing tail is normal on a legacy spool. Recreate just this actor.
            db.execute("DELETE FROM candidates WHERE scope=?", (scope,))
            rows = db.execute("SELECT seq,lo,hi FROM messages WHERE scope=? ORDER BY lo,seq", (scope,))
            prev = pending = upper = None
        else:
            _, prev, pending, upper = old
        links = []
        invalidated = 0
        for seq,lo,hi in rows:
            if upper is not None and lo <= upper:
                if pending is not None:
                    if links and links[-1][1] == pending:
                        links.pop()
                    else:
                        invalidated += db.execute("DELETE FROM candidates WHERE dst=?", (pending,)).rowcount
                pending = prev = None
                upper = max(hi, upper)
            else:
                prev, pending, upper = pending, seq, hi
                if prev is not None:
                    links.append((prev,pending,scope))
                    # Repairs may stream the entire history of a busy actor.
                    # The newest edge can still be invalidated by the next row.
                    if len(links) == 4096:
                        db.executemany("INSERT INTO candidates VALUES(?,?,?)", links)
                        links.clear()
        db.executemany("INSERT INTO candidates VALUES(?,?,?)", links)
        db.execute("INSERT OR REPLACE INTO tail VALUES(?,?,?,?,?)", (scope,lo,prev,pending,upper))
        return int(bool(repair)), invalidated

    def push(self, messages):
        """In a single local transaction accept a finite batch or leave the offsets untouched."""
        db = self.db
        start = time.perf_counter_ns()
        affected, progress, domains = {}, {}, {}
        added = repeated = octets = overdue = repairs = invalidated = 0
        with db:
            db.execute("BEGIN IMMEDIATE")
            count,bytes_pending = db.execute("SELECT pending,octets FROM metrics WHERE id=1").fetchone()
            # Rows are immutable once accepted, including the published offset ledger.
            # The write transaction serializes sequence allocation across windows.
            previous = db.execute("SELECT coalesce(max(seq),0) FROM messages").fetchone()[0]
            batch, fingerprints = [], {}
            decoder = json.JSONDecoder(object_pairs_hook=store._strict_object)
            for i,(part,offset,raw) in enumerate(messages):
                require(i<5000 and type(part) is int and type(offset) is int and
                        0<=part<2**31 and 0<=offset<2**63 and isinstance(raw,bytes))
                require(0 < len(raw) <= 1024**2 and b"\n" not in raw and b"\r" not in raw)
                fingerprint=sha256(raw).hexdigest()
                if part not in progress:
                    progress[part]=db.execute("SELECT last_off,max_t FROM progress WHERE part=?", (part,)).fetchone()
                prev=progress[part]
                if prev is not None and offset <= prev[0]:
                    old = fingerprints.get((part,offset))
                    if old is None:
                        old=db.execute("SELECT digest FROM messages WHERE part=? AND off=?",(part,offset)).fetchone()
                    require(old, "STALE_OFFSET")
                    require(old[0]==fingerprint, "STREAM_CONFLICT")
                    repeated+=1
                    continue
                octets+=len(raw)
                require(count+added<self.capacity and bytes_pending+octets<=BYTE_CAP, "BACKPRESSURE")
                row=decoder.decode(raw.decode("utf-8"))
                record=adapters.normalize(row,self.kind,f"{self.topic}:{part}:{offset}",plugin=self.spec)
                require(len(record)==12)
                _,t,lo,hi,host,actor,_,_,op,*_=record
                late = int(prev is not None and t < prev[1]-self.late)
                overdue += late
                scope=None
                if actor and op!="other":
                    key = (host, actor)
                    if key not in domains:
                        domains[key]=sha256(adapters.canonical([self.kind,host,actor]).encode()).hexdigest()
                    scope=domains[key]
                seq = previous + added + 1
                fingerprints[part,offset] = (fingerprint,)
                batch.append((seq,part,offset,fingerprint,raw,t,late,scope,lo,hi))
                if scope is not None:
                    affected.setdefault(scope,[]).append((seq,lo,hi))
                progress[part]=(offset,max(t,prev[1]) if prev else t)
                added+=1
            db.executemany("""INSERT INTO messages(seq,part,off,digest,body,t,late,scope,lo,hi)
                              VALUES (?,?,?,?,?,?,?,?,?,?)""", batch)
            db.executemany("INSERT OR REPLACE INTO progress VALUES(?,?,?)",
                           ((part,*state) for part,state in progress.items()))
            for scope,rows in affected.items():
                rebuilt,lost = self._edges(scope,rows,fresh=previous==0)
                repairs+=rebuilt
                invalidated+=lost
            db.execute("""UPDATE metrics SET received=received+?,duplicated=duplicated+?,
                  late_total=late_total+?,revised=revised+?,shifted=shifted+?,last_push=?,
                  last_count=?,pending=pending+?,octets=octets+?,late=late+? WHERE id=1""",
                  (added,repeated,overdue,repairs,invalidated,(time.perf_counter_ns()-start)//1000,
                   added,added,octets,overdue))
        return dict(added=added,duplicates=repeated,**self.status())

    def status(self):
        if self.db.in_transaction:
            return read_status(self.db,self.capacity,self.late)
        with self.db:
            self.db.execute("BEGIN")
            return read_status(self.db,self.capacity,self.late)

    def _range(self, ceiling, cap, out=None):
        fingerprint = sha256()
        total = size = late = 0
        for body,digest,delayed in self.db.execute("""SELECT body,digest,late FROM messages
             WHERE sid IS NULL AND seq<=? AND t<=? ORDER BY t,part,off""", (ceiling,cap)):
            require(sha256(body).hexdigest()==digest,"STREAM_CONFLICT")
            total+=1
            size+=len(body)
            late+=delayed
            fingerprint.update(body)
            fingerprint.update(b"\n")
            if out is not None:
                out.write(body)
                out.write(b"\n")
        return total,size,late,fingerprint.hexdigest()

    def publish(self,root,*,drain=False):
        """Reserve the exact batch before dispatch. A retry never absorbs newer rows."""
        root=Path(root)
        require(not self.home.resolve().is_relative_to(root.resolve())
                and not root.resolve().is_relative_to(self.home.resolve()))
        store._case(root, self.case)
        require(not root.is_symlink() and (not root.exists() or root.is_dir()))
        require(self.case.lower()!=service.demo.CASE.lower(),"DEMO_READ_ONLY")
        token=sha256(os.fsencode(root.resolve())).hexdigest()
        db=self.db
        start=time.perf_counter_ns()
        with db:
            db.execute("BEGIN IMMEDIATE")
            prior=db.execute("SELECT ceiling,cutoff,root,fingerprint FROM delivery WHERE id=1").fetchone()
            if prior:
                require(prior[2]==token,"STREAM_DESTINATION_CHANGED")
                ceiling,cap,_,expected=prior
            else:
                bound=self.status()["watermark_us"]
                if bound is None or (not drain and bound < -(2**63)):
                    return dict(published=0)
                cap=2**63-1 if drain else bound
                ceiling=db.execute("SELECT max(seq) FROM messages").fetchone()[0]
                total,_,_,expected=self._range(ceiling,cap)
                if not total:
                    return dict(published=0)
                db.execute("INSERT INTO delivery VALUES(1,?,?,?,?)",(ceiling,cap,token,expected))
        with db, tempfile.TemporaryDirectory(dir=self.home) as tmp:
            db.execute("BEGIN IMMEDIATE")
            require(db.execute("SELECT ceiling,cutoff,root,fingerprint FROM delivery WHERE id=1").fetchone()
                    == (ceiling,cap,token,expected),"STREAM_ADVANCED")
            src=Path(tmp)/"range"
            with src.open("xb") as out:
                total,size,late,actual=self._range(ceiling,cap,out)
            require(total and actual==expected,"STREAM_CONFLICT")
            builder=Projection(root,self.case)
            request=dict(case_id=self.case,kind=self.kind,path=src,_stream_builder=builder)
            if self.spec:
                request["plugin"]=self.spec
            result=service.dispatch(root,"import",request)
            sid=result["snapshot_id"]
            changed=db.execute("""UPDATE messages SET body=NULL,sid=?
                    WHERE sid IS NULL AND seq<=? AND t<=?""",(sid,ceiling,cap)).rowcount
            require(changed==total,"STREAM_CONFLICT")
            db.execute("""UPDATE metrics SET published=published+?,pending=pending-?,octets=octets-?,
                    late=late-?, dispatches=dispatches+1, last_publish=?, last_batch=?,repairs=repairs+?
                    WHERE id=1""",(total,total,size,late,(time.perf_counter_ns()-start)//1000,total,int(bool(prior))))
            db.execute("DELETE FROM delivery WHERE id=1")
            return dict(published=total,snapshot_id=sid,resumed=bool(prior),projection=builder.stats)

def consume(queue, settings, seconds=30, *, factory=None):
    """Consume in bounded batches. Only the durable prefix is acknowledged."""
    allowed={"bootstrap.servers","group.id","ssl.ca.location","ssl.certificate.location","ssl.key.location"}
    require(set(settings)<=allowed and all(isinstance(v,str) and v for v in settings.values())
            and {"bootstrap.servers","group.id","ssl.ca.location"} <= set(settings)
            and type(seconds) is int and 1<=seconds<=86400)
    real = factory is None
    if real:
        from confluent_kafka import Consumer, TopicPartition
        factory=Consumer
    consumer=factory({**settings,"enable.auto.commit":False,"enable.auto.offset.store":False,
                      "auto.offset.reset":"earliest","security.protocol":"ssl",
                      "enable.ssl.certificate.verification":True,"ssl.endpoint.identification.algorithm":"https",
                      "fetch.wait.max.ms":50,"queued.max.messages.kbytes":65536})
    deadline=time.monotonic()+seconds
    target=4096
    rounds=0
    # Estimate useful fetch size, then validate exact byte counts before staging.
    avg=256
    reason="deadline"
    try:
        consumer.subscribe([queue.topic])
        while time.monotonic()<deadline:
            stat=queue.status()
            if stat["paused"]:
                reason="queue_full"
                break
            available=BYTE_CAP-stat["bytes"]
            take=min(target,queue.capacity-stat["pending"],max(1,available//avg))
            batch=consumer.consume(num_messages=take, timeout=min(.05,max(.001,deadline-time.monotonic())))
            if not batch:
                continue
            size=0
            rows=[]
            last={}
            for item in batch:
                require(not item.error() and item.topic()==queue.topic,"BROKER_MESSAGE_ERROR")
                raw=item.value()
                require(isinstance(raw,bytes) and 0<len(raw)<=1024**2,"BROKER_MESSAGE_ERROR")
                if size+len(raw)>available:
                    break
                size+=len(raw)
                part,offset=item.partition(),item.offset()
                if part in last:
                    require(offset>last[part].offset(),"BROKER_OUT_OF_ORDER")
                rows.append((part,offset,raw))
                last[part]=item
            if rows:
                start=time.monotonic()
                queue.push(rows)
                if real:
                    offsets=[TopicPartition(queue.topic,p,m.offset()+1) for p,m in last.items()]
                    committed=consumer.commit(offsets=offsets,asynchronous=False)
                    require(len(committed)==len(last) and all(not item.error for item in committed)
                            and {(v.topic,v.partition,v.offset) for v in committed}==
                            {(queue.topic,p,m.offset()+1) for p,m in last.items()},"BROKER_COMMIT_FAILED")
                else:
                    # Driver-independent injection point for offline transport tests.
                    for item in last.values():
                        committed=consumer.commit(message=item,asynchronous=False)
                        require(all(not c.error for c in committed),"BROKER_COMMIT_FAILED")
                rounds+=1
                avg=max(1,size//len(rows))
                elapsed=time.monotonic()-start
                if elapsed>.25 or stat["pressure"]>=.95:
                    target=max(128,target//2)
                elif len(rows)==take and elapsed<.12:
                    target=min(4096,target*2)
            if len(rows)<len(batch):
                reason="byte_limit"
                break
        result=queue.status()
        result.update(fetch_target=target,commit_batches=rounds,stop_reason=reason)
        if reason=="byte_limit":
            result["paused"]=True
        return result
    finally:
        consumer.close()


def pump(queue, root, settings, *, seconds=30, interval=5, factory=None):
    """Resume deliveries and alternate bounded receive and watermark publications.

    Start a new consumer each window so a non-durable fetched suffix is always
    redelivered. Do not hold a live broker session across a long graph build.
    """
    require(type(seconds) is int and 1<=seconds<=86400 and type(interval) is int and 1<=interval<=3600)
    deadline=time.monotonic()+seconds
    last=None
    windows=batches=0
    reason="deadline"

    def publish():
        nonlocal last
        if not queue.status()["pending"]:
            return False
        result=queue.publish(root)
        if result["published"]:
            last=result
            return True
        return False

    if queue.status()["in_flight"]:
        publish()
    while time.monotonic()<deadline:
        if queue.status()["paused"] and not publish():
            reason="watermark_blocked"
            break
        span=min(interval,max(1,int(deadline-time.monotonic()+.999)))
        received=consume(queue,settings,span,factory=factory)
        windows+=1
        batches+=received["commit_batches"]
        progressed=publish()
        if received["paused"] and not progressed:
            reason="watermark_blocked"
            break
    return dict(queue.status(), windows=windows, commit_batches=batches,
                stop_reason=reason, last_delivery=last)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=["run","receive","publish","status","enqueue","preview"])
    p.add_argument("--spool",type=Path)
    p.add_argument("--case")
    p.add_argument("--topic")
    p.add_argument("--kind")
    p.add_argument("--plugin",type=Path)
    p.add_argument("--root",type=Path)
    p.add_argument("--drain",action="store_true")
    p.add_argument("--broker-config",type=Path)
    p.add_argument("--seconds",type=int,default=30)
    p.add_argument("--interval",type=int,default=5)
    p.add_argument("--capacity",type=int,default=20_000)
    p.add_argument("--late-us",type=int,default=5_000_000)
    p.add_argument("--start-offset",type=int,default=0)
    a=p.parse_args()
    spec=profile(a.plugin) if a.plugin else None
    if a.action=="preview":
        for row in preview(spec,(json.loads(line) for line in sys.stdin)):
            print(json.dumps(row))
        return
    with closing(Window(a.spool,a.topic,a.case,a.kind,plugin=spec,
                        capacity=a.capacity, late_us=a.late_us)) as q:
        if a.action in ("receive","run"):
            settings=json.loads(a.broker_config.read_bytes(),object_pairs_hook=store._strict_object)
            if a.action=="run":
                require(a.root is not None)
                result=pump(q,a.root,settings,seconds=a.seconds,interval=a.interval)
            else:
                result=consume(q,settings,a.seconds)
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
