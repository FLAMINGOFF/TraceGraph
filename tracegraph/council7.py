"""Independent bounded reviews, analyst feedback and a second cross-review pass."""
from __future__ import annotations

from collections import Counter
import json
import time

from . import desk, observed, store
from .adapters import canonical
from .insight_agent import _advice, _verify
from .insight_cloud import _raw
from .insight_panel import _reach
from .workspace7 import check, text

ROLES = {"forensics":"file", "timeline":"timeline", "identity":"identity",
         "audit":"review", "skeptic":"gap", "lead":"cause"}


def _tasks(trace, query, db, cancelled):
    rows = sorted(trace["events"], key=lambda e: (e["lo"], e["id"]))
    ids = [e["id"] for e in rows]
    meta = {}
    for marks, keys in observed.batch_keys(ids):
        store._check_cancel(cancelled)
        for key, raw in db.execute(f"SELECT id,meta FROM events WHERE id IN ({marks})", keys):
            meta[key] = json.loads(raw)
    issues = {s.split(":", 1)[1] for s in trace["issues"]}
    strict = _reach(trace, query, True)
    weak = _reach(trace, query, False) - strict
    intervals = set()
    last = None
    for row in rows:
        if last and last["hi"] >= row["lo"]:
            intervals.update((last["id"], row["id"]))
        if not last or last["hi"] < row["hi"]:
            last = row
    files = [e["id"] for e in rows if e["op"] in ("read", "replace", "partial", "delete")]
    principals = [e["id"] for e in rows if observed.principal_key(dict(e, meta=meta[e["id"]]))]
    cited = [k for k in ids if k in issues]
    return {
        "forensics": ("check_versions", files, any(k in issues for k in files)),
        "timeline": ("verify_clocks", [k for k in ids if k in intervals] or ids[:1]+ids[1:][-1:], bool(intervals)),
        "identity": ("confirm_principal", principals, not principals),
        "audit": ("inspect_sources", cited or ids[:4], bool(cited) or trace["truncated"]),
        "skeptic": ("test_independence", [k for k in ids if k in weak] or cited, bool(weak or cited)),
        "lead": ("confirm_scope", [query["seed"]], trace["truncated"] or bool(weak or intervals or cited))
    }, issues


def investigate(root, case, sid, db, result, query, p, user, cancelled):
    base = store._case(root, case)
    rid = p["run_id"]
    action = p.get("action", "review")
    check(action in ("review", "respond", "reset") and type(p.get("model",False)) is bool)
    model = p.get("model", False) and not p.get("masked", True)
    rows = desk.read(base, "council7.json")
    head = rows[0]["id"] if rows else ""
    tasks, issues = _tasks(result, query, db, cancelled)
    owner = user or "local"
    pending = None
    if action != "review":
        check(p.get("head") == head, "STALE_REVISION")
        role = p.get("role")
        check(role in ROLES)
        state = p.get("decision") if action == "respond" else "open"
        check(state in ("open","checked","disputed","missing","unresolved"))
        # An analyst decision only changes task ordering. It cannot modify the graph.
        ref = p.get("ref")
        if state in ("checked","disputed"):
            check(ref in tasks[role][1], "INVALID_REFERENCE")
        else:
            ref = None
        reason = text(p.get("reason"), 500) if state != "open" else ""
        pending = dict(run=rid, snapshot=sid, role=role, ref=ref,
                      state=state, reason=reason, owner=owner, previous=head, at=time.time_ns()//1000)
        rows.insert(0, pending)
    progress, log = {}, []
    for entry in rows:
        if entry["run"] != rid or entry["snapshot"] != sid:
            continue
        progress.setdefault(entry["role"], entry)
        log.append({k:entry[k] for k in ("role","state","ref","at")})
        if not p.get("masked", True):
            log[-1].update(reason=entry["reason"], owner=entry["owner"])
    proposals, disagreements = [], []
    for role, (task, ids, concern) in tasks.items():
        store._check_cancel(cancelled)
        prev = progress.get(role, {})
        state = prev.get("state", "open")
        # Per-role, independent prompts. Only enum values and counts ever leave the engine.
        prompt = canonical(dict(role=role, topic=ROLES[role], events=len(ids),
            unresolved=sum(i in issues for i in ids), concern=concern, state=state))
        metrics = []
        checks, suggestion = _advice(prompt, model, ROLES[role], cancelled, metrics)
        priority = suggestion[1] if suggestion else "chronological"
        ordered = list(ids)
        if priority == "latest":
            ordered.reverse()
        elif priority in ("flagged", "ambiguous"):
            ordered.sort(key=lambda x: x not in issues)
        if prev.get("ref") in ordered:
            ordered.insert(0, ordered.pop(ordered.index(prev["ref"])))
        conflict = any(c["status"]=="disagree" for c in checks) or len(
            {c["priority"] for c in checks if c.get("priority")})>1
        if conflict or state=="disputed":
            disagreements.append(role)
        proposals.append(dict(role=role, task=task, state=state, count=len(ids), concern=concern,
            refs=ordered[:5], priority=priority, providers=metrics, agreed=suggestion is not None,
            dissent=conflict, unverified=not ids))
    # Second pass. Check citations against the source rather than trusting a role's own count.
    keys = {k for item in proposals for k in item["refs"]}
    _verify(db, keys, cancelled)
    evidence, limited = _raw(root,case,sid,db,[e for e in result["events"] if e["id"] in keys],cancelled)
    disputed = {item["role"] for item in proposals if item["state"] in ("disputed","missing")}
    plan = []
    for item in proposals:
        role = item["role"]
        item["verified"] = sum(k in evidence for k in item["refs"])
        peers = [o["role"] for o in proposals if o is not item and set(o["refs"]) & set(item["refs"])]
        item["peers"] = peers
        conflict = disputed.intersection(peers)
        item["revisit"] = sorted(conflict)
        if item["state"]=="unresolved" and not conflict:
            continue
        if item["state"]=="checked" and not conflict and not item["dissent"] and item["verified"]==len(item["refs"]):
            continue
        rank = (6 if item["state"]=="disputed" else 4 if conflict else
                3 if item["state"]=="missing" or item["dissent"] else 2 if item["concern"] else 1)
        step = ("reconcile" if conflict else "request_source" if item["state"]=="missing"
                else "second_review" if item["state"]=="disputed" else item["task"])
        plan.append(dict(role=role, step=step, rank=rank, refs=item["refs"][:2]))
    plan.sort(key=lambda i: -i["rank"])
    if pending:
        store._check_cancel(cancelled)
        if pending["ref"] and pending["ref"] not in evidence:
            raise ValueError("UNVERIFIED_REFERENCE")
        head = desk.append(base, "council7.json", pending, expected=head)["id"]
    return dict(head=head, roles=proposals, history=log[:40], plan=plan, disagreements=disagreements,
                limited=limited or result["truncated"] or len(log)>40, model=model,
                checks=dict(cited=len(keys), verified=len(evidence)), states=Counter(x["state"] for x in proposals),
                pending=bool(plan), interpretation="review_only")
