"""Local case history and read-only comparison. No cross-case edges are written."""
from __future__ import annotations

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import time

from . import demo, graph, store
from .adapters import canonical

LOCKS = [threading.RLock() for _ in range(64)]


@contextmanager
def access(*cases):
    """Serialize same-case lifecycle actions; ordered locks avoid A/B compare deadlock."""
    locks = sorted({hash(str(c).casefold()) % len(LOCKS) for c in cases if c})
    for i in locks:
        LOCKS[i].acquire()
    try:
        yield
    finally:
        for i in reversed(locks):
            LOCKS[i].release()


def _hash(value):
    return sha256(canonical(value).encode()).hexdigest()


def _audit(root, case):
    path = store._case(root, case) / "audit.sqlite"
    if path.is_symlink():
        raise ValueError("INVALID_CASE")
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("""CREATE TABLE IF NOT EXISTS log (seq INTEGER PRIMARY KEY, at INTEGER, action TEXT,
               snapshot_id TEXT, run_id TEXT, detail TEXT, previous TEXT, digest TEXT)""")
    return db


def record(root, case, action, snapshot, run_id=None, detail="", *, user=None, recorded_at=None):
    """Only references and action codes. Never persist searches, prompts or passwords."""
    if user:
        detail = canonical(dict(operator=user, value=detail))
    with closing(_audit(root, case)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT seq,digest FROM log ORDER BY seq DESC LIMIT 1").fetchone()
        seq, previous = prior if prior else (0, "0"*64)
        row = dict(seq=seq+1, at=time.time_ns()//10**6 if recorded_at is None else recorded_at, action=action, snapshot_id=snapshot,
                   run_id=run_id, detail=detail, previous=previous)
        db.execute("INSERT INTO log VALUES (?,?,?,?,?,?,?,?)", (*row.values(), _hash(row)))


def audit(root, case):
    previous, verified = "0"*64, True
    with closing(_audit(root, case)) as db:
        entries = []
        for pos, item in enumerate(db.execute("SELECT * FROM log ORDER BY seq"), 1):
            row = dict(item)
            digest = row.pop('digest')
            if row['seq'] != pos or previous != row['previous'] or digest != _hash(row):
                verified = False
            previous = digest
            entries.append(dict(**row, digest=digest))
    return dict(verified=verified, entries=entries[::-1], head=previous)


def history(root, case):
    base = store._case(root, case)
    head = store.current(root, case)
    snapshots, runs = [], []
    for folder in (base/'snapshots').iterdir():
        if not store.ID.fullmatch(folder.name):
            continue
        info = store.manifest(root, case, folder.name)
        snapshots.append(dict(snapshot_id=folder.name, count=info['counts']['events'],
                              created=folder.stat().st_mtime_ns//10**6, current=head == folder.name,
                              source_count=len(info['sources']), parser=info['parser']))
    if (base/'runs').is_symlink():
        raise ValueError("INVALID_CASE")
    for path in (base/'runs').glob('*.json'):
        if not store.ID.fullmatch(path.stem) or path.is_symlink():
            raise ValueError('INVALID_RUN')
        r = json.loads(path.read_bytes())
        if _hash(r) != path.stem or r['case_id'] != case:
            raise ValueError('SNAPSHOT_CHANGED')
        q = dict(strict=False, direction='backward', max_hops=6, max_events=300, max_edges=600)
        q.update(r['query'])
        runs.append(dict(**q, run_id=path.stem, snapshot_id=r['snapshot_id'],
                         created=path.stat().st_mtime_ns//10**6))
    return dict(snapshots=sorted(snapshots, key=lambda e: (e['current'],e['created']), reverse=True),
                runs=sorted(runs, key=lambda e: e['created'], reverse=True))


def diff(root, case, sid, other, cancelled):
    """Compare normalized records and relationship sets without loading the full graph."""
    store.verify_index(root, case, sid)
    store.verify_index(root, case, other)
    rhs = store._snapshot(root, case, other) / 'index.sqlite'
    if rhs.is_symlink():
        raise ValueError('INVALID_CASE')
    with closing(store.open_snapshot(root, case, sid)) as db:
        db.set_progress_handler(lambda: int(cancelled()), 2000)
        db.execute("ATTACH DATABASE ? AS old", (rhs.resolve().as_uri()+"?mode=ro&immutable=1",))
        cols = graph.COLUMNS.split(',')
        changed = " OR ".join(f"a.{c} IS NOT b.{c}" for c in cols[1:]+["meta"])
        tests = {
            'added': 'FROM main.events a LEFT JOIN old.events b USING(id) WHERE b.id IS NULL',
            'removed': 'FROM old.events a LEFT JOIN main.events b USING(id) WHERE b.id IS NULL',
            'changed': 'FROM main.events a JOIN old.events b USING(id) WHERE '+changed,
        }
        out = {"samples":[]}
        for label, clause in tests.items():
            out[label] = db.execute("SELECT count(*) "+clause).fetchone()[0]
            if out[label]:
                sql = "SELECT "+','.join('a.'+c for c in cols)+" "+clause+" ORDER BY a.id LIMIT 12"
                out['samples'].extend(dict(change=label, event=dict(r)) for r in db.execute(sql))
        for name, a, b in [('added_edges','main','old'),('removed_edges','old','main')]:
            out[name] = db.execute(f"""SELECT count(*) FROM {a}.edges x WHERE NOT EXISTS (
                SELECT 1 FROM {b}.edges y WHERE y.src=x.src AND y.dst=x.dst
                AND y.kind=x.kind AND y.rule=x.rule)""").fetchone()[0]
        return out


def compare(root, case, other, trace, cancelled):
    if case.casefold() == other.casefold():
        raise ValueError("SAME_CASE")
    sid = store.current(root, other)
    hits = []
    with closing(store.open_snapshot(root, other, sid)) as db:
        db.set_progress_handler(lambda: int(cancelled()), 2000)
        # Index by host first. IDs without the same source namespace and host
        # must not be interpreted as process/file identities across machines.
        for e in trace["events"]:
            for field in ("actor", "object", "host"):
                if not e[field]:
                    continue
                query = "SELECT id,t FROM events WHERE kind=? AND host=?"
                bind = [e["kind"], e["host"]]
                if field != "host":
                    query += " AND "+field+"=?"
                    bind.append(e[field])
                for row in db.execute(query+" ORDER BY id LIMIT ?", (*bind, 101-len(hits))):
                    hits.append(dict(event_id=e['id'], other_event_id=row[0], kind=field, t=row[1]))
                    if len(hits)>100:
                        return dict(matches=hits[:100], truncated=True, other_snapshot_id=sid)
    return dict(matches=hits, truncated=False, other_snapshot_id=sid)


def verify(root, case, cancelled=lambda: False):
    """Verify the entire managed archive against the manifests before distribution."""
    base = store._case(root, case)
    state = history(root, case)
    head = store.current(root, case)
    source_files = set()
    if head not in {x['snapshot_id'] for x in state['snapshots']}:
        raise ValueError("NO_SNAPSHOT")
    for item in state['snapshots']:
        sid = item['snapshot_id']
        store._check_cancel(cancelled)
        info = store.manifest(root, case, sid)
        store.verify_index(root, case, sid)
        core = {k:info[k] for k in ("case_id","sources","parser","rules","parquet")}
        if _hash(core) != sid:
            raise ValueError("SNAPSHOT_CHANGED")
        for src in info["sources"]:
            source_files.add(src["sha256"])
        folder = store._snapshot(root, case, sid)
        for rel, digest in info["artifacts"].items():
            part = folder / rel
            if (not part.resolve().is_relative_to(folder.resolve()) or part.is_symlink() or
                    store._file_hash(part) != digest):
                raise ValueError("ARTIFACT_CHANGED")
    for key in source_files:
        store._check_cancel(cancelled)
        if store._file_hash(store._source_path(base, key)) != key:
            raise ValueError("EVIDENCE_CHANGED")
    chain = audit(root, case)
    if not chain["verified"]:
        raise ValueError("AUDIT_CHANGED")
    return dict(verified=True, snapshots=len(state['snapshots']), sources=len(source_files),
                runs=len(state['runs']), head=chain['head'])


def remove(root, case, params):
    """Delete only an application's case, never follow links or remove arbitrary files."""
    if (case.lower() == demo.CASE.lower() or params.get("confirm") != case
            or params.get('snapshot_id') != store.current(root, case)):
        raise ValueError("CONFIRM_CASE")
    base = store._case(root, case)
    store.manifest(root, case)
    from .vault import valid_path
    for p in base.rglob("*"):
        rel = p.relative_to(base).as_posix()
        if p.is_symlink() or (p.is_file() and not valid_path(rel)
                and rel != 'writer.sqlite' and not (p.parent == base/'stage'
                and p.suffix == '.sqlite' and store.ID.fullmatch(p.stem))):
            raise ValueError('UNKNOWN_CASE_FILE')
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        dst = Path(tmp)/"old"
        base.rename(dst)
        shutil.rmtree(dst)
    return {"ok": True}
