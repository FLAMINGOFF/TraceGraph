"""Profile eCAR behavior continuously, with no timeline or host crossing reset pages."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from itertools import groupby
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import adaptive, store
from tools.review_labels import verify


def projection(cursor):
    while rows:=cursor.fetchmany(1000):
        yield from adaptive.project([dict(r) for r in rows])


def blocks(rows):
    block = []
    high = None
    for _, row in rows:
        if block and row[0] > high:
            yield block
            block = []
        high = max(row[1], high) if block else row[1]
        if len(block) >= 16384:
            raise ValueError("COHORT_BUDGET")
        block.append(row)
    if block:
        yield block


def measure(rows):
    total = Counter()
    peak = largest = 0
    for _, subject in groupby(rows, key=lambda r: r[0]):
        learner, graph = adaptive.OnlineSAGE(), adaptive.BehaviorGraph()
        total["hosts"] += 1
        for block in blocks(subject):
            learner.observe(graph, block)
            values = graph.step(block)
            total["projected"] += len(block)
            total["online_sage_scored"] += len(learner.values)
            total["adaptive_scored"] += len(values)
            total["adaptive_ood"] += sum(e["support"]==0 for e in values.values())
            learner.values.clear()
            peak = max(peak, len(graph.weights))
            largest = max(largest, len(block))
            # Keep bounded per-host graphs. Stop explicitly rather than silently
            # reverting to window-specific results when memory is exhausted.
            if peak > 131072 or graph.strength["device",] > 500000:
                raise ValueError("GRAPH_BUDGET")
        total["online_sage_novel"] += learner.novel
        total["online_sage_excess"] += learner.excess
    return dict(total, peak_contexts=peak, largest_cohort=largest)


def run(root, case, snapshot=None):
    sid = snapshot or store.current(root, case)
    verify(root, case, sid)
    with closing(store.open_snapshot(root, case, sid)) as db:
        observed, ecar = db.execute("SELECT count(*),sum(kind='ecar') FROM events").fetchone()
        if not observed or ecar != observed:
            raise ValueError("EXPECTED_ECAR")
        cursor = db.execute("SELECT id,kind,t,lo,hi,op,host,actor,meta FROM events ORDER BY host,lo,hi,id")
        result = measure(projection(cursor))
    result.update(observed=observed, unprojected=observed-result.get("projected",0),
                  method="continuous-by-host/5", labels=False, f1=None)
    for name in ("online_sage","adaptive"):
        result[name+"_coverage"] = round(result.get(name+"_scored",0)/observed,6)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--case", required=True)
    p.add_argument("--snapshot")
    try:
        print(json.dumps(run(**vars(p.parse_args())), indent=2, allow_nan=False))
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, sqlite3.Error):
        raise SystemExit("CONTINUOUS_PROFILE_UNAVAILABLE") from None
