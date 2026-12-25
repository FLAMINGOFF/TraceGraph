"""Snapshot-local temporal dependency graph. No PID, path or IP-only joins."""
from __future__ import annotations

import json
import sqlite3
from itertools import groupby
from operator import itemgetter

RULESET = "tracegraph.graph/1"
RULES = {"version": "V1.visible-replacement", "actor": "A1.adjacent-candidate",
         "create": "P1.created-instance", "network": "N1.sensor-flow"}
COLUMNS = "id,t,lo,hi,host,actor,pid,object,op,origin_id,kind"
SKEW_LIMIT = 5_000_000
SCHEMA = """
CREATE TABLE versions(writer TEXT PRIMARY KEY, file_id TEXT, host TEXT, coverage TEXT);
CREATE TABLE edges(src TEXT, dst TEXT, kind TEXT, rule TEXT,
   PRIMARY KEY(src,dst,kind)) WITHOUT ROWID;
CREATE TABLE issues(event_id TEXT, code TEXT, PRIMARY KEY(event_id,code)) WITHOUT ROWID;
"""


def _files(db, edge, flag):
    # Read/write intervals are closed. A read can see the last replacement only
    # if all earlier writes provably ended before it and no concurrent write exists.
    # Two monotone streams keep even a single very hot object's history off
    # the Python heap. Retain the last writer and the maximum older end time.
    reads = db.execute("""SELECT kind,host,object,id,lo,hi FROM events
        WHERE op='read' AND object IS NOT NULL ORDER BY kind,host,object,lo,id""")
    writes = iter(db.execute("""SELECT kind,host,object,id,lo,hi,op FROM events
        WHERE op IN ('partial','replace') AND object IS NOT NULL
        UNION ALL SELECT kind,host,object,id,lo,hi,'partial' AS op FROM conflicted_writes
        ORDER BY kind,host,object,lo,id"""))
    nxt = next(writes, None)
    for key, rows in groupby(reads, itemgetter(0, 1, 2)):
        while nxt is not None and nxt[:3] < key:
            nxt = next(writes, None)
        last = prior_hi = None
        for _, _, _, target, lo, hi in rows:
            while nxt is not None and nxt[:3] == key and nxt[4] < lo:
                if last is not None:
                    prior_hi = last[5] if prior_hi is None else max(prior_hi,last[5])
                last, nxt = nxt, next(writes,None)
            if nxt is not None and nxt[:3] == key and nxt[4] <= hi:
                flag(target, 'ambiguous_version')
            elif last is None:
                flag(target, 'missing_version')
            elif last[5] >= lo or (prior_hi is not None and prior_hi >= last[4]):
                flag(target, 'ambiguous_version')
            elif last[6] == 'partial':
                flag(target, 'partial_version')
            else:
                edge(last[3], target, 'version')


def _actors(db, edge, flag):
    records = db.execute("""SELECT kind,host,actor,id,lo,hi FROM events
        WHERE actor IS NOT NULL AND op != 'other' ORDER BY kind,host,actor,lo,id""")
    for _, rows in groupby(records, itemgetter(0, 1, 2)):
        last = pending = upper = None
        for _, _, _, cur, lo, hi in rows:
            if upper is not None and lo <= upper:
                if pending:
                    flag(pending, 'ambiguous_actor')
                flag(cur, 'ambiguous_actor')
                upper = max(upper, hi)
                last = pending = None
                continue
            if last and pending:
                edge(last, pending, 'actor')
            last, pending, upper = pending, cur, hi
        if last and pending:
            edge(last, pending, 'actor')

    # Only the first unambiguous action of a newly created instance is attached.
    creates = db.execute("""SELECT kind,host,object,id,hi FROM events WHERE op='create'
        AND actor IS NOT NULL AND object IS NOT NULL AND actor!=object ORDER BY kind,host,object""")
    for (source, host, child), group in groupby(creates, itemgetter(0, 1, 2)):
        _, _, _, creator, created = next(group)
        second = next(group, None)
        if second is not None:
            flag(creator, 'duplicate_instance')
            flag(second[3], 'duplicate_instance')
            for row in group:
                flag(row[3], 'duplicate_instance')
            continue
        observations = db.execute("""SELECT id,lo,hi FROM events
              WHERE kind=? AND host=? AND actor=? ORDER BY lo,id LIMIT 2""", (source, host, child)).fetchall()
        if observations:
            first = observations[0]
            if created >= first[1] or (len(observations) == 2 and observations[1][1] <= first[2]):
                flag(creator, 'ambiguous_creation')
            else:
                edge(creator, first[0], 'create')


def _network(db, edge, flag):
    fields = ('src_ip', 'src_port', 'dest_ip', 'dest_port', 'proto')
    for ident, lo, hi, op, metadata in db.execute(
            "SELECT id,lo,hi,op,meta FROM events WHERE op IN ('flow','send','receive')"):
        if op == 'flow':
            flag(ident, 'direction_unknown')
            continue
        props = json.loads(metadata)
        bridge = db.execute("SELECT bro_id,sensor FROM bridges WHERE event_id=? LIMIT 2", (ident,)).fetchall()
        if not bridge:
            flag(ident, 'missing_bridge')
            continue
        if len(bridge) > 1:
            flag(ident, 'ambiguous_bridge')
            continue
        bro_id, sensor = bridge[0]
        sensor = sensor or props.get('sensor')
        if not sensor or props.get('sensor', sensor) != sensor or not all(k in props for k in fields):
            flag(ident, 'incomplete_flow')
            continue
        matches = []
        for uid, left, right, raw in db.execute("""SELECT id,lo,hi,meta FROM events
                WHERE kind IN ('bro','zeek') AND object=? AND t BETWEEN ? AND ?""",
                (bro_id, lo - SKEW_LIMIT, hi + SKEW_LIMIT)):
            net = json.loads(raw)
            if net.get('sensor') != sensor or any(props[k] != net.get(k) for k in fields):
                continue
            matches.append((uid, left, right))
            if len(matches) == 2:
                break
        if len(matches) != 1:
            flag(ident, 'ambiguous_flow' if matches else 'unmatched_flow')
            continue
        uid, left, right = matches[0]
        if op == 'send' and hi < left:
            edge(ident, uid, 'network')
        elif op == 'receive' and right < lo:
            edge(uid, ident, 'network')
        else:
            flag(ident, 'clock_conflict')


def build_graph(db: sqlite3.Connection):
    """Build a fresh immutable projection from the complete conflict-free event set."""
    for ddl in SCHEMA.split(';'):
        if ddl.strip():
            db.execute(ddl)
    db.execute("CREATE INDEX flow_objects ON events(kind,object,t) WHERE kind IN ('bro','zeek')")
    db.execute("""INSERT INTO versions SELECT id,object,host,op FROM events
                   WHERE op IN ('replace','partial') AND object IS NOT NULL""")
    db.execute("""INSERT INTO issues SELECT id,'missing_object' FROM events
                   WHERE op IN ('read','partial','replace','create') AND object IS NULL""")
    db.execute("""INSERT INTO issues SELECT id,'unknown_action' FROM events WHERE op='other'""")
    db.execute("""INSERT INTO issues SELECT id,'missing_actor' FROM events
                   WHERE kind='ecar' AND actor IS NULL""")

    def edge(a, b, relation):
        db.execute("INSERT OR IGNORE INTO edges VALUES (?,?,?,?)", (a, b, relation, RULES[relation]))

    def flag(event, issue):
        db.execute("INSERT OR IGNORE INTO issues VALUES (?,?)", (event, issue))

    _files(db, edge, flag)
    _actors(db, edge, flag)
    _network(db, edge, flag)
    db.execute("CREATE INDEX backwards ON edges(dst,src,kind)")


def integer(x, low, high):
    if type(x) is not int or not low <= x <= high:
        raise ValueError('INVALID_RANGE')
    return x


def trace(db, seed, direction='backward', start=-(2**63), end=2**63-1,
          strict=False, max_hops=6, max_events=300, max_edges=600):
    """Explore indexed neighbors by depth. Only intervals wholly in the window qualify."""
    if direction not in ('backward', 'forward') or type(strict) is not bool or not isinstance(seed, str):
        raise ValueError('INVALID_QUERY')
    integer(start, -2**63, 2**63-2)
    integer(end, start+1, 2**63-1)
    integer(max_events, 1, 2000)
    integer(max_hops, 0, 100)
    integer(max_edges, 1, 6000)
    seedrow = db.execute("SELECT lo,hi FROM events WHERE id=?", (seed,)).fetchone()
    if not seedrow or seedrow[0] < start or seedrow[1] >= end:
        raise ValueError('SEED_UNAVAILABLE')
    here, there = ('src', 'dst') if direction == 'forward' else ('dst', 'src')
    only = " AND kind!='actor'" if strict else ""
    neighbors = f"""SELECT v.id,v.t,v.lo,v.hi,e.kind FROM edges e JOIN events v ON v.id=e.{there}
        WHERE e.{here}=?""" + (" AND e.kind!='actor'" if strict else "")
    selected = {seed}
    frontier = [seed]
    boundaries, issues = set(), set()
    tree = []
    reason = None
    for depth in range(max_hops + 1):
        choices = {}
        # Keep one extra unseen target to signal truncation even after pruning.
        keep = min(max_events-len(selected), max_edges-len(tree)) + 1
        for key in frontier:
            for nxt, t, lo, hi, kind in db.execute(neighbors, (key,)):
                if nxt in selected or hi < start or lo >= end:
                    continue
                if lo < start or hi >= end:
                    boundaries.add(nxt)
                    continue
                rank = (kind == 'actor', t, nxt, key, kind)
                if nxt not in choices or rank < choices[nxt]:
                    choices[nxt] = rank
                    if len(choices) >= max(2*keep, 64):
                        choices = {r[2]:r for r in sorted(choices.values())[:keep]}
        if not choices:
            break
        if depth == max_hops:
            reason = 'max_hops'
            break
        frontier = []
        for _, _, nxt, key, kind in sorted(choices.values()):
            if len(selected) >= max_events or len(tree) >= max_edges:
                reason = 'max_events' if len(selected) >= max_events else 'max_edges'
                break
            frontier.append(nxt)
            selected.add(nxt)
            tree.append((key, nxt, kind) if here == 'src' else (nxt, key, kind))
        if reason:
            break

    included, context = set(tree), set()
    for key in sorted(selected):
        for (issue,) in db.execute("SELECT code FROM issues WHERE event_id=?", (key,)):
            issues.add(f'{issue}:{key}')
        for src, kind in db.execute("SELECT src,kind FROM edges WHERE dst=?" + only, (key,)):
            if (src, key, kind) in included:
                continue
            if src not in selected:
                if kind != 'version':
                    continue
                lo, hi = db.execute("SELECT lo,hi FROM events WHERE id=?", (src,)).fetchone()
                if hi >= start:
                    if lo < start:
                        boundaries.add(src)
                    continue
            if len(included) >= max_edges:
                reason = reason or 'max_edges'
                continue
            if src not in selected:
                context.add(src)
            included.add((src, key, kind))

    rows = {k: dict(db.execute(f"SELECT {COLUMNS} FROM events WHERE id=?", (k,)).fetchone())
            for k in selected | context}
    def order(k):
        return rows[k]['t'], k
    def event_list(ids):
        return [rows[k] for k in sorted(ids, key=order)]
    links = sorted(included, key=lambda e: (order(e[0]), order(e[1]), e[2]))
    return dict(events=event_list(selected), context=event_list(context),
                links=[list(edge) for edge in links], issues=sorted(issues),
                boundaries=sorted(boundaries), truncated=reason is not None, reason=reason)
