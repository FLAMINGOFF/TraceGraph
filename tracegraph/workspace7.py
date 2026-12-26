"""Case-scoped V7 investigations. Every action is bound to a verified saved query."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from math import sqrt
import time

from . import desk, graph, observed, store


def check(ok, code="INVALID_PARAMETERS"):
    if not ok:
        raise ValueError(code)


def text(s, size=120):
    check(isinstance(s, str) and s.strip() and len(s) <= size and "\0" not in s)
    return s.strip()


def board(root, case, sid, result, p, user, write):
    base = store._case(root, case)
    rid = p["run_id"]
    entries = desk.read(base, "board7.json")
    head = entries[0]["id"] if entries else ""
    rows = [r for r in entries if r["run"] == rid and r["snapshot"] == sid]
    if write:
        check(head == p.get("head"), "STALE_REVISION")
        kind = p.get("kind", "comment")
        check(kind in ("comment", "handoff", "ack"))
        ref = p.get("event_id")
        check(any(e["id"] == ref for e in result["events"]), "INVALID_REFERENCE")
        parent = p.get("reply", "")
        prior = next((r for r in rows if r["id"] == parent and r["ref"] == ref), None)
        check(not parent or prior, "INVALID_REFERENCE")
        who = p.get("assignee", "")
        check(isinstance(who, str) and (not who or store.CASE.fullmatch(who)))
        if kind == "handoff":
            check(user and who and who != user, "INVALID_USER")
        elif who:
            raise ValueError("INVALID_USER")
        elif kind == "ack":
            check(prior and prior["kind"] == "handoff" and user and prior["assignee"] == user
                  and not any(r["reply"] == parent and r["kind"] == "ack" for r in rows),
                  "PERMISSION_DENIED")
        row = desk.append(base, "board7.json", dict(previous=head, snapshot=sid, run=rid, ref=ref,
                    user=user or "local", at=time.time_ns()//1000, reply=parent, assignee=who,
                    kind=kind, text=text(p.get("text"), 1600)), expected=head)
        rows.insert(0, row)
        head = row["id"]
    if p.get("masked", False):
        rows = [dict(r, user="", assignee="", text="") for r in rows]
    return dict(head=head, items=rows, authenticated=bool(user))


def _vector(result):
    """Anonymous operation counts, order, and two rounds of typed neighbourhood refinement."""
    events = result["events"]
    colors = {e["id"]: e["op"] for e in events}
    actions = Counter(colors.values())
    chronology, topology = Counter(), Counter()
    # Collapse overlaps to a multiset. No order imposed within a block.
    blocks, high = [], None
    for e in sorted(events, key=lambda row: row["lo"]):
        if high is None or e["lo"] > high:
            blocks.append([])
        blocks[-1].append(e["op"])
        high = e["hi"] if high is None else max(high, e["hi"])
    groups = [desk.sha(sorted(b)) for b in blocks]
    for i in range(1, len(groups)):
        chronology[desk.sha(groups[i-1:i+1])] += 1
    for depth in range(2):
        neighbours = defaultdict(list)
        for a, b, kind in result["links"]:
            if a not in colors or b not in colors:
                continue
            neighbours[a].append(("+", kind, colors[b]))
            neighbours[b].append(("-", kind, colors[a]))
        colors = {k: desk.sha([depth, v, sorted(neighbours[k])]) for k, v in colors.items()}
        topology.update(colors.values())
    return [dict(x) for x in (actions, chronology, topology)]


def similarity(a, b):
    def cosine(x, y):
        norm = sqrt(sum(i*i for i in x.values()) * sum(i*i for i in y.values()))
        return sum(v*y.get(k, 0) for k, v in x.items())/norm if norm else None
    parts = [cosine(x, y) for x, y in zip(a, b, strict=True)]
    pairs = [(x, w) for x, w in zip(parts, (.2, .3, .5)) if x is not None]
    return dict(score=round(sum(x*w for x,w in pairs)/sum(w for _,w in pairs), 5) if pairs else 0,
                actions=parts[0], order=parts[1], structure=parts[2])


def memory(root, case, sid, other_root, result, p, user, cancelled):
    action = p.get("action", "list")
    check(action in ("save", "match", "list"))
    other = p["other_case_id"] if action == "match" else case
    base = store._case(other_root if action == "match" else root, other)
    now = _vector(result)
    if action == "save":
        check(p.get("outcome") in ("unknown", "expected", "incident", "false_positive"))
        rec = dict(run=p["run_id"], snapshot=sid, version=1, vector=now,
                   outcome=p["outcome"], note=text(p.get("note"), 1200),
                   next_step=text(p.get("next_step"), 600), owner=user or "local",
                   partial=result["truncated"], at=time.time_ns()//1000)
        desk.append(base, "memory7.json", rec)
    items = []
    for entry in desk.read(base, "memory7.json"):
        store._check_cancel(cancelled)
        check(entry["version"] == 1, "INVALID_DOCUMENT")
        row = {k: entry[k] for k in ("run", "snapshot", "partial", "outcome", "at")}
        if not p.get("masked", True):
            row.update(note=entry["note"], next_step=entry["next_step"])
        row.update(similarity(now, entry["vector"]))
        row["same"] = other == case and row["run"] == p["run_id"]
        items.append(row)
    items.sort(key=lambda r: (-r["score"], -r["at"]))
    return dict(count=len(items), matches=items[:30], limited=len(items)>30,
                query_partial=result["truncated"], interpretation="similarity_only")


def _records(values, fields, limit):
    check(isinstance(values, list) and len(values) <= limit)
    for r in values:
        check(isinstance(r, dict) and set(r) == set(fields))
        for key in fields:
            if key in ("start", "end"):
                graph.integer(r[key], observed.MIN, observed.MAX)
            else:
                text(r[key], 512)
        check(r["start"] < r["end"])
    return values


def _family(e):
    action = e["meta"].get("action", "")
    if action in ("process_created", "process_exit") or action.startswith(("processes_", "memory_")):
        return "memory"
    if action == "history_visit":
        return "browser"
    if action.startswith(("fn_", "si_", "vm_", "revisions_", "mft_", "usn_", "image_", "hive_", "disk_", "raw_", "inventory_",
                          "amcache_", "shimcache_", "prefetch_", "partition_", "registry_")):
        return "disk"
    return "system"


def correlate(db, query, p, cancelled):
    """Explicit time-limited directory assertions and independent change control evidence."""
    aliases = _records(p.get("aliases", []), ("scope","principal","subject","start","end"), 512)
    changes = _records(p.get("changes", []), ("ticket","scope","host","principal","op","start","end"), 256)
    window = {k: query[k] for k in ("start", "end") if k in query}
    rows, partial = observed.events(db, dict(window, limit=2000), cancelled)
    by_account = defaultdict(list)
    for item in aliases:
        by_account[item["scope"],item["principal"]].append(item)
    segments, groups = defaultdict(list), defaultdict(list)
    by_name, coverage = defaultdict(set), Counter()
    checks, uncertain, joins = [], [], []
    def valid(r, e):
        return r["start"] <= e["lo"] and e["hi"] < r["end"]
    for e in rows:
        store._check_cancel(cancelled)
        m = e["meta"]
        acct = observed.principal_key(e)
        scope = m.get("scope")
        family = _family(e)
        coverage[family] += 1
        if scope:
            segments[scope,e["host"]].append(e)
        if acct:
            by_name[acct[1]].add(acct[0])
            names = {a["subject"] for a in by_account[acct] if valid(a, e)}
            if len(names) > 1:
                uncertain.append(e["id"])
            else:
                key = ("directory", next(iter(names))) if names else ("source", *acct)
                groups[key].append(e)
        if changes:
            # Exactly scoped evidence only. A match does not close an alert.
            hits = [c for c in changes if acct and valid(c,e) and
                    (c["scope"],c["principal"]) == acct and c["host"] == e["host"]
                    and c["op"] == (m.get("action") or e["op"])]
            state = "unknown" if not acct else "overlap" if len(hits)>1 else "covered" if hits else "outside"
            checks.append(dict(ref=e["id"], state=state, tickets=[] if p.get("masked",True) else
                               [c["ticket"] for c in hits[:8]]))
    radius = graph.integer(p.get("radius_us", 60_000_000), 0, 3_600_000_000)
    # Nearest prior cross-family observation per family, bounded by a known source scope and host.
    for members in segments.values():
        history = defaultdict(list)
        for event in sorted(members, key=lambda item: (item["hi"], item["id"])):
            history[_family(event)].append(event)
        for e in members:
            family = _family(e)
            for k, entries in history.items():
                if family == k:
                    continue
                # Intervals are closed. Never use ID ordering to break an equal-time tie.
                i = bisect_left(entries, e["lo"], key=lambda item: item["hi"]) - 1
                if i < 0 or (i > 0 and entries[i-1]["hi"] == entries[i]["hi"]):
                    continue
                old = entries[i]
                gap = e["lo"] - old["hi"]
                if gap > radius:
                    continue
                a, b = old["meta"].get("resource"), e["meta"].get("resource")
                joins.append(dict(refs=[old["id"], e["id"]], families=[k,family], gap_us=gap,
                                  basis="shared_resource" if a and a==b else "nearby", candidate=True))
    identities = []
    for key, members in groups.items():
        scopes = {e["meta"]["scope"] for e in members}
        hosts = {(e["meta"]["scope"], e["host"]) for e in members}
        identities.append(dict(basis=key[0], refs=[e["id"] for e in members[:16]], events=len(members),
                            hosts=len(hosts), scopes=len(scopes), names=len({observed.principal_key(e) for e in members})))
    identities.sort(key=lambda x: (-x["scopes"], -x["hosts"], -x["events"]))
    return dict(events=len(rows), namesakes=sum(len(v)>1 for v in by_name.values()),
                identities=identities[:100], conflicts=uncertain[:50], families=coverage,
                changes=checks[:100], counts=Counter(c["state"] for c in checks),
                artifacts=joins[:100], links=len(joins), limited=partial or len(uncertain)>50 or
                max(len(joins),len(identities),len(checks))>100 or any(x["events"]>16 for x in identities),
                window="snapshot", candidate=True)


def run(root, case, sid, other_root, db, result, query, p, user, cancelled):
    check(type(p.get("masked", True)) is bool)
    section = p["section"]
    if section == "memory":
        return memory(root, case, sid, other_root, result, p, user, cancelled)
    if section == "correlate":
        return correlate(db, query, p, cancelled)
    if section == "council":
        from .council7 import investigate
        return investigate(root, case, sid, db, result, query, p, user, cancelled)
    if section == "training":
        from .training7 import play
        return play(case, sid, p, user)
    raise ValueError("INVALID_SECTION")
