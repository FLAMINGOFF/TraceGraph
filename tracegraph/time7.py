"""Two clocks: the audited snapshot publication and the event's closed interval.

No graph, findings, or responses from the hindsight run are reused here. A
selected receipt is the atomic visibility boundary, not a sensor timestamp.
"""
from __future__ import annotations

from contextlib import closing
import json
import sqlite3

from . import assistant, analytics_sigma, cases, graph, insight_machine, observed, store

MAX_EVENTS = 20_000
MAX_TEXT = 16_000_000
PAGE = 1000


def receipts(root, case, sid):
    chain = cases.audit(root, case)
    if not chain["verified"]:
        raise ValueError("AUDIT_CHANGED")
    entries = []
    for row in reversed(chain["entries"]):
        if row["action"] in ("import", "demo", "poll", "restore", "protect") and row["snapshot_id"]:
            sid_row = store._token(row["snapshot_id"])
            # Use the end of the recorded millisecond. Sequence resolves ties.
            entries.append(dict(seq=row["seq"], received_us=row["at"] * 1000 + 999, sid=sid_row))
    # Do not allow a historical run to look beyond the last publication of its snapshot.
    n = max((i+1 for i, r in enumerate(entries) if r["sid"] == sid), default=0)
    return entries[:n]


def _resolve(clocks, sid, params):
    if "as_of_us" in params:
        if "receipt" in params:
            raise ValueError("INVALID_CLOCK")
        cutoff = graph.integer(params["as_of_us"], observed.MIN, observed.MAX)
        if any(a["received_us"] > b["received_us"] for a, b in zip(clocks, clocks[1:])):
            raise ValueError("CLOCK_ROLLBACK")
        selected = [r for r in clocks if r["received_us"] <= cutoff]
        if not selected:
            raise ValueError("NO_RECEIPT")
        return selected[-1]
    if params.get("receipt") is None:
        return clocks[-1] if clocks else dict(sid=sid, seq=None, received_us=None)
    seq = graph.integer(params["receipt"], 1, observed.MAX)
    for entry in clocks:
        if entry["seq"] == seq:
            return entry
    raise ValueError("NO_RECEIPT")


def _page(db, start, stop, offset):
    rows = db.execute(f"""SELECT {graph.COLUMNS},meta FROM events
        WHERE t>=? AND t<=? AND lo>=? AND hi<=? ORDER BY hi,id LIMIT ? OFFSET ?""",
        (start, stop, start, stop, PAGE + 1, offset))
    events, size = [], 0
    for row in rows:
        if len(events) >= PAGE:
            return events, offset + PAGE
        size += sum(len(x) for x in row if isinstance(x, str))
        if size > observed.MAX_CHARS:
            raise ValueError("REDUCE_WINDOW")
        item = dict(row)
        meta = json.loads(item.pop("meta"))
        item.update(scope=meta.get("scope"), principal=meta.get("principal"))
        events.append(item)
    return events, None


def _project(source, db, start, stop, cancelled):
    # Re-evaluate all rules, including negative evidence (e.g. no second creator)
    # on the *whole* bounded window, never on a page or an arbitrary sample.
    db.row_factory = sqlite3.Row
    db.executescript(store.SCHEMA + store.INDEXES)
    db.set_progress_handler(lambda: int(cancelled()), 2000)
    size = 0
    tables = (
        ("events", "t>=? AND t<=? AND lo>=? AND hi<=?", (start, stop, start, stop)),
        ("conflicted_writes", "lo>=? AND hi<=?", (start, stop)),
        ("bridges", "event_id IN (SELECT id FROM events WHERE t>=? AND t<=? AND lo>=? AND hi<=?)",
         (start, stop, start, stop)),
    )
    for name, clause, args in tables:
        sql = f"SELECT * FROM {name} WHERE {clause} LIMIT ?"
        for i, row in enumerate(source.execute(sql, (*args, MAX_EVENTS+1))):
            size += sum(len(x) for x in row if isinstance(x, str))
            if i >= MAX_EVENTS or size > MAX_TEXT:
                return False
            db.execute(f"INSERT INTO {name} VALUES ({','.join('?' for _ in row)})", tuple(row))
    graph.build_graph(db)
    return True


def _links(db, strict):
    return [[a, b, k] for a, b, k in db.execute("SELECT src,dst,kind FROM edges ORDER BY src,dst,kind")
            if not (strict and k == "actor")]


def _alerts(source, ids):
    rules = analytics_sigma.compile_rules()
    groups = {}
    for marks, keys in observed.batch_keys(ids):
        for row in source.execute(f"SELECT * FROM events WHERE id IN ({marks}) ORDER BY hi,id", keys):
            for hit in analytics_sigma.findings(row, rules):
                group = groups.setdefault(hit["rule_id"], dict(title=hit["title"], source="sigma", event_ids=[]))
                group["event_ids"].append(row["id"])
    return list(groups.values())


def _question(root, case, snapshot, query, params, events, ids, links, db, limited):
    if not events:
        raise ValueError("EMPTY_FRAME")
    anchor = query["seed"]
    issues = [f"{code}:{eid}" for eid, code in db.execute("SELECT * FROM issues ORDER BY event_id,code")
              if eid in ids]
    subset = dict(events=sorted(events, key=lambda r: (r["t"], r["id"])), links=links,
                  context=[], issues=issues, truncated=limited)
    text = params["question"]
    if not isinstance(text, str):
        raise ValueError("INVALID_QUESTION")
    zh = params.get("language") != "en"
    if anchor not in ids and assistant._intent(text) in ("cause", "impact"):
        return dict(answer="当前帧未收录查询起点。" if zh else "The seed is outside this frame.",
                    citations=[], verified=False)
    # No history, retrieval extension, network, or model. Time filters can
    # only narrow the already isolated page. No unseen seed date is exposed.
    request = dict(question=text, language="zh" if zh else "en")
    response = assistant.answer(subset, request, {"seed": anchor if anchor in ids else events[-1]["id"]}, db)
    refs = response["citations"]
    if not set(refs).issubset(ids):
        raise ValueError("INVALID_CITATION")
    verified = bool(refs) and all(item["verified"] for item in
                                  store.evidence_many(root, case, snapshot, refs).values())
    return dict(answer=response["answer"], citations=refs, verified=verified)


def _mask(events, run):
    for e in events:
        scope = [run, e["kind"], e["scope"], e["host"]]
        for key in ("host", "origin_id", "object", "actor", "scope", "principal"):
            if e[key] is not None:
                e[key] = key[0].upper() + observed.token(scope, key, e[key])[:14]
        e["pid"] = None


def handle(root, case, sid, query, params, user, cancelled=lambda: False):
    action = params.get("action", "frame")
    if action not in ("frame", "compare", "history", "save", "review"):
        raise ValueError("INVALID_ACTION")
    if type(params.get("masked", True)) is not bool:
        raise ValueError("INVALID_PARAMETERS")
    if action == "history" and params.get("peek"):
        if store.current(root, case) != sid or not (store._case(root, case) / "revisions7.json").exists():
            return dict(affected=0)
    clocks = receipts(root, case, sid)
    clock = _resolve(clocks, sid, params)
    snapshot = clock["sid"]
    store.verify_index(root, case, snapshot)
    info = store.manifest(root, case, snapshot)
    if info["rules"] != graph.RULESET:
        raise ValueError("RULESET_CHANGED")
    start, end = query.get("start", observed.MIN), query.get("end", observed.MAX)
    stop = graph.integer(params.get("at", end-1), start, end-1)
    offset = graph.integer(params.get("offset", 0), 0, 2**31-1)
    with closing(store.open_snapshot(root, case, snapshot)) as source, closing(sqlite3.connect(":memory:")) as db:
        source.set_progress_handler(lambda: int(cancelled()), 2000)
        events, nxt = _page(source, start, stop, offset)
        if "at" not in params and events:
            stop = events[-1]["hi"]
        if action == "frame" and not events:
            return dict(clock=clock, events=[], next_offset=nxt, receipts=clocks[-256:], links=[],
                        tracks=[], alerts=[], limited=True, receipts_limited=len(clocks)>256)
        ids = {r["id"] for r in events}
        projected = _project(source, db, start, stop, cancelled)
        if not projected and (action != "frame" or "question" in params):
            raise ValueError("REDUCE_WINDOW")
        links = _links(db, query.get("strict", False)) if projected else []
        if action in ("save", "review", "history"):
            from .revision7 import report
            return report(root, case, sid, snapshot, query, params, user, db, source, events, links, start, stop,
                          clock, info, bool(offset or nxt), cancelled)
        visible = [link for link in links if link[0] in ids and link[1] in ids]
        partial = bool(offset or nxt or not projected)
        if "question" in params:
            return _question(root, case, snapshot, query, params, events, ids, visible, db, partial)
        playback = None
        if projected and events:
            previous = graph.integer(params.get("compare_at", events[0]["hi"]), start, stop)
            playback = insight_machine.playback(db, query, dict(run_id=params["run_id"], at=stop, compare_at=previous),
                                                 params.get("language") != "en", params.get("masked", True), cancelled)
        if action == "compare":
            if not playback:
                raise ValueError("EMPTY_FRAME")
            if previous < stop:
                # The early endpoint is an independent projection, including
                # track membership, version numbering and ambiguity flags.
                with closing(sqlite3.connect(":memory:")) as early:
                    if not _project(source, early, start, previous, cancelled):
                        raise ValueError("REDUCE_WINDOW")
                    zh = params.get("language") != "en"
                    earlier = insight_machine.playback(early, query, dict(run_id=params["run_id"], at=previous),
                                                       zh, params.get("masked", True), cancelled)
                states = {r["id"]: r["after"] for r in earlier["tracks"]}
                missing = "unknown" if earlier["limited"] else "absent"
                for track in playback["tracks"]:
                    track["before"] = states.get(track["id"], insight_machine.LABELS[missing][int(not zh)])
                playback["limited"] |= earlier["limited"]
            playback["limited"] |= partial
            return dict(machine=playback, limited=playback["limited"])
        if params.get("masked", True):
            _mask(events, params["run_id"])
        return dict(clock=clock, events=events, next_offset=nxt, links=visible, projected=projected,
                    tracks=playback["tracks"] if playback else [], alerts=_alerts(source, sorted(ids)), at=stop,
                    limited=partial or bool(playback and playback["limited"]),
                    receipts=clocks[-256:] if "at" not in params else [], receipts_limited=len(clocks)>256)
