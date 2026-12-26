"""Pinned, incremental materialized views over ordinary TraceGraph snapshots.

One row per immutable bucket. Rebalancing changes storage representation only.
No import, inference, new relation, or mutation of the source snapshot occurs.
"""
from array import array
from collections import Counter
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import zlib

from . import graph, locker, store
from .adapters import canonical

MAX_PARTS = 65536
MAX_BLOCK = 32 * 1024 * 1024
MAX_MANIFEST = 32 * 1024 * 1024
MAX_QUERY = 160 * 1024 * 1024


def _check(value, code="VIEW_CHANGED"):
    if not value:
        raise ValueError(code)


def _hash(raw):
    return sha256(raw).hexdigest()


def _bytes(value):
    return canonical(value).encode("utf8")


@contextmanager
def _db(folder, write=False):
    home = Path(folder)
    _check(not home.is_symlink() and not home.resolve().is_relative_to(Path(__file__).resolve().parents[1]),
           "PRIVATE_VIEW_DIRECTORY_REQUIRED")
    if write:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check(home.is_dir() and (os.name != "posix" or not home.stat().st_mode & 0o077),
           "PRIVATE_VIEW_DIRECTORY_REQUIRED")
    file = home/"tiers7.sqlite"
    _check(all(not (home/(file.name+s)).is_symlink() for s in ("","-journal","-shm","-wal")))
    _check(file.is_file() or (write and not file.exists()))
    with closing(sqlite3.connect(file.resolve().as_uri()+("?mode=rwc" if write else "?mode=ro"),
                                 uri=True,timeout=30)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_BLOCK+65536)
        if write:
            db.executescript("""
                PRAGMA synchronous=FULL;
                CREATE TABLE IF NOT EXISTS blocks(id TEXT PRIMARY KEY, cold INTEGER, body BLOB);
                CREATE TABLE IF NOT EXISTS views(id TEXT PRIMARY KEY, body BLOB);
                CREATE TABLE IF NOT EXISTS tenant(key INTEGER PRIMARY KEY CHECK(key=1), label TEXT);
            """)
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db


def _load(db, pin):
    row = db.execute("SELECT body FROM views WHERE id=?", (store._token(pin),)).fetchone()
    _check(row and _hash(row[0]) == pin)
    data = json.loads(row[0])
    _check(data["format"] == "TraceGraph.tiers/1")
    return data


def _read(db, key):
    row = db.execute("SELECT cold,body FROM blocks WHERE id=?", (key,)).fetchone()
    _check(row and row[0] in (0,1))
    cold, raw = row
    if cold:
        d = zlib.decompressobj()
        try:
            raw = d.decompress(raw,MAX_BLOCK+1)
        except zlib.error:
            raise ValueError("VIEW_CHANGED") from None
        _check(d.eof and not d.unused_data and not d.unconsumed_tail)
    _check(len(raw)<=MAX_BLOCK and _hash(raw)==key)
    return cold,raw


def _changed(source, width):
    """Compare both endpoints' published projections, including edge deletions.

    The source event owns each outgoing edge. A late observation can dirty
    an older source bucket even if all its own event rows stayed unchanged.
    """
    changed = set()
    for x,y in (("main","prior"),("prior","main")):
        for query in (
            f"""SELECT e.t FROM {x}.events e LEFT JOIN {y}.events p ON p.id=e.id
                WHERE p.id IS NULL OR e.t<>p.t OR e.lo<>p.lo OR e.hi<>p.hi OR e.op<>p.op""",
            f"""SELECT e.t FROM {x}.edges a JOIN {x}.events e ON e.id=a.src
                WHERE NOT EXISTS(SELECT 1 FROM {y}.edges b
                    WHERE b.src=a.src AND b.dst=a.dst AND b.kind=a.kind AND b.rule=a.rule)"""
        ):
            for (t,) in source.execute(query):
                changed.add(t//width)
                _check(len(changed)<=MAX_PARTS,"VIEW_BUCKET_BUDGET")
    return changed


def _part(source, bucket, width):
    times = bucket*width,(bucket+1)*width
    ops, kinds = Counter(),Counter()
    rows, weight = [],0
    # Include uncertain intervals for conservative query-time filtering.
    for identifier,t,lo,hi,op in source.execute("""SELECT id,t,lo,hi,op FROM events
               WHERE t>=? AND t<? ORDER BY t,id""", times):
        ops[op] += 1
        edges = []
        for dst,kind,rule in source.execute(
                "SELECT dst,kind,rule FROM edges WHERE src=? ORDER BY dst,kind",(identifier,)):
            _check(graph.RULES.get(kind)==rule, "UNKNOWN_EDGE")
            kinds[kind] += 1
            weight += 100
            _check(weight<=MAX_BLOCK,"VIEW_REDUCE_BUCKET_WIDTH")
            edges.append((_hash(dst.encode()),kind))
        rows.append((_hash(identifier.encode()),t,lo,hi,op,edges))
        weight += 180
        _check(weight<=MAX_BLOCK,"VIEW_REDUCE_BUCKET_WIDTH")
    if not rows:
        return None,None
    raw = _bytes(rows)
    _check(len(raw)<=MAX_BLOCK,"VIEW_REDUCE_BUCKET_WIDTH")
    return dict(bucket=bucket, key=_hash(raw), size=len(raw), operations=dict(ops),
                edges=dict(kinds), nodes=len(rows)),raw


def build(root, case, folder, *, sid=None, parent=None, width=3600_000_000):
    """Return an external pin. Keep it separately from the mutable storage."""
    _check(type(width) is int and 1 <= width <= 31*86400_000_000, "INVALID_BUCKET_WIDTH")
    root,folder=Path(root),Path(folder)
    _check(not folder.resolve().is_relative_to(root.resolve()) and
           not root.resolve().is_relative_to(folder.resolve()),"PRIVATE_VIEW_DIRECTORY_REQUIRED")
    _check(not root.is_symlink() and not locker.exists(root,case),"ORDINARY_SNAPSHOT_REQUIRED")
    sid = store.current(root,case) if sid is None else store._token(sid)
    label = _hash(_bytes([str(root.resolve()),case]))
    store.verify_index(root,case,sid)
    info = store.manifest(root,case,sid)
    _check(info["rules"]==graph.RULESET,"UNKNOWN_RULESET")
    with _db(folder,write=True) as db, closing(store.open_snapshot(root,case,sid)) as source:
        db.execute("INSERT OR IGNORE INTO tenant VALUES(1,?)",(label,))
        _check(db.execute("SELECT label FROM tenant WHERE key=1").fetchone()[0]==label,
               "DIFFERENT_VIEW_SCOPE")
        parts = {}
        if parent is None:
            dirty = set()
            for (t,) in source.execute("SELECT t FROM events ORDER BY t"):
                dirty.add(t//width)
                _check(len(dirty)<=MAX_PARTS,"VIEW_BUCKET_BUDGET")
        else:
            base = _load(db,parent)
            _check((base["scope"],base["width"],base["parser"],base["rules"]) ==
                   (label,width,info["parser"],info["rules"]),"INCOMPATIBLE_PARENT")
            before = base["snapshot"]
            store.verify_index(root,case,before)
            _check(base["index"] == store.manifest(root,case,before)["index_sha256"])
            old = store._snapshot(root,case,before)/"index.sqlite"
            source.execute("ATTACH DATABASE ? AS prior",(old.resolve().as_uri()+"?mode=ro&immutable=1",))
            dirty = _changed(source,width)
            for part in base["parts"]:
                if part["bucket"] not in dirty:
                    _read(db,part["key"])
                    parts[part["bucket"]] = part
        reused = len(parts)
        for bucket in sorted(dirty):
            part,raw = _part(source,bucket,width)
            if part:
                if db.execute("SELECT 1 FROM blocks WHERE id=?", (part["key"],)).fetchone():
                    _read(db,part["key"])
                else:
                    db.execute("INSERT INTO blocks VALUES(?,0,?)",(part["key"],raw))
                parts[bucket] = part
        _check(len(parts)<=MAX_PARTS,"VIEW_BUCKET_BUDGET")
        nodes = sum(p["nodes"] for p in parts.values())
        _check(nodes==info["counts"]["events"])
        data = dict(format="TraceGraph.tiers/1",scope=label,snapshot=sid,index=info["index_sha256"],
                    width=width,parser=info["parser"],rules=info["rules"],nodes=nodes,
                    parts=[parts[k] for k in sorted(parts)])
        body = _bytes(data)
        _check(len(body)<=MAX_MANIFEST,"VIEW_MANIFEST_BUDGET")
        pin = _hash(body)
        db.execute("INSERT OR IGNORE INTO views VALUES(?,?)",(pin,body))
        _load(db,pin)
        store.verify_index(root,case,sid)
        if parent is not None:
            store.verify_index(root,case,before)
    return dict(pin=pin,snapshot=sid,nodes=nodes,parts=len(parts),reused=reused,
                rebuilt=len(parts)-reused,changed_or_removed=len(dirty))


def tier(folder,pin,*,cutoff):
    """Repack complete old blocks only. Shared blocks remain usable under every pin."""
    _check(type(cutoff) is int and -(2**63)<=cutoff<2**63, "INVALID_CUTOFF")
    moved = stored = original = hot = cold = 0
    with _db(folder,write=True) as db:
        data = _load(db,pin)
        for part in data["parts"]:
            previous,raw = _read(db,part["key"])
            target = int((part["bucket"]+1)*data["width"] <= cutoff)
            if previous != target:
                value=zlib.compress(raw,level=6) if target else raw
                db.execute("UPDATE blocks SET cold=?,body=? WHERE id=?",(target,value,part["key"]))
                moved+=1
            stored += db.execute("SELECT length(body) FROM blocks WHERE id=?",(part["key"],)).fetchone()[0]
            original+=len(raw)
            hot+=1-target
            cold+=target
    return dict(pin=pin,moved=moved,hot=hot,cold=cold,logical_bytes=original,stored_bytes=stored)


def summary(folder, pin, *, start=None, end=None, verify=False):
    """Whole-bucket counts from the pinned manifest. Outgoing edges may cross the range."""
    ops,kinds=Counter(),Counter()
    count = 0
    with _db(folder) as db:
        view = _load(db,pin)
        for bound in (start,end):
            _check(bound is None or (type(bound) is int and bound%view["width"]==0),
                   "UNALIGNED_WINDOW")
        _check(start is None or end is None or start < end, "INVALID_WINDOW")
        for part in view["parts"]:
            t = part["bucket"]*view["width"]
            if (start is None or t>=start) and (end is None or t<end):
                if verify:
                    _read(db,part["key"])
                count+=1
                ops.update(part["operations"])
                kinds.update(part["edges"])
    return dict(pin=pin,snapshot=view["snapshot"],width=view["width"],parts=count,
                nodes=sum(ops.values()),operations=dict(ops),outgoing=dict(kinds),
                checked_blocks=bool(verify))


def topology(folder, pin, *, start, end, strict=True, backward=False):
    """Induced subgraph. Intervals touching the right boundary are excluded."""
    _check(type(start) is type(end) is int and -(2**63)<=start<end<2**63
           and type(strict) is type(backward) is bool,"INVALID_WINDOW")
    rows, ids, cost = [],{},0
    with _db(folder) as db:
        view=_load(db,pin)
        width=view["width"]
        for part in view["parts"]:
            if not start//width<=part["bucket"]<=(end-1)//width:
                continue
            cost+=part["size"]
            _check(cost<=MAX_QUERY,"VIEW_REDUCE_QUERY_WINDOW")
            for ident,_,lo,hi,_,edges in json.loads(_read(db,part["key"])[1]):
                if start<=lo and hi<end:
                    ids[ident]=len(rows)
                    rows.append(edges)
    _check(len(ids)==len(rows),"DUPLICATE_NODE")
    graph_rows = [[] for _ in rows]
    for src,edges in enumerate(rows):
        for key,kind in edges:
            if key in ids and (not strict or kind!="actor"):
                dst=ids[key]
                if backward:
                    graph_rows[dst].append(src)
                else:
                    graph_rows[src].append(dst)
    off,targets = array("I",[0]),array("I")
    for row in graph_rows:
        targets.extend(row)
        off.append(len(targets))
    return off,targets
