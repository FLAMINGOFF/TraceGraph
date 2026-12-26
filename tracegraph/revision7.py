"""Immutable revisions of bounded, evidence-backed assertions for the two-clock view."""
from __future__ import annotations

from contextlib import closing
import json
import sqlite3
import time

from . import cases, desk, graph, store

FILE = "revisions7.json"


def _load(base):
    ledger = desk.read(base, FILE)
    previous = None
    for row in reversed(ledger):
        if row["previous"] != previous:
            raise ValueError("REVISION_CHAIN")
        previous = row["id"]
    return ledger


def _append(base, entry, previous):
    entry = dict(entry, previous=previous, created=time.time_ns()//1000)
    return desk.append(base, FILE, entry, expected=previous or "")


def _receipts(root, case, sid, run_id):
    for entry in cases.audit(root, case)["entries"]:
        if entry["action"] == "sign" and entry["snapshot_id"] == sid and entry["run_id"] == run_id:
            value = entry["detail"]
            if value.startswith("{"):
                value = json.loads(value)["value"]
            yield store._token(value)


def _proofs(root, case, snapshot, db, refs, cancelled):
    # Verify every referenced original, including its bridge, without persisting raw material.
    keys = [key for key in sorted(refs) if db.execute("SELECT 1 FROM events WHERE id=?", (key,)).fetchone()]
    out = {}
    for start in range(0, len(keys), 16):
        store._check_cancel(cancelled)
        for key, proof in store.evidence_many(root, case, snapshot, keys[start:start+16]).items():
            if not proof["verified"]:
                raise ValueError("EVIDENCE_CHANGED")
            proof.pop("raw", None)
            normalized = list(db.execute("SELECT * FROM events WHERE id=?", (key,)).fetchone())
            out[key] = desk.sha([normalized, proof])
    return out


def _summary(item, masked):
    fields = ("id", "parent", "created", "snapshot", "clock", "at", "limited", "run_id", "receipts")
    result = {k: item[k] for k in fields}
    if not masked:
        result.update(author=item["author"], reason=item["reason"])
    return result


def report(root, case, sid, snapshot, query, params, user, db, source, events, links, start, stop,
           clock, info, partial, cancelled):
    base = store._case(root, case)
    ledger = _load(base)
    masked = params.get("masked", True)
    action = params["action"]
    head = ledger[0]["id"] if ledger else None
    if action == "save":
        if not events:
            raise ValueError("EMPTY_FRAME")
        ids = {e["id"] for e in events}
        relevant = [(a, b, k) for a, b, k in links if a in ids and b in ids]
        assertions = [([a, b], k, graph.RULES[k]) for a, b, k in relevant]
        assertions.extend(([e["id"]], "observation", info["parser"]) for e in events)
        assertions = [dict(refs=refs, kind=k, rule=rule, id=desk.sha([refs, k]))
                      for refs, k, rule in assertions]
        partial |= len(assertions) > 128
        assertions = assertions[:128]
        proof = _proofs(root, case, snapshot, db, {k for c in assertions for k in c["refs"]}, cancelled)
        new = dict(case=case, run_id=params["run_id"], parent=None, snapshot=snapshot, at=stop, start=start,
                   strict=query.get("strict", False), clock=clock, rules=info["rules"], parser=info["parser"],
                   claims=assertions, proof=proof, limited=partial, author=user or "local", reason="baseline",
                   receipts=list(_receipts(root, case, snapshot, params["run_id"]))[:32])
        item = _append(base, new, head)
        return dict(id=item["id"], count=len(assertions), limited=partial)
    # Comparing to the past must not accidentally expose a report prepared against
    # later evidence. The report inbox belongs exclusively to the pinned snapshot.
    if snapshot != sid or sid != store.current(root, case) or params.get("receipt") is not None:
        raise ValueError("CURRENT_SNAPSHOT_REQUIRED")
    candidates = [r for r in ledger if r["case"] == case and r["start"] == start
                  and r["at"] <= stop and r["strict"] == query.get("strict", False)]
    if not candidates:
        return dict(revisions=[], claims=[], affected=0)
    selected = params.get("revision") or candidates[0]["id"]
    prior = next((r for r in candidates if r["id"] == selected), None)
    if not prior:
        raise ValueError("UNKNOWN_REVISION")
    # Re-evaluate the original horizon. Newly observed future activities must
    # not retract a past assertion just because the current playhead is later.
    if prior["at"] < stop:
        from .time7 import _project, _links
        with closing(sqlite3.connect(":memory:")) as past:
            if not _project(source, past, start, prior["at"], cancelled):
                raise ValueError("REDUCE_WINDOW")
            result = report(root, case, sid, snapshot, query, dict(params, revision=selected), user, past, source,
                            [], _links(past, prior["strict"]), start, prior["at"], clock, info, partial, cancelled)
            if action == "history":
                result["revisions"] = [_summary(r, masked) for r in candidates]
            return result
    keys = {k for c in prior["claims"] for k in c["refs"]}
    proof = _proofs(root, case, snapshot, db, keys, cancelled)
    active = set(map(tuple, links))
    claims = []
    for c in prior["claims"]:
        kind, refs = c["kind"], c["refs"]
        rule = info["parser"] if kind == "observation" else graph.RULES[kind]
        if any(k not in proof for k in refs):
            status = "missing"
        elif kind != "observation" and (*refs, kind) not in active:
            status = "unsupported"
        elif prior["rules"] != info["rules"] or prior["parser"] != info["parser"] or rule != c["rule"]:
            status = "rules_changed"
        elif any(proof[k] != prior["proof"].get(k) for k in refs):
            status = "evidence_changed"
        else:
            status = "retained"
        claims.append(dict(c, status=status, rule_now=rule))
    changed = [c for c in claims if c["status"] != "retained"]
    result = dict(revisions=[_summary(r, masked) for r in candidates], selected=selected, claims=claims,
                  affected=len(changed), head=head)
    if action == "history":
        return result
    reason = desk.title(params.get("reason"))
    if not changed or params.get("head") != head or any(r["parent"] == selected for r in ledger):
        raise ValueError("REVISION_STALE")
    if params.get("affected") != [c["id"] for c in changed]:
        raise ValueError("REVIEW_REQUIRED")
    keep = [c for c in prior["claims"] if c["id"] not in {i["id"] for i in changed}]
    updated = dict(case=case, run_id=params["run_id"], parent=selected, snapshot=snapshot, at=stop, start=start,
                   strict=prior["strict"], clock=clock, rules=info["rules"], parser=info["parser"],
                   claims=keep, proof={k: proof[k] for c in keep for k in c["refs"]}, limited=prior["limited"],
                   author=user or "local", reason=reason, receipts=[], withdrawn=changed)
    item = _append(base, updated, head)
    return dict(id=item["id"], count=len(keep), withdrawn=len(changed))
