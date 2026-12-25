"""Use the same case/query implementation from the CLI and the desktop sidecar."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from . import demo, graph, store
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
        names = ["id", "host", "actor", "object", "op", "origin_id", "pid"]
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


def _report(root, folder, record, trace):
    """The public export has no literal user-supplied strings. Reopen by run_id locally."""
    case, sid = record["case_id"], record["snapshot_id"]
    folder = Path(folder)
    if not folder.is_dir() or folder.is_symlink() or folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("INVALID_EXPORT_LOCATION")
    entries = trace['events'] + trace['context']
    context = {e['id'] for e in trace['context']}
    evidence = store.evidence_many(root, case, sid, [e['id'] for e in entries])
    if not all(row["verified"] for row in evidence.values()):
        raise ValueError("EVIDENCE_CHANGED")
    run_id = digest(record)
    def alias(space, value):
        if value is None:
            return None
        return space + "-" + digest([sid, space, value])[:12]

    # Ordinals remain readable. The local run file resolves aliases on replay.
    index = []
    for e in entries:
        ev = evidence[e["id"]]
        index.append(dict(event=alias("E", e["id"]), host=alias("H", e["host"]),
                          actor=alias("P", [e['host'], e['actor']]) if e['actor'] else None,
                          object=alias("F", [e['host'], e['object']]) if e['object'] else None,
                          operation=e["op"], t_us=e["t"], source=alias("S", ev["source_id"]),
                          line=ev["line_no"], line_digest=ev["raw_digest"],
                          bridge_count=len(ev.get("bridges", [])), context=e["id"] in context))
    links = [[alias("E", a), alias("E", b), k] for a, b, k in trace["links"]]
    exported = {**record["query"], "seed": alias("E", record["query"]["seed"])}
    summary = dict(run_id=run_id, snapshot_id=sid, parser=record["parser"],
                   rules=graph.RULESET, rule_ids={k:graph.RULES[k] for _, _, k in links}, query=exported,
                   result_digest=record['result_digest'], links=links,
                   issues=[(p.split(':',1)[0], alias("E", p.split(':',1)[1])) for p in trace["issues"]],
                   boundary_count=len(trace["boundaries"]), truncated=trace["truncated"], reason=trace["reason"])
    report = [
        "# TraceGraph 调查摘要", "", f"本地复核编号 {run_id}", "",
        f"本次查询包含 {len(trace['events'])} 条事件、{len(trace['context'])} 条窗口外上下文和 {len(links)} 条关系。",
        f"候选关系 {sum(k == 'actor' for a,b,k in links)} 条。未判定项 {len(trace['issues'])} 条。"
        f"跨越时间边界的记录 {len(trace['boundaries'])} 条。",
        "查询因达到预算而截断。" if trace["truncated"] else "在本次查询预算内未发生截断。",
        "", "进程内先后顺序只支持可能依赖。图中路径不能单独证明数据内容发生转移。",
        "报告保留微秒级时间、行号和摘要供复核。对外分享前请检查是否仍有可识别信息。",
        "", "| 来源 | 目标 | 关系 |", "| --- | --- | --- |",
    ]
    report.extend(f"| {a} | {b} | {k} |" for a, b, k in links)
    data = {"report.md":"\n".join(report)+"\n", "evidence.json":canonical(index), "query.json":canonical(summary)}
    data['checksums.json'] = canonical({k: sha256(v.encode()).hexdigest() for k, v in data.items()})
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        inner = Path(tmp) / "report"
        inner.mkdir()
        for name, text in data.items():
            (inner / name).write_bytes(text.encode())
        dest = folder / ("TraceGraph-" + run_id[:12])
        if dest.exists():
            raise ValueError("EXPORT_EXISTS")
        inner.rename(dest)
    return {"ok":True, "folder":dest.name}


def dispatch(root, method, params, cancelled=lambda: False):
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
    if method == "import":
        if case.lower() == demo.CASE.lower():
            raise ValueError('DEMO_READ_ONLY')
        sources = params.get('sources') or [(params['kind'], Path(params['path']))]
        return store.ingest(root, case, sources, build_graph=graph.build_graph, rules=graph.RULESET,
                            parquet=params.get("parquet"), cancelled=cancelled)
    sid = params.get("snapshot_id") or store.current(root, case)
    info = store.manifest(root, case, sid)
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
        if method == "search":
            return _search(db, **{k: params[k] for k in ('text','offset','limit') if k in params})
        if method == "evidence":
            key = params["event_id"]
            ev = store.evidence(root, case, sid, key)
            ev['rules'] = [row[0] for row in db.execute(
                "SELECT DISTINCT rule FROM edges WHERE src=? OR dst=? ORDER BY rule", (key, key))]
            ev['issues'] = [row[0] for row in db.execute("SELECT code FROM issues WHERE event_id=?", (key,))]
            return ev
        if method in ("rerun","export","continue"):
            record = _run(root, case, sid, params['run_id'])
            query = record["query"]
            if method == 'continue':
                query = {**query, **{k: params[k] for k in ('max_events','max_edges','max_hops') if k in params}}
        elif method == "trace":
            query = {k: params[k] for k in QUERY_KEYS if k in params}
        else:
            raise ValueError('INVALID_METHOD')
        result = graph.trace(db, **query)
        if method in ("rerun","export"):
            if record['result_digest'] != digest(result):
                raise ValueError("SNAPSHOT_CHANGED")
            if method == "export":
                return _report(root, params['path'], record, result)
        record = dict(query=query, snapshot_id=sid, case_id=case, result_digest=digest(result),
                      rules=info["rules"], parser=info["parser"])
        run_id = digest(record)
        _atomic(_runs(root, case) / (run_id + ".json"), canonical(record))
        return dict(**result, run_id=run_id, snapshot_id=sid,
                    continuation=run_id if result['truncated'] else None)
