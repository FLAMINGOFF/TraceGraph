"""Observation-based as-of states, evidence-density bins and temporal graph differences."""
from __future__ import annotations

from collections import defaultdict

from . import graph, observed, store
from .cloud import AD_ACTIONS, _usable

TERMINATED = {"EXIT", "END", "TERMINATE", "PROCESS_END", "EXITED"}
AUTH = {"LOGON": "sign_in", "SIGN_IN_SUCCESS": "sign_in", "SIGN_IN_FAILED": "failed",
        "LOGON_FAILED": "failed", "LOGOFF": "sign_out"}
PERMISSION = {v for k, v in AD_ACTIONS.items() if k not in (4768, 4769, 4776)}
CLOUD_ACCESS = {"AttachUserPolicy", "DetachUserPolicy", "PutUserPolicy", "DeleteUserPolicy",
                "AttachRolePolicy", "DetachRolePolicy", "PutRolePolicy", "DeleteRolePolicy",
                "AddUserToGroup", "RemoveUserFromGroup", "SetIamPolicy"}


def _claims(e):
    """Yield typed observation keys. A PID, filename or IP alone never joins records."""
    m, kind, host, actor, obj, op = (e[k] for k in ("meta", "kind", "host", "actor", "object", "op"))
    action = m.get("action", "")
    key = e["id"]
    ns = observed.source_scope(e)
    yield "host", ns, host, host, "observed", ()
    if _usable(actor):
        stopped = (op == "process" or (m.get("object_type") == "PROCESS" and not obj)) and action in TERMINATED
        yield "process", ns, actor, actor, "terminated" if stopped else "observed", ()
    if op == "create" and _usable(obj):
        yield "process", ns, obj, obj, "created", ()
    elif m.get("object_type") == "PROCESS" and action in TERMINATED and _usable(obj):
        yield "process", ns, obj, obj, "terminated", ()
    elif not actor and action in ("PROCESS_START", "PROCESS_END"):
        # Security events may carry a PID without a process instance identifier.
        yield "process", ns, key, m.get("image") or key, "observed", ("unresolved_instance",)

    if op in ("read", "replace", "partial"):
        status = ("deleted" if action == "DELETE" else
                  {"read": "read_only", "replace": "replaced", "partial": "partial"}[op])
        issues = [] if _usable(obj) else ["missing_object"]
        if status in ("read_only", "partial"):
            issues.append("unknown_version")
        yield "file", ns, obj if _usable(obj) else key, obj or key, status, tuple(issues)
    elif op == "file":
        yield "file", ns, key, obj or key, "path_observed", ("path_only",)

    if op == "auth":
        account = observed.principal_key(e)
        # A failed attempt does not overwrite the last successful sign-in or sign-out.
        status = AUTH.get(action, "unknown")
        basis = account[1] if account else key
        slot = "attempt" if status in ("failed", "unknown") else "result"
        yield "session", ns, [slot, basis], basis, status, ("no_session_id",)

    if op in ("flow", "send", "receive", "bro"):
        # Preserve each observation separately. No socket lifetime is implied.
        endpoint = " → ".join(v for v in (m.get("src_ip"), m.get("dest_ip")) if _usable(v))
        status = {"send": "sent", "receive": "received"}.get(op, "observed")
        yield "network", ns, key, endpoint or obj or key, status, ("lifetime_unknown",)

    change = kind in ("ad", "evtx") and action in PERMISSION
    access = ((kind in ("cloudtrail", "gcp", "azure") and
               (action in CLOUD_ACCESS or action.endswith(".SetIamPolicy")
                or action.casefold().endswith(("/roleassignments/write", "/roleassignments/delete"))))
              or (kind == "k8s-audit" and m.get("category") in
                  ("roles", "clusterroles", "rolebindings", "clusterrolebindings")
                  and action in ("create", "update", "patch", "delete")))
    if change or access:
        # The actor is not necessarily the subject of the change.
        label = m.get("resource") or action
        yield "permission", ns, key, label, "changed" if change else "change_request", ("effective_access_unknown",)


def _states(db, rows, at, cancelled):
    grouped = defaultdict(list)
    for row in rows:
        for category, scope, identity, label, status, reasons in _claims(row):
            state_key = observed.token(category, scope, row["host"], identity)
            grouped[state_key].append((row, category, scope, label, status, reasons))
    blocked = {}
    # Conflicted writes were quarantined during ingestion. A later full
    # replacement can clear a barrier only when its interval follows it.
    file_keys = {(e["kind"], e["host"], e["object"]) for e in rows
                 if e["op"] in ("replace", "partial", "read")}
    if file_keys:
        query = """SELECT kind,host,object,hi FROM conflicted_writes WHERE lo<=?"""
        for kind, host, obj, hi in db.execute(query, (at,)):
            target = kind, host, obj
            if target in file_keys:
                blocked[target] = max(hi, blocked.get(target, observed.MIN))
    result = {}
    for identifier, members in grouped.items():
        store._check_cancel(cancelled)
        if members[0][1] == "file":
            writes = [v for v in members if v[0]["op"] in ("replace", "partial")]
            if writes:
                members = writes
        members.sort(key=lambda x: (x[0]["lo"], x[0]["hi"], x[0]["id"]))
        e, category, scope, label, status, reasons = members[-1]
        flags = set(reasons)
        if e["hi"] > at:
            flags.add("boundary")
        if any(prev[0]["hi"] >= e["lo"] and prev[0]["id"] != e["id"] for prev in members[:-1]):
            flags.add("overlap")
        if category == "file" and blocked.get((e["kind"], e["host"], e["object"]), observed.MIN) >= e["lo"]:
            flags.add("conflicted_write")
        if category == "process" and status != "terminated" and any(m[4] == "terminated" for m in members[:-1]):
            flags.add("inconsistent_lifetime")
        if flags.intersection({"boundary", "overlap", "conflicted_write", "inconsistent_lifetime"}):
            status = "unknown"
        result[identifier] = dict(id=identifier, type=category, key=label, host=e["host"], scope=scope,
                                  status=status, event_id=e["id"], t=e["t"], lo=e["lo"], hi=e["hi"],
                                  uncertain=bool(flags), reasons=sorted(flags),
                                  action=e["meta"].get("action", e["op"]))
    return result


def _bins(rows, issues, first, at, n):
    if not rows:
        return []
    count = min(n, at - first + 1)
    # Bucket the earliest possible time once per event. Integer boundaries
    # avoid duplicated observations when timestamps have microsecond precision.
    bounds = [first + i * (at + 1 - first) // count for i in range(count + 1)]
    bins = [dict(start=lo, end=hi, count=0, gaps=0, uncertain=0, hosts=set())
            for lo, hi in zip(bounds, bounds[1:])]
    from bisect import bisect_right
    for e in rows:
        cell = bins[bisect_right(bounds, e["lo"]) - 1]
        cell["count"] += 1
        cell["gaps"] += e["id"] in issues
        cell["uncertain"] += e["hi"] != e["lo"]
        cell["hosts"].add((observed.source_scope(e), e["host"]))
    for cell in bins:
        cell["hosts"] = len(cell["hosts"])
    return bins


def _difference(before, after, old_links, new_links):
    old, new = set(before), set(after)
    added, removed = sorted(new - old), sorted(old - new)
    changed = sorted(k for k in old & new if before[k] != after[k])
    details = []
    for change, ids in (("added", added), ("removed", removed), ("changed", changed)):
        for key in ids:
            state = after.get(key) or before[key]
            details.append(dict(id=key, type=state["type"], key=state["key"], host=state["host"], change=change,
                                before=before.get(key, {}).get("event_id"), after=after.get(key, {}).get("event_id"),
                                old_status=before.get(key, {}).get("status"), new_status=after.get(key, {}).get("status")))
    return dict(added=added, removed=removed, changed=changed, details=details,
                new_links=[list(x) for x in sorted(new_links - old_links)],
                lost_links=[list(x) for x in sorted(old_links - new_links)])


def evaluate(db, params, cancelled=lambda: False):
    store._check_cancel(cancelled)
    suffix, args = observed.host_filter(params.get("host"))
    first, last = db.execute("SELECT min(lo),max(hi) FROM events WHERE 1" + suffix, args).fetchone()
    n = graph.integer(params.get("bins", 24), 1, 96)
    at = graph.integer(params.get("at", last if last is not None else 0), observed.MIN, observed.MAX - 1)
    default_start = min(at, first) if first is not None else at
    compare = graph.integer(params.get("compare_at", default_start), observed.MIN, at)
    rows, truncated = observed.events(db, params, cancelled, cutoff=at)
    prior, prior_cut = observed.events(db, params, cancelled, cutoff=compare)
    after = _states(db, rows, at, cancelled)
    before = _states(db, prior, compare, cancelled)
    keys = {e["id"] for e in rows if e["hi"] <= at}
    previous = {e["id"] for e in prior if e["hi"] <= compare}
    present, issues = observed.projection(db, {e["id"] for e in rows}, cancelled)
    links = {edge for edge in present if edge[0] in keys and edge[1] in keys}
    old_links, _ = observed.projection(db, previous, cancelled)
    diff = _difference(before, after, old_links, links)
    diff.update(events_added=sorted(keys - previous), events_removed=sorted(previous - keys))
    start = min(e["lo"] for e in rows) if rows and truncated else default_start
    return dict(at=at, compare_at=compare, first=first, last=last, observed=len(rows),
                previous_observed=len(prior), truncated=truncated or prior_cut, prior_truncated=prior_cut,
                current_truncated=truncated, uncertain=sum(e["lo"] != e["hi"] for e in rows),
                boundary=sum(e["hi"] > at for e in rows), interpretation="observations_only",
                states=sorted(after.values(), key=lambda s: (-s["t"], s["type"], s["id"])),
                diff=diff, heatmap=_bins(rows, issues, start, at, n))
