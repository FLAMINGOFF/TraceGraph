"""Use the same case/query implementation from the CLI and the desktop sidecar."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from . import cases, demo, graph, store, vault
from .adapters import canonical

QUERY_KEYS = ("seed", "start", "end", "direction", "strict", "max_hops", "max_events", "max_edges")


def digest(obj):
    return sha256(canonical(obj).encode()).hexdigest()


def _atomic(path, contents):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        f = Path(tmp) / 'data'
        f.write_text(contents, encoding="utf-8")
        os.replace(f, path)


def _runs(root, case_id):
    path = store._case(root, case_id) / "runs"
    if path.is_symlink():
        raise ValueError("INVALID_CASE")
    path.mkdir(exist_ok=True, mode=0o700)
    return path


def _search(db, text='', offset=0, limit=100):
    if not isinstance(text, str) or len(text) > 4096:
        raise ValueError("INVALID_FILTER")
    graph.integer(offset, 0, 2**31-1)
    graph.integer(limit, 1, 1000)
    statement = " FROM events"
    bind = ()
    if text:
        names = ["id", "host", "actor", "object", "op", "origin_id", "pid", "meta"]
        statement += " WHERE " + " OR ".join(f"instr(lower({k}),lower(?))>0" for k in names)
        bind = (text,) * len(names)
    total = db.execute("SELECT count(*)" + statement, bind).fetchone()[0]
    rows = db.execute("SELECT " + graph.COLUMNS + statement + " ORDER BY t DESC,id DESC LIMIT ? OFFSET ?",
                      (*bind, limit, offset))
    return dict(total=total, events=[dict(row) for row in rows])


def _cases(root):
    result = []
    for folder in root.iterdir():
        if not folder.is_dir() or folder.is_symlink():
            continue
        try:
            m = store.manifest(root, folder.name)
            result.append(dict(case_id=folder.name, snapshot_id=m["snapshot_id"],
                               count=m["counts"]["events"], updated=(folder / "HEAD").stat().st_mtime_ns // 10**6))
        except (OSError, ValueError, KeyError):
            continue
    return {"cases": sorted(result, key=lambda c: (-c["updated"], c["case_id"]))}


def _run(root, case, sid, run_id):
    file = _runs(root, case) / (store._token(run_id) + ".json")
    if not file.is_file() or file.is_symlink():
        raise ValueError("NO_RUN")
    record = json.loads(file.read_text('utf-8'))
    if digest(record) != run_id or record['case_id'] != case or record['snapshot_id'] != sid:
        raise ValueError("SNAPSHOT_CHANGED")
    return record


def dispatch(root, method, params, cancelled=lambda: False):
    root = Path(root)
    if not isinstance(params, dict):
        raise ValueError('INVALID_PARAMETERS')
    case = demo.CASE if method == 'demo' else params.get('case_id')
    other = params.get('other_case_id') if method == 'compare' else None
    with cases.access(case, other):
        store._check_cancel(cancelled)
        try:
            result = _dispatch(root, method, params, cancelled)
        except sqlite3.OperationalError:
            store._check_cancel(cancelled)
            raise
        if method in ('demo','import','trace','continue','rerun','evidence','export','analyze',
                      'ask','compare','diff','restore','seal','scan','transfer','attest'):
            sid = result.get('snapshot_id') or params.get('snapshot_id') or store.current(root, case)
            run_id = result.get('run_id')
            if not run_id and method in ('export','ask','analyze','compare'):
                run_id = params.get('run_id')
            detail = ''
            if method == 'transfer':
                detail = params['custodian']
            elif method == 'evidence':
                detail = result['raw_digest']
            elif method == 'diff':
                detail = params['other_snapshot_id']
            elif method == 'compare':
                detail = result['other_snapshot_id']
            elif method in ('analyze','scan') and params.get('rules'):
                detail = digest(params['rules'])
            cases.record(root, case, method, sid, run_id, detail)
        return result


def _dispatch(root, method, params, cancelled):
    root = Path(root)
    if not isinstance(params, dict):
        raise ValueError("INVALID_PARAMETERS")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if method == "cases":
        return _cases(root)
    if method == "demo":
        return demo.create(root)
    case = params.get("case_id")
    store._case(root, case)
    if method == "restore":
        if case.lower() == demo.CASE.lower():
            raise ValueError('DEMO_READ_ONLY')
        return vault.restore(root, case, params, cancelled)
    if method == "remove":
        return cases.remove(root, case, params)
    if method == "import":
        if case.lower() == demo.CASE.lower():
            raise ValueError('DEMO_READ_ONLY')
        sources = params.get('sources') or [(params['kind'], Path(params['path']))]
        return store.ingest(root, case, sources, build_graph=graph.build_graph, rules=graph.RULESET,
                            parquet=params.get("parquet"), cancelled=cancelled,
                            **{k: params[k] for k in ('offset_us', 'uncertainty_us') if k in params})
    sid = params.get("snapshot_id") or store.current(root, case)
    info = store.manifest(root, case, sid)
    if method == 'snapshots':
        return cases.history(root, case)
    if method == 'diff':
        return cases.diff(root, case, sid, params['other_snapshot_id'], cancelled)
    if method == 'audit':
        return cases.audit(root, case)
    if method == 'transfer':
        label = params.get('custodian')
        if not isinstance(label, str) or not store.CASE.fullmatch(label):
            raise ValueError("INVALID_CUSTODIAN")
        return cases.verify(root, case, cancelled)
    if method == 'attest':
        return cases.verify(root, case, cancelled)
    if method == 'seal':
        if case.lower() == demo.CASE.lower():
            raise ValueError('DEMO_READ_ONLY')
        return vault.seal(root, case, sid, params, cancelled)
    if info["rules"] != graph.RULESET:
        raise ValueError('RULESET_CHANGED')
    if method in ("rerun", "export", "continue", "reconcile"):
        store.verify_index(root, case, sid)
    if method == "manifest":
        return info
    if method == "reconcile":
        counts = store.scan_parquet(root, case, sid)
        return {"actual":counts, "expected":info["operations"], "match":bool(info['parquet']) and counts == info['operations']}
    with closing(store.open_snapshot(root, case, sid)) as db:
        db.set_progress_handler(lambda: int(cancelled()), 2000)
        if cancelled():
            raise ValueError('CANCELLED')
        if method == 'scan':
            from .analytics import scan
            return scan(db, rules=params.get("rules"), offset=params.get("offset",0),
                        limit=params.get("limit",1000))
        if method == "search":
            return _search(db, **{k: params[k] for k in ('text','offset','limit') if k in params})
        if method == "evidence":
            key = params["event_id"]
            ev = store.evidence(root, case, sid, key)
            ev['rules'] = [row[0] for row in db.execute(
                "SELECT DISTINCT rule FROM edges WHERE src=? OR dst=? ORDER BY rule", (key, key))]
            ev['issues'] = [row[0] for row in db.execute("SELECT code FROM issues WHERE event_id=?", (key,))]
            return ev
        if method in ("rerun","export","continue","compare","analyze","ask"):
            record = _run(root, case, sid, params['run_id'])
            query = record["query"]
            if method == 'continue':
                query = {**query, **{k: params[k] for k in ('max_events','max_edges','max_hops') if k in params}}
        elif method == "trace":
            query = {k: params[k] for k in QUERY_KEYS if k in params}
        else:
            raise ValueError('INVALID_METHOD')
        result = graph.trace(db, **query)
        if method in ("rerun","export","analyze","compare","ask"):
            if record['result_digest'] != digest(result):
                raise ValueError("SNAPSHOT_CHANGED")
            if method == "export":
                from .report import export
                return export(root, params, record, result)
            if method == "compare":
                other = params['other_case_id']
                store._case(root, other)
                return cases.compare(root, case, other, result, cancelled)
            if method == "ask":
                from .assistant import answer
                return answer(result, params, query)
            if method == "analyze":
                from .analytics import analyze
                return analyze(db, result, rules=params.get('rules'), gnn=params.get('gnn', False),
                               anchors=params.get('anchors'), seed=query['seed'],
                               direction=query.get('direction','backward'))
        record = dict(query=query, snapshot_id=sid, case_id=case, result_digest=digest(result),
                      rules=info["rules"], parser=info["parser"])
        run_id = digest(record)
        _atomic(_runs(root, case) / (run_id + ".json"), canonical(record))
        return dict(**result, run_id=run_id, snapshot_id=sid,
                    continuation=run_id if result['truncated'] else None)
