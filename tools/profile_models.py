"""Measure model eligibility on an authorized snapshot, without labels or identifiers."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph import graph, research, store, adaptive, adaptive_structure  # noqa: E402
from tracegraph.graph_models import Graph, CATALOG as NAMES  # noqa: E402
from tracegraph.model_v4 import activity_scores, transition_scores  # noqa: E402


def profile(root, case, snapshot, *, size=2000, batches=1, family="all", start=-(2**63), end=2**63-1):
    graph.integer(size, 1, 2000)
    graph.integer(batches, 1, 500)
    if family not in ("all", "sage"):
        raise ValueError("INVALID_ALGORITHM")
    selected = ("sage", "sage4") if family == "sage" else tuple(NAMES)
    graph.integer(start, -(2**63), 2**63 - 2)
    graph.integer(end, start+1, 2**63 - 1)
    info = store.manifest(root, case, store._token(snapshot))
    if info["rules"] != graph.RULESET or info["parser"] != store.PARSER:
        raise ValueError("INVALID_VERSION")
    store.verify_index(root, case, snapshot)
    for source in info["sources"]:
        path = store._source_path(store._case(root, case), source["sha256"])
        if store._file_hash(path) != source["sha256"]:
            raise ValueError("EVIDENCE_CHANGED")
    eligible = {name: 0 for name in selected}
    flagged = eligible.copy()
    context = Counter()
    edges = recognized = connected = observed = pages = 0
    with closing(store.open_snapshot(root, case, snapshot)) as db:
        cursor = db.execute("""SELECT id,t,op,lo,hi,host,actor,kind FROM events WHERE lo>=? AND hi<?
                            ORDER BY t,id LIMIT ?""", (start, end, size*batches+1))
        for _ in range(batches):
            rows = [dict(r) for r in cursor.fetchmany(size)]
            if not rows:
                break
            pages += 1
            observed += len(rows)
            ids = {r["id"] for r in rows}
            links = []
            for key in sorted(ids):
                for src, relation in db.execute("SELECT src,kind FROM edges WHERE dst=?", (key,)):
                    if src in ids:
                        links.append([src, key, relation])
                        if len(links) > 6000:
                            raise ValueError("EDGE_BUDGET")
            g = Graph(rows, links)
            edges += len(g.edges)
            recognized += len(g.ids)
            connected += len(g.active)
            neural = dict(scores={}, novel=0, excess=0)
            behavior, values = adaptive.evaluate(rows, db, neural=neural)
            context["online_sage_scored"] += len(neural["scores"])
            context["online_sage_novel"] += neural["novel"]
            context["online_sage_excess"] += neural["excess"]
            context["adaptive_scored"] += len(values)
            context["adaptive_ood"] += behavior["ood"]
            structural = adaptive_structure.summary(g)
            context["structural_scored"] += structural["scored"]
            context["structural_above_synthetic_cut"] += structural["flagged"]
            prior = set(transition_scores(rows, db))
            context["transition_scored"] += len(prior)
            local = set(activity_scores(rows, db))
            context["peer_scored"] += len(local)
            for name in selected:
                predictor, threshold = research.ready(name)
                values = research.percentages(predictor, g)
                flagged[name] += sum(v > threshold for v in values.values())
                predictions = set(values)
                eligible[name] += len(predictions)
                if name in ("sage", "sage4"):
                    context[name+"_or_transition"] += len(prior | predictions)
                    context[name+"_or_peer"] += len(local | predictions)
                    context[name+"_peer_only"] += len(local - predictions)
        limited = cursor.fetchone() is not None
    return dict(training=research.TRAINING, labels=False, pages=pages, page_size=size, truncated=limited,
                observed=observed, recognized=recognized, connected=connected, within_page_pairs=edges,
                auxiliary_activity=dict(context), extended_training=research.EXTENDED_TRAINING,
                scored=eligible, above_synthetic_cut=flagged, abstained={k: observed-n for k, n in eligible.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--size", type=int, default=2000)
    parser.add_argument("--batches", type=int, default=1)
    parser.add_argument("--family", choices=("all", "sage"), default="all")
    parser.add_argument("--start", type=int, default=-(2**63))
    parser.add_argument("--end", type=int, default=2**63-1)
    print(json.dumps(profile(**vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, OverflowError, sqlite3.Error):
        raise SystemExit("MODEL_PROFILE_UNAVAILABLE") from None
