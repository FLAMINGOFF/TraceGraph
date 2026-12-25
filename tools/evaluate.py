"""Repeatable synthetic ablations for normalized replay, without real logs.

Run from the project root: python3 tools/evaluate.py --split holdout
"""
from __future__ import annotations

import argparse
import hashlib
import json
from math import ceil
from pathlib import Path
import platform
from random import Random
from statistics import median
import sys
from time import perf_counter
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph.replay import replay  # noqa: E402

SPLITS = {"dev": range(10), "holdout": range(100, 110)}
FAULTS = ("clean", "drop01", "drop05", "drop10", "dup05", "shuffle", "clock", "tie")
METHODS = ("time", "unversioned", "versioned")
CASES = 40
BUDGET = dict(max_events=30, max_hops=6, direction="backward")


def row(uid, t, op, actor, obj, host):
    return dict(id=uid, t=t, op=op, actor=actor, object=obj, host=host, pid=101)


def scenario(seed, trial):
    """Ten independent records per scene. Return hidden role keys separately."""
    rng = Random(seed * 1000 + trial)
    start = seed * 100_000 + trial * 100
    host = f"h{rng.randrange(16)}"
    actors = [f"p{n}" for n in rng.sample(range(1_000_000), 8)]
    files = [f"f{n}" for n in rng.sample(range(1_000_000), 5)]
    # (relative second, action, actor slot, object slot). Slots refer only
    # to this scene. Input event IDs carry no role or scene labels.
    shape = [
        (1, "replace", 0, 0),   # superseded version
        (5, "replace", 1, 0),   # writer
        (rng.choice([4, 7]), "replace", 2, 3),  # distractor
        (10, "read", 3, 0),
        (12, "replace", 4, 0),  # later overwrite
        (14, "replace", 3, 1),
        (rng.choice([13, 16]), "replace", 5, 4),
        (19, "read", 6, 1),
        (20, "read", 7, 4),    # irrelevant branch
        (22, "replace", 6, 2), # anchor
    ]
    keys = [f"{rng.getrandbits(128):032x}" for _ in shape]
    rows = [row(k, start + dt, op, actors[a], files[f], host)
            for k, (dt, op, a, f) in zip(keys, shape)]
    return rows, keys, dict(BUDGET, start=start, end=start+30, seed=keys[9])


def reference(keys, omitted, fault):
    """Backward paths enumerated from the generation template only."""
    expected = set()
    unknown = False
    for src, dst, kind in [(7, 9, "actor"), (5, 7, "version"),
                           (3, 5, "actor"), (1, 3, "version")]:
        if src == 1:
            if fault == "tie":
                unknown = True
                break
            if src in omitted or fault == "clock":
                src = 0  # Earlier version is the only visible one.
        if src in omitted:
            unknown = kind == "version"
            break
        expected.add((keys[src], keys[dst], kind))
    return expected, unknown


def perturb(rows, rng, fault, omitted, repeated):
    observed = [e.copy() for i, e in enumerate(rows) if i not in omitted]
    if fault == "clock":
        observed[1]["t"] += 6  # time appears later than the read
    elif fault == "tie":
        observed[1]["t"] = observed[3]["t"]
    elif fault == "dup05":
        observed.extend(rows[i].copy() for i in repeated)
    elif fault == "shuffle":
        rng.shuffle(observed)
    return observed


def baseline(rows, query, method):
    """Use identical actor continuity; vary only the file-link rule."""
    unique = {r["id"]: r for r in rows if query["start"] <= r["t"] < query["end"]}
    seen = {query["seed"]}
    layer = set(seen)
    links = set()
    issues = []
    # The template has <= 10 unique events, fewer than the shared budget.
    assert len(unique) <= query["max_events"]
    for _ in range(query["max_hops"]):
        next_layer = set()
        for target in layer:
            r = unique[target]
            prior = [p for p in unique.values() if p["host"] == r["host"] and p["t"] < r["t"]]
            prev = [p for p in prior if p["actor"] == r["actor"]]
            if prev:
                src = max(prev, key=lambda p: p["t"])["id"]
                links.add((src, target, "actor"))
                next_layer.add(src)
            if r["op"] != "read":
                continue
            writes = [p for p in prior if p["op"] == "replace"]
            if method == "time":
                writes = sorted(writes, key=lambda p: p["t"])[-1:]
            else:
                writes = [p for p in writes if p["object"] == r["object"]]
            if not writes:
                issues.append(target)
            for p in writes:
                links.add((p["id"], target, "version"))
                next_layer.add(p["id"])
        layer = next_layer - seen
        seen.update(layer)
        if not layer:
            break
    return dict(links=links, events=seen, issues=issues, truncated=False)


def ratio(n, d):
    return round(n / d, 6) if d else None


def score(seed, fault, method):
    rng = Random(seed + 1_000_000)
    # Anchors are protected. Deletion rates use all 400 original records.
    loss = int(fault[-2:]) if fault.startswith("drop") else 0
    removed = set(rng.sample(range(CASES * 9), CASES * 10 * loss // 100))
    repeated = set(rng.sample(range(CASES * 10), CASES // 2))
    digest = hashlib.sha256()
    counts = {kind: dict(tp=0, returned=0, visible=0, latent_tp=0, latent=0)
              for kind in ("version", "actor")}
    unknown = truncated = reviewed = insertion_errors = 0
    timings = []
    for trial in range(CASES):
        rows, keys, q = scenario(seed, trial)
        missing = {i for i in range(9) if trial * 9 + i in removed}
        dup = [i for i in range(10) if trial * 10 + i in repeated]
        data = perturb(rows, rng, fault, missing, dup)
        digest.update(json.dumps([q, data], sort_keys=True, separators=(",", ":")).encode())
        then = perf_counter()
        result = replay(data, q) if method == "versioned" else baseline(data, q, method)
        timings.append((perf_counter() - then) * 1000)
        # Keep hidden references out of both engine and baseline inputs.
        visible, unresolved = reference(keys, missing, fault)
        latent, _ = reference(keys, set(), "clean")
        links = {tuple(e) for e in result["links"]}
        if method == "versioned" and (links != visible or bool(result["issues"]) != unresolved):
            raise AssertionError(f"Evidence mismatch at {seed}/{fault}/{trial}")
        unknown += bool(result["issues"])
        reviewed += len(result["events"])
        truncated += result["truncated"]
        insertion_errors += sum(e[2] == "version" for e in links - visible)
        for kind, c in counts.items():
            for label, edges in [("tp", links & visible), ("returned", links),
                                 ("visible", visible), ("latent_tp", links & latent),
                                 ("latent", latent)]:
                c[label] += sum(e[2] == kind for e in edges)
    for c in counts.values():
        c.update(precision=ratio(c["tp"], c["returned"]), recall=ratio(c["tp"], c["visible"]),
                 latent_recall=ratio(c["latent_tp"], c["latent"]))
    return dict(seed=seed, fault=fault, method=method, input_sha256=digest.hexdigest(),
                queries=CASES, edges=counts, unsupported_versions=insertion_errors,
                unknown_queries=unknown, unknown_rate=ratio(unknown, CASES),
                truncated_queries=truncated, truncation_rate=ratio(truncated, CASES),
                review_events=reviewed, p95_ms=round(sorted(timings)[ceil(.95*CASES)-1], 4))


def evaluate(split):
    samples = []
    summary = []
    tracemalloc.start()
    start = perf_counter()
    for fault in FAULTS:
        for method in METHODS:
            batch = [score(seed, fault, method) for seed in SPLITS[split]]
            samples.extend(batch)
            metrics = {}
            for key in ("unsupported_versions", "unknown_rate", "truncation_rate",
                        "review_events", "p95_ms", "precision", "recall", "latent_recall"):
                vals = [r.get(key, r["edges"]["version"].get(key)) for r in batch]
                if None not in vals:
                    metrics[key] = [min(vals), median(vals), max(vals)]
            summary.append(dict(method=method, fault=fault, min_median_max=metrics))
    elapsed = perf_counter() - start
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return dict(split=split, seeds=list(SPLITS[split]), cases_per_seed=CASES,
                cases_evaluated=len(samples) * CASES, elapsed_s=round(elapsed, 3),
                peak_traced_bytes=peak, summary=summary, samples=samples)


def scale(n):
    """One cold in-memory projection. Includes generation, no disk or UI."""
    start = perf_counter()
    rows = []
    digest = hashlib.sha256()
    for i in range(n):
        # Hot object, long-lived actor and many infrequent hosts.
        item = row(f"e{i}", i, "replace" if i % 2 == 0 else "read",
                   f"worker{i % 16}", f"object{(i // 2) % 1000}" if i % 10 < 6 else "hot",
                   f"h{(i // 2) % 500}" if i % 10 < 6 else "primary")
        rows.append(item)
        digest.update(json.dumps(item, separators=(",", ":")).encode())
    ready = perf_counter()
    result = replay(rows, dict(BUDGET, seed=f"e{n-1}", start=0, end=n, max_events=300))
    finish = perf_counter()
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss_bytes = peak if sys.platform == "darwin" else peak * 1024
    except ImportError:
        rss_bytes = None
    return dict(rows=n, generation_s=round(ready-start, 3), input_sha256=digest.hexdigest(),
                projection_s=round(finish-ready, 3), peak_rss_bytes=rss_bytes,
                events_returned=len(result["events"]), links_returned=len(result["links"]),
                truncated=result["truncated"])


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--split", choices=SPLITS, default="holdout")
    group.add_argument("--scale", type=int, help="number of rows in a single cold replay")
    args = parser.parse_args()
    if args.scale is not None and args.scale < 1:
        parser.error("scale must be positive")
    outcome = scale(args.scale) if args.scale else evaluate(args.split)
    print(json.dumps(dict(python=platform.python_version(), os=platform.system(),
                          machine=platform.machine(), **outcome), allow_nan=False))


if __name__ == "__main__":
    main()
