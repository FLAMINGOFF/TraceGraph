"""Bounded read-only projections of a single immutable case snapshot."""
from __future__ import annotations

import hashlib
import json

from . import graph, store
from .adapters import canonical
from .cloud import _usable

MIN = -(2**63)
MAX = 2**63 - 1
MAX_CHARS = 2_000_000
TENANT_SOURCES = {"azure", "gcp", "cloudtrail", "gcp-vpc", "aws-vpc", "entra", "defender",
                  "guardduty", "k8s-pod", "k8s-audit", "plugin"}


def token(*parts):
    return hashlib.sha256(canonical(parts).encode()).hexdigest()


def source_scope(e):
    """Protect unscoped cloud observations from a join on equal host strings."""
    scope = e["meta"].get("scope")
    if not scope and e["kind"] in TENANT_SOURCES:
        scope = e["id"]
    return canonical([e["kind"], scope])


def actor_key(e):
    if not _usable(e["actor"]):
        return None
    return (source_scope(e), e["host"], e["actor"])


def principal_key(e):
    m = e["meta"]
    if _usable(m.get("scope")) and _usable(m.get("principal")):
        return (m["scope"], m["principal"])
    return None


def host_filter(host):
    if host is None:
        return "", ()
    if not isinstance(host, str) or not host.strip() or len(host) > 4096:
        raise ValueError("INVALID_HOST")
    return " AND host=?", (host,)


def events(db, params, cancelled, *, cutoff=None):
    """Newest events first for capping, chronological order for consumers.

    General windows require whole closed event intervals inside [start,end).
    An as-of projection also needs records that straddle the instant to
    avoid inferring an earlier state with false certainty.
    """
    store._check_cancel(cancelled)
    limit = graph.integer(params.get("limit", 500), 1, 2000)
    suffix, args = host_filter(params.get("host"))
    if cutoff is None:
        start = graph.integer(params.get("start", MIN), MIN, MAX)
        end = graph.integer(params.get("end", MAX), MIN, MAX)
        if end <= start:
            raise ValueError("INVALID_WINDOW")
        where = "t>=? AND t<? AND lo>=? AND hi<?"
        args = (start, end, start, end, *args)
    else:
        where = "lo<=?"
        args = (cutoff, *args)
    sql = f"SELECT {graph.COLUMNS},meta FROM events WHERE {where}{suffix} ORDER BY t DESC,id DESC LIMIT ?"
    rows, length, truncated = [], 0, False
    for row in db.execute(sql, (*args, limit + 1)):
        length += sum(len(x) for x in row if isinstance(x, str))
        if len(rows) >= limit or length > MAX_CHARS:
            truncated = True
            break
        event = dict(row)
        event["meta"] = json.loads(event["meta"])
        rows.append(event)
    rows.reverse()
    return rows, truncated


def batch_keys(keys):
    ordered = sorted(keys)
    for pos in range(0, len(ordered), 400):
        chunk = ordered[pos:pos+400]
        yield ",".join("?" for _ in chunk), chunk


def projection(db, keys, cancelled):
    """Induced links and issue flags, never rebuilding omitted observations."""
    links, flags = set(), {}
    for marks, chunk in batch_keys(keys):
        store._check_cancel(cancelled)
        for src, dst, kind in db.execute(f"SELECT src,dst,kind FROM edges WHERE dst IN ({marks})", chunk):
            if src in keys:
                links.add((src, dst, kind))
        for eid, code in db.execute(f"SELECT event_id,code FROM issues WHERE event_id IN ({marks})", chunk):
            flags.setdefault(eid, set()).add(code)
    return links, flags
