"""Sensitivity analysis. Re-infer dependencies from observations on an isolated copy."""
from __future__ import annotations

from contextlib import closing
import sqlite3

from . import graph, store

MAX_ROWS = 100_000
RANK_LIMIT = 32


def _keys(trace):
    return {e["id"] for e in trace["events"] + trace["context"]}


def _edges(trace):
    return {tuple(row) for row in trace["links"]}


def _project(source, query, dropped, offsets, cancelled):
    """Rebuild affected versions and actors, preserving all recorded conflict barriers."""
    store._check_cancel(cancelled)
    if not dropped and not offsets:
        return graph.trace(source, **query)
    with closing(sqlite3.connect(":memory:")) as temp:
        temp.row_factory = sqlite3.Row
        temp.set_progress_handler(lambda: int(cancelled()), 1000)
        temp.execute("PRAGMA temp_store=MEMORY")
        temp.executescript(store.SCHEMA)
        for name in ("events", "bridges", "conflicted_writes"):
            # Independent in-memory tables. No writes or temporary tables on the original.
            cur = source.execute("SELECT * FROM " + name)
            marks = ",".join("?" for _ in cur.description)
            temp.executemany(f"INSERT INTO {name} VALUES ({marks})", cur)
        temp.executemany("DELETE FROM events WHERE id=?", ((i,) for i in dropped))
        for host, delta in offsets.items():
            for table in ("events", "conflicted_writes"):
                cols = ["lo", "hi"] + (["t"] if table == "events" else [])
                assignment = ",".join(f"{col}={col}+?1" for col in cols)
                temp.execute(f"UPDATE {table} SET {assignment} WHERE host=?2", (delta, host))
                if temp.execute(f"SELECT 1 FROM {table} WHERE typeof(lo)!='integer' OR typeof(hi)!='integer' LIMIT 1").fetchone():
                    raise ValueError("INVALID_CLOCK")
        temp.executescript(store.INDEXES)
        graph.build_graph(temp)
        return graph.trace(temp, **query)


def evaluate(db, original, query, params, cancelled):
    removed = params.get("exclude", [])
    shifts = params.get("host_offsets", {})
    rank = params.get("rank", False)
    strict = params.get("strict", query.get("strict", False))
    if (not isinstance(removed, list) or len(removed) > 128
            or not all(isinstance(i, str) for i in removed)
            or not isinstance(shifts, dict) or len(shifts) > 64
            or type(rank) is not bool or type(strict) is not bool):
        raise ValueError("INVALID_SCENARIO")
    available = _keys(original)
    dropped = set(removed)
    if query["seed"] in dropped or not dropped <= available:
        raise ValueError("INVALID_EXCLUSION")
    for name, delta in shifts.items():
        if (not isinstance(name, str) or type(delta) is not int or abs(delta) > 86_400_000_000
                or not db.execute("SELECT 1 FROM events WHERE host=? LIMIT 1", (name,)).fetchone()):
            raise ValueError("INVALID_CLOCK")
    trial = dict(query, strict=strict)
    cap = RANK_LIMIT
    if dropped or shifts or rank:
        size = db.execute("SELECT count(*) FROM events").fetchone()[0]
        if size > MAX_ROWS or any(db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] > MAX_ROWS
                                  for name in ("bridges", "conflicted_writes")):
            raise ValueError("SCENARIO_LIMIT")
        if db.execute("SELECT page_count * page_size FROM pragma_page_count, pragma_page_size").fetchone()[0] > 256*1024**2:
            raise ValueError("SCENARIO_LIMIT")
        cap = min(RANK_LIMIT, 200_000 // max(size, 1))
    projected = _project(db, trial, dropped, shifts, cancelled)
    current = _keys(projected)
    ranking = []
    candidates = sorted(current - {query["seed"]})
    if rank:
        for key in candidates[:cap]:
            subset = _project(db, trial, dropped | {key}, shifts, cancelled)
            # Exclude the observation deliberately suppressed from its own score.
            ranking.append(dict(event_id=key, lost=len(current - _keys(subset) - {key}),
                                gained=len(_keys(subset) - current), truncated=subset["truncated"]))
    ranking.sort(key=lambda r: (-r["lost"], -r["gained"], r["event_id"]))
    return dict(before=len(available), after=len(current), added=sorted(current - available),
                removed=sorted(available - current), new_links=sorted(_edges(projected) - _edges(original)),
                lost_links=sorted(_edges(original) - _edges(projected)), ranking=ranking,
                ranked_all=rank and len(ranking) == len(candidates),
                truncated=bool(original["truncated"] or projected["truncated"] or
                               any(row["truncated"] for row in ranking) or (rank and len(candidates) > cap)),
                issues=projected["issues"], reason=projected["reason"], strict=strict,
                interpretation="sensitivity_only")
