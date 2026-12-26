"""Prequential profiles across physical read pages in a pinned, scoped snapshot.

Only whole intervals in [start,end) contribute metrics. Optional warm-up also
requires whole, strictly earlier intervals. No persistent or cross-run memory.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
import sqlite3

from tracegraph import adaptive, store
from tracegraph.observed import MIN, MAX
from tools.review_labels import verify


def _cohorts(rows):
    pending = []
    high = None
    for _, row, page, warm in rows:
        if pending and row[0] > high:
            yield pending
            pending = []
        if len(pending) >= 16384:
            raise ValueError("COHORT_BUDGET")
        high = max(high, row[1]) if pending else row[1]
        pending.append((row, page, warm))
    if pending:
        yield pending


def _cursor(db, start, end, warmup, host, kind, scope):
    if not (all(type(t) is int for t in (warmup, start, end)) and MIN <= warmup <= start < end <= MAX):
        raise ValueError("INVALID_WINDOW")
    # Keep the established half-open window semantics, also for uncertain times.
    where = ["((lo>=? AND hi<?) OR (lo>=? AND hi<?))"]
    args = [warmup, start, start, end]
    for field, value in [("host", host), ("kind", kind), ("json_extract(meta,'$.scope')", scope)]:
        if value is not None:
            if not isinstance(value, str) or not value.strip() or len(value) > 4096:
                raise ValueError("INVALID_SOURCE_FILTER")
            where.append(field+"=?")
            args.append(value)
    # Source, scope and host are the grouping keys used by adaptive.project.
    # Sort before any pagination. A page boundary is not a training boundary.
    return db.execute("SELECT id,t,lo,hi,kind,host,actor,op,meta FROM events WHERE "+" AND ".join(where)+
                      " ORDER BY host,kind,json_quote(json_extract(meta,'$.scope')),lo,hi,id", args)


def profile(db, *, start=MIN, end=MAX, warmup=None, host=None, kind=None, scope=None, page_size=1000):
    if type(page_size) is not int or not 1 <= page_size <= 2000:
        raise ValueError("INVALID_PAGE_SIZE")
    cursor = _cursor(db, start, end, warmup if warmup is not None else start, host, kind, scope)
    total = Counter()
    stream = sha256()

    def rows():
        while page := cursor.fetchmany(page_size):
            total["pages"] += 1
            events = [dict(r) for r in page]
            for event in events:
                total["warmup" if event["hi"] < start else "observed"] += 1
            for device, row in adaptive.project(events):
                yield device, row, total["pages"], row[1] < start

    for _, subject in groupby(rows(), key=lambda item: item[0]):
        graph, model = adaptive.BehaviorGraph(), adaptive.OnlineSAGE()
        total["streams"] += 1
        for cohort in _cohorts(subject):
            items = [row for row, _, _ in cohort]
            warm = cohort[0][2]
            if any(flag != warm for _, _, flag in cohort):
                raise ValueError("WARMUP_OVERLAP")
            if cohort[-1][1] != cohort[0][1]:
                total["cross_page_cohorts"] += 1
            total["largest_cohort"] = max(total["largest_cohort"], len(items))
            prior_novel, prior_excess = model.novel, model.excess
            model.observe(graph, items)
            values = graph.step(items)
            if len(graph.weights) > 131072 or graph.strength["device",] > 500000:
                raise ValueError("GRAPH_BUDGET")
            if warm:
                total["warmup_projected"] += len(items)
            else:
                total["projected"] += len(items)
                total["adaptive_scored"] += len(values)
                total["online_sage_scored"] += len(model.values)
                total["adaptive_ood"] += sum(row["support"] == 0 for row in values.values())
                total["online_sage_novel"] += model.novel-prior_novel
                total["online_sage_excess"] += model.excess-prior_excess
                # Compare ordered score streams across page sizes without publishing
                # any event ID, device key, score vector, timestamp or source record.
                for _, _, key, _, _ in items:
                    a = values[key]["score"] if key in values else None
                    stream.update(f"{a}/{model.values.get(key)}\n".encode("ascii"))
            model.values.clear()
    metrics = {k: total[k] for k in (
        "pages", "streams", "cross_page_cohorts", "largest_cohort", "warmup", "warmup_projected",
        "observed", "projected", "adaptive_scored", "adaptive_ood", "online_sage_scored",
        "online_sage_novel", "online_sage_excess")}
    for name in ("adaptive", "online_sage"):
        metrics[name+"_coverage"] = (round(total[name+"_scored"]/total["observed"], 6)
                                    if total["observed"] else None)
    return dict(metrics, version="tracegraph.paged-history/6", page_size=page_size,
                score_digest=stream.hexdigest(), labels=False, f1=None)


def run(root, case, snapshot=None, **params):
    sid = snapshot or store.current(root, case)
    verify(root, case, sid)
    with closing(store.open_snapshot(root, case, sid)) as db:
        return profile(db, **params)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--snapshot")
    parser.add_argument("--start", type=int, default=MIN)
    parser.add_argument("--end", type=int, default=MAX)
    parser.add_argument("--warmup", type=int, help="inclusive lower bound for strictly earlier training")
    parser.add_argument("--host")
    parser.add_argument("--kind")
    parser.add_argument("--scope")
    parser.add_argument("--page-size", type=int, default=1000)
    try:
        print(json.dumps(run(**vars(parser.parse_args())), indent=2, allow_nan=False))
    except (ValueError, TypeError, RuntimeError, OSError, sqlite3.Error, KeyError, AttributeError):
        raise SystemExit("PAGED_PROFILE_UNAVAILABLE") from None
