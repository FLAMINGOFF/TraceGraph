"""Use the same case/query implementation from the CLI and the desktop sidecar."""
from __future__ import annotations

from contextlib import closing, ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from . import cases, demo, graph, store, vault, locker
from .adapters import canonical

WORKBENCH = ("v7", "board", "post", "center", "consult", "journal", "clusters", "insight", "operations")
SCOPE = ("history", "identities", "hypotheses")
WITH_RUN = ("rerun", "export", "analyze", "compare", "ask", "models", "counterfactual", "sign", *WORKBENCH)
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
        raise ValueError("INVALID_PARAMETERS")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    store._check_cancel(cancelled)
    if method == "cases":
        secure = locker.listings(root)
        known = {e["case_id"].casefold() for e in secure}
        plain = [r for r in _cases(root)["cases"] if r["case_id"].casefold() not in known]
        return {"cases": sorted(secure + plain, key=lambda r: (-r["updated"], r["case_id"]))}
    if method in ("lab", "lab_export"):
        from . import lab
        if method == "lab_export":
            if Path(params["path"]).resolve().is_relative_to(root.resolve()):
                raise ValueError("INVALID_EXPORT_LOCATION")
            return lab.export(params, cancelled)
        return lab.experiment(params, cancelled)
    if method == "redact":
        from .desk import redact
        return redact(params.get("text"))
    if method == "verify":
        from .proof import verify
        return verify(params["path"], params.get("fingerprint"), params.get("originals", ()))
    case = demo.CASE if method == "demo" else params.get("case_id")
    paired = method in ("compare", "clusters") or (
        method == "v7" and params.get("section") == "memory" and params.get("action") == "match")
    other = params.get("other_case_id") if paired else None
    store._case(root, case)
    if paired:
        store._case(root, other)
        if case.casefold() == other.casefold():
            raise ValueError("SAME_CASE")
    if method in ("import", "poll"):
        locations = ([entry[1] for entry in params["sources"]] if params.get("sources") else [params.get("path")])
        if any(p is not None and Path(p).resolve().parent != root.resolve()
               and Path(p).resolve().is_relative_to(root.resolve()) for p in locations):
            raise ValueError("INVALID_SOURCE")
    if method in ("sign", "export", "seal") and Path(params["path"]).resolve().is_relative_to(root.resolve()):
        raise ValueError("INVALID_EXPORT_LOCATION")
    with cases.access(case, other):
        store._check_cancel(cancelled)
        if method == "protect":
            return locker.create(root, case, params, cancelled)
        if method == "import" and ("user" in params or "password" in params):
            return locker.create(root, case, params, cancelled,
                                 lambda temp, user: _run_action(temp, root, root, user, method, params, cancelled))
        with ExitStack() as stack:
            roots = {case: root, other: root}
            owner, role = None, None
            for name in sorted((i for i in (case, other) if i), key=str.casefold):
                if not locker.exists(root, name):
                    if params.get("_require_protected"):
                        raise ValueError("NOT_PROTECTED")
                    if name == case and method in locker.TEAM:
                        raise ValueError("NOT_PROTECTED")
                    continue
                action = method if name == case else "manifest"
                if action == "journal" and params.get("command") == "save":
                    action = "journal_save"
                if action == "lock" and not locker._session(root, case):
                    return {"ok": True}
                if action == "lock":
                    stack.callback(locker._session, root, case, clear=True)
                temp, state, actor = stack.enter_context(locker.opened(root, name, params, action, cancelled))
                if "page_result" in actor:
                    return actor["page_result"]
                if method == "post" and params.get("kind") == "handoff":
                    who = params.get("assignee")
                    if (not isinstance(who, str) or who == actor["user"] or
                            state["users"].get(who, {}).get("role") not in ("analyst", "admin")):
                        raise ValueError("INVALID_USER")
                if method == "board" and actor["role"] == "viewer":
                    params = dict(params, masked=True)
                if method == "v7" and actor["role"] == "viewer":
                    if params.get("section") != "time" or params.get("action") not in ("frame", "compare"):
                        raise ValueError("PERMISSION_DENIED")
                    params = dict(params, masked=True)
                roots[name] = temp
                if name == case:
                    owner, role = actor["user"], actor["role"]
                    if method in locker.TEAM:
                        return locker.team_call(temp, state, actor, method, params)
            if role == "viewer" and method == "insight":
                params = dict(params, masked=True, model=False)
            if method == "operations":
                if role=="viewer" and (params.get("feed") or params.get("action","review")!="review"):
                    raise ValueError("ACCESS_DENIED")
                if role and role!="admin" and params.get("action")=="approve":
                    raise ValueError("ACCESS_DENIED")
                if role=="viewer":
                    params=dict(params,masked=True,_readonly=True)
            result = _run_action(roots[case], root, roots[other], owner, method, params, cancelled)
            if owner and method == "poll" and result["state"] in ("idle", "partial"):
                actor["unchanged"] = True
            if role == "viewer" and method == "evidence":
                result.pop("raw", None)
            return result


def _run_action(root, identity_root, other_root, user, method, params, cancelled):
    case = demo.CASE if method == "demo" else params.get("case_id")
    try:
        result = _dispatch(root, method, params, cancelled, identity_root, other_root, user)
    except sqlite3.OperationalError:
        store._check_cancel(cancelled)
        raise
    if method == "poll" and result.get("state") not in ("imported", "rotated"):
        return result
    if method != "remove" and method not in locker.READ_ONLY:
        sid = result.get("snapshot_id") or params.get("snapshot_id") or store.current(root, case)
        run_id = result.get("run_id")
        if not run_id and method in WITH_RUN:
            run_id = params.get("run_id")
        detail = ""
        if method == "transfer":
            detail = params["custodian"]
        elif method == "evidence":
            detail = result["raw_digest"]
        elif method == "diff":
            detail = params["other_snapshot_id"]
        elif method in ("compare", "clusters"):
            detail = result["other_snapshot_id"]
        elif method == "sign":
            detail = result["receipt"]
        elif method in ("analyze", "scan") and params.get("rules"):
            detail = digest(params["rules"])
        elif method == "counterfactual":
            detail = digest({k: params.get(k) for k in ("exclude", "host_offsets", "strict", "rank", "edits")})
        elif method in SCOPE:
            detail = digest({k: params[k] for k in ("host", "at", "compare_at", "start", "end", "exclude",
                            "exclude_sources", "custom", "bins", "limit") if k in params})
        elif method in ("insight","operations"):
            detail = result["digest"]
        elif method in ("v7", "post"):
            detail = digest(result)
        elif method == "knowledge":
            detail = result["id"]
        elif method == "journal":
            detail = result["digest"]
        elif method == "annotate":
            detail = digest([params["event_id"], params["vote"], params["reason"]])
        cases.record(root, case, method, sid, run_id, detail, user=user)
    return result


def _dispatch(root, method, params, cancelled, identity_root, other_root, user):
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
    if method == "poll":
        if case.lower() == demo.CASE.lower():
            raise ValueError("DEMO_READ_ONLY")
        from .live import poll
        return poll(root, case, params, cancelled)
    if method == "remove":
        from .retention import deletion
        with deletion(root, case):
            return cases.remove(root, case, params)
    if method == "import":
        if case.lower() == demo.CASE.lower():
            raise ValueError('DEMO_READ_ONLY')
        sources = params.get('sources') or [(params['kind'], Path(params['path']))]
        return store.ingest(root, case, sources, build_graph=(params["_stream_builder"] if callable(params.get("_stream_builder")) else graph.build_graph),
                            rules=graph.RULESET,
                            parquet=params.get("parquet"), cancelled=cancelled,
                            **{k: params[k] for k in ('offset_us', 'uncertainty_us', 'plugin') if k in params})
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
    if method in ("rerun", "export", "continue", "reconcile", "counterfactual", "sign"):
        store.verify_index(root, case, sid)
    if method in ("review", "annotate"):
        from .labels import review
        return review(root, case, sid, user, method, params)
    if method == "playback":
        from .desk import playback
        return playback(root, case, params, cancelled)
    if method == "knowledge":
        from .consult import knowledge
        return knowledge(root, case, params)
    if method == "manifest":
        return info
    if method == "reconcile":
        counts = store.scan_parquet(root, case, sid)
        return {"actual":counts, "expected":info["operations"], "match":bool(info['parquet']) and counts == info['operations']}
    with closing(store.open_snapshot(root, case, sid)) as db:
        db.set_progress_handler(lambda: int(cancelled()), 2000)
        if cancelled():
            raise ValueError('CANCELLED')
        if method in SCOPE:
            from . import history, identities, hypotheses
            return {"history": history, "identities": identities, "hypotheses": hypotheses}[method].evaluate(
                db, params, cancelled)
        if method == 'timeline':
            from .cloud import timeline
            return timeline(db, cancelled=cancelled, **{k: params[k] for k in
                            ('seed', 'start', 'end', 'limit', 'offset') if k in params})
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
        if method in WITH_RUN or method == "continue":
            record = _run(root, case, sid, params['run_id'])
            query = record["query"]
            if method == 'continue':
                query = {**query, **{k: params[k] for k in ('max_events','max_edges','max_hops') if k in params}}
        elif method == "trace":
            query = {k: params[k] for k in QUERY_KEYS if k in params}
        else:
            raise ValueError('INVALID_METHOD')
        result = graph.trace(db, **query)
        if method in WITH_RUN:
            if record['result_digest'] != digest(result):
                raise ValueError("SNAPSHOT_CHANGED")
            if method in WORKBENCH:
                from . import desk, consult
                if method in ("post", "board"):
                    from .workspace7 import board
                    return board(root, case, sid, result, params, user, method == "post")
                if method == "v7":
                    if params.get("section") in ("time", "lab"):
                        if params["section"] == "lab":
                            from . import lab7 as extension
                        else:
                            from . import time7 as extension
                        return extension.handle(root, case, sid, query, params, user, cancelled)
                    from .workspace7 import run
                    return run(root, case, sid, other_root, db, result, query, params, user, cancelled)
                if method == "insight":
                    from . import insight
                    return insight.analyze(root, case, sid, db, result, query, params, cancelled)
                if method == "operations":
                    from .operations import review
                    return review(root, case, sid, db, result, params, user, cancelled)
                if method == "center":
                    return desk.center(root, case, sid, info, db, result, cancelled)
                if method == "consult":
                    return consult.consult(root, case, params, result, query, db, cancelled)
                if method == "clusters":
                    return desk.clusters(other_root, params["other_case_id"], result, cancelled)
                return desk.journal(root, case, sid, user, params, result, query, db, cancelled)
            if method == "counterfactual":
                from .scenarios import evaluate
                return evaluate(db, result, query, params, cancelled)
            if method == "models":
                from .research import score
                return score(result, params, cancelled, db=db)
            if method in ("sign", "export"):
                from .report import export
                brief = None
                if params.get("brief") and params.get("event_ids") is None:
                    from .assistant import answer, redacted_brief
                    brief = redacted_brief(answer(result, {"question":"summary"}, query, db=db))
                if method == "sign":
                    from .custody import sign
                    return sign(root, identity_root, user, params, record, result, cancelled, brief)
                return export(root, params, record, result, brief=brief)
            if method in ("compare", "clusters"):
                other = params['other_case_id']
                store._case(other_root, other)
                return cases.compare(other_root, case, other, result, cancelled)
            if method == "ask":
                from .assistant import answer
                return answer(result, params, query, db=db)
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
