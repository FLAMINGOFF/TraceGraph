"""Offline investigation aids. All findings refer to existing snapshot events."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
import hashlib

from . import analytics_gnn, analytics_sigma, graph

VERSION = "tracegraph.analysis/1"
_BASE = {"actor": 40, "create": 85, "version": 90, "network": 80}
_FIELDS = "id,t,lo,hi,host,actor,pid,object,op,origin_id,kind,meta"


def calibrate(anchors):
    """Additive clock proposal for one sensor in microseconds. Never mutates timestamps."""
    if not isinstance(anchors, list) or not 1 <= len(anchors) <= 64:
        raise ValueError("INVALID_ANCHORS")
    offsets = []
    for row in anchors:
        if (type(row) is not dict or set(row) != {"observed_us", "reference_us"}
                or any(type(n) is not int or abs(n) >= 2**53 for n in row.values())):
            raise ValueError("INVALID_ANCHORS")
        delta = row["reference_us"] - row["observed_us"]
        if abs(delta) > 86_400_000_000:
            raise ValueError("INVALID_ANCHORS")
        offsets.append(delta)
    offsets.sort()
    size = len(offsets)
    median = (offsets[(size-1)//2] + offsets[size//2]) // 2
    return {"offset_us": median, "uncertainty_us": max(abs(x - median) for x in offsets),
            "count": size, "single_anchor": size == 1}


def _fingerprint(rules):
    return hashlib.sha256(rules.encode()).hexdigest() if rules is not None else VERSION + "/builtin"


def scan(db, rules=None, *, offset=0, limit=1000):
    """Apply rules to a stable page of observed events, including disconnected ones."""
    compiled = analytics_sigma.compile_rules(rules)
    graph.integer(offset, 0, 2**31-1)
    graph.integer(limit, 1, 10000)
    hits, count, next_offset = [], 0, None
    cursor = db.execute(f"SELECT {_FIELDS} FROM events ORDER BY t,id LIMIT ? OFFSET ?", (limit+1, offset))
    for row in cursor:
        if count == limit:
            next_offset = offset + count
            break
        page_hits = analytics_sigma.findings(row, compiled)
        if len(hits) + len(page_hits) > 2048:
            next_offset = offset + count
            break
        hits.extend(page_hits)
        count += 1
    return dict(findings=hits, scanned=count, next_offset=next_offset, ruleset=_fingerprint(rules))


def _score_edges(rows, links, gaps):
    scores = []
    for src, dst, kind in links:
        if src not in rows or dst not in rows or kind not in _BASE or rows[src]["hi"] >= rows[dst]["lo"]:
            raise ValueError("INVALID_TRACE")
        reasons, score = [kind], _BASE[kind]
        if any(rows[i]["hi"] != rows[i]["lo"] for i in (src, dst)):
            reasons.append("uncertain_interval")
            score -= 10
        if src in gaps or dst in gaps:
            reasons.append("unresolved")
            score -= 15
        scores.append(dict(src=src, dst=dst, kind=kind, score=score, reasons=reasons))
    return scores


def _paths(events, scores, seed, direction):
    """Topological widest paths, one per reachable leaf. Never traverse context."""
    backward = direction == "backward"
    adjacency = defaultdict(list)
    for edge in scores:
        src, dst = edge["src"], edge["dst"]
        if backward:
            src, dst = dst, src
        if src in events and dst in events:
            adjacency[src].append((dst, edge["score"], edge["kind"]))
    best, previous, leaves = {seed: (100, 0, 0)}, {}, []
    order = sorted(events, key=lambda i: (events[i]["t"], i), reverse=backward)
    for key in order:
        if key not in best:
            continue
        if not adjacency[key] and key != seed:
            leaves.append(key)
        quality, negative_candidates, depth = best[key]
        for dst, score, kind in adjacency[key]:
            candidate = min(quality, score), negative_candidates - (kind == "actor"), depth + 1
            if dst not in best or candidate > best[dst]:
                best[dst] = candidate
                previous[dst] = key, kind
    paths = []
    for leaf in sorted(leaves, key=lambda i: (*(-v for v in best[i]), i))[:24]:
        score, negative_candidates, _ = best[leaf]
        ids, kinds = [leaf], []
        while ids[-1] != seed:
            parent, kind = previous[ids[-1]]
            ids.append(parent)
            kinds.append(kind)
        if not backward:
            ids.reverse()
            kinds.reverse()
        paths.append(dict(event_ids=ids, relations=kinds, score=score, candidates=-negative_candidates))
    return paths, len(leaves)


def _ranking(db, events, links, gaps, hits, gnn):
    cutoff = min(row["lo"] for row in events.values())
    # Only earlier observations contribute to the baseline, in a fixed-size sample.
    cursor = db.execute("""SELECT kind,op,hi FROM events WHERE t < ?
                           ORDER BY t DESC,id DESC LIMIT 4096""", (cutoff,))
    counts, totals = Counter(), Counter()
    for kind, op, high in cursor:
        if high < cutoff:
            counts[kind, op] += 1
            totals[kind] += 1
    levels = {}
    for hit in hits:
        event = hit["event_id"]
        levels[event] = max(levels.get(event, 0), (5, 15, 30, 50, 65)[analytics_sigma.LEVELS.index(hit["level"])])
    degrees = Counter(i for src, dst, _ in links for i in (src, dst))
    bursts, windows = set(), defaultdict(deque)
    for key in sorted(events, key=lambda i: (events[i]["t"], i)):
        row = events[key]
        if row["actor"] is None:
            continue
        q = windows[row["kind"], row["host"], row["actor"]]
        while q and row["t"] - events[q[0]]["t"] > 1_000_000:
            q.popleft()
        q.append(key)
        if len(q) >= 10:
            bursts.add(key)
    anomaly = analytics_gnn.novelty({k: row["op"] for k, row in events.items()}, links) if gnn else {}
    out = []
    for key, row in events.items():
        score = 0
        reasons = []
        if key in levels:
            reasons.append("rule_match")
            score += levels[key]
        count, total = counts[row["kind"], row["op"]], totals[row["kind"]]
        if total < 50:
            reasons.append("baseline_limited")
        elif (count + 1) / (total + 1) < 0.02:
            reasons.append("rare_operation")
            score += 25
        if key in bursts:
            reasons.append("burst")
            score += 20
        if degrees[key] >= 4:
            reasons.append("graph_hub")
            score += 10
        if key in gaps:
            reasons.append("unresolved")
            score += 10
        if anomaly.get(key, 0) >= 80:
            score += 15
            reasons.append("gnn_novelty")
        out.append(dict(event_id=key, score=min(score, 100), reasons=reasons or ["ordinary"],
                        gnn_score=anomaly.get(key), baseline_count=total, operation_count=count))
    return sorted(out, key=lambda r: (-r["score"], r["event_id"]))


def _groups(events, links):
    """Fold same-host, same-actor operations within a second. Retain all edge indices."""
    bucket, groups, members = {}, [], {}
    for event in sorted(events.values(), key=lambda e: (e["t"], e["id"])):
        identity = event["kind"], event["host"], event["actor"], event["op"]
        if event["actor"] is None:
            # Never group unknown actors as if they were a single identity.
            identity += (event["id"],)
        if identity not in bucket or event["t"] - bucket[identity][0] > 1_000_000:
            group = dict(id=f"G{len(groups)+1}", op=event["op"], event_ids=[])
            bucket[identity] = event["t"], group
            groups.append(group)
        group = bucket[identity][1]
        group["event_ids"].append(event["id"])
        members[event["id"]] = group["id"]
    indices = defaultdict(list)
    for index, (src, dst, kind) in enumerate(links):
        indices[members[src], members[dst], kind].append(index)
    folded = [dict(src=a, dst=b, kind=k, link_indices=lst) for (a, b, k), lst in indices.items()]
    return groups, folded


def analyze(db, trace, *, rules=None, gnn=False, anchors=None, seed=None, direction="backward"):
    """Analyze a server-generated trace on the same pinned, read-only connection."""
    if type(gnn) is not bool or direction not in ("forward", "backward"):
        raise ValueError("INVALID_QUERY")
    compiled = analytics_sigma.compile_rules(rules)
    calibration = calibrate(anchors) if anchors is not None else None
    ids = [r["id"] for r in trace["events"]]
    all_ids = ids + [r["id"] for r in trace["context"]]
    if not ids or len(all_ids) > 4000 or len(trace["links"]) > 6000:
        raise ValueError("INVALID_TRACE")
    if seed is None:
        seed = ids[-1] if direction == "backward" else ids[0]
    rows = {}
    for start in range(0, len(all_ids), 400):
        batch = all_ids[start:start+400]
        marks = ",".join("?" * len(batch))
        for row in db.execute(f"SELECT {_FIELDS} FROM events WHERE id IN ({marks})", batch):
            rows[row["id"]] = row
    if len(rows) != len(all_ids) or seed not in ids:
        raise ValueError("INVALID_TRACE")
    events = {i: rows[i] for i in ids}
    findings = [hit for row in events.values() for hit in analytics_sigma.findings(row, compiled)]
    gaps = {issue.split(":", 1)[1] for issue in trace["issues"]}
    edge_scores = _score_edges(rows, trace["links"], gaps)
    paths, count = _paths(events, edge_scores, seed, direction)
    active = [link for link in trace["links"] if link[0] in events and link[1] in events]
    ranking = _ranking(db, events, active, gaps, findings, gnn)
    groups, folded = _groups(rows, trace["links"])
    return dict(version=VERSION, findings=findings, ruleset=_fingerprint(rules), ranking=ranking,
                paths=paths, path_count=count, edge_scores=edge_scores, groups=groups, group_links=folded,
                model=analytics_gnn.MODEL if gnn else None, calibration=calibration,
                truncated=bool(trace["truncated"] or len(paths) < count))
