"""Independent synthetic controls, path metrics, real-data manifests and reviewer feedback."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import csv
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
from random import Random
import sqlite3
import sys
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import adaptive, adaptive_structure, research, lab, store
from tracegraph.adapters import canonical
from tracegraph.graph_models import fit
from tools import dataset_benchmark, review_labels
from tools.develop_sage import development
from tools.sage4_study import shift

VERSION = "tracegraph.adaptive/5"


def check(value):
    if not value:
        raise ValueError("INVALID_STUDY")


def digest(data):
    return sha256(canonical(data).encode()).hexdigest()


def paths(data):
    """Closed-world benchmark, exact ordered path match and separate directed-edge overlap."""
    check(set(data) == {"complete", "truth", "predicted"} and data["complete"] is True)

    def collect(group):
        check(isinstance(group, list) and len(group) <= 10000)
        for row in group:
            check(isinstance(row, list) and 2 <= len(row) <= 64)
            check(all(isinstance(k, str) and 1 <= len(k) <= 256 for k in row))
            check(len(set(row)) == len(row))
        return set(map(tuple, group))

    def measure(left, right):
        tp, fp, fn = len(left & right), len(right-left), len(left-right)
        return dict(tp=tp, fp=fp, fn=fn, precision=round(tp/len(right), 6) if right else None,
                    recall=round(tp/len(left), 6) if left else None,
                    f1=round(2*tp/(len(left)+len(right)), 6) if left or right else None)

    def edges(rows):
        return {pair for row in rows for pair in zip(row, row[1:])}

    reference, actual = collect(data["truth"]), collect(data["predicted"])
    return dict(version=VERSION, path=measure(reference, actual),
                directed_edge=measure(edges(reference), edges(actual)))


def reliability(rows, bins=10):
    """Compare synthetic posterior estimates and known substitutions. Skip unknown labels."""
    groups = [[] for _ in range(bins)]
    for p, y in rows:
        check(0 <= p <= 1 and (type(y) is bool or y is None))
        if y is not None:
            groups[min(bins-1, int(p*bins))].append((p,y))
    n = sum(map(len, groups))
    series, weighted = [], 0.
    for i, group in enumerate(groups):
        if group:
            estimate = sum(p for p, _ in group)/len(group)
            actual = sum(y for _, y in group)/len(group)
            weighted += abs(estimate-actual)*len(group)
            series.append(dict(bin=i, count=len(group), mean=round(estimate, 6), observed=round(actual, 6)))
    return dict(bins=bins, count=n, points=series, ece=round(weighted/n, 6) if n else None,
                brier=round(sum((p-y)**2 for group in groups for p,y in group)/n,6) if n else None)


def paired(left, right, seed=9216, repetitions=999):
    """Two-sided paired randomization, swapping whole scenes, preserving abstentions."""
    check(0 < len(left)==len(right) and repetitions > 0)

    def collapse(values):
        return [(v["tp"], 2*v["tp"]+v["fp"]+v["fn"]+v["missed_positive"]) for v in values]
    l, r = collapse(left), collapse(right)
    a, b = map(sum, zip(*l))
    c, d = map(sum, zip(*r))
    if b == 0 or d == 0:
        return None
    rng = Random(seed)
    observed = 2*c/d-2*a/b
    varied = [(z-x, w-y) for (x,y),(z,w) in zip(l,r) if (x,y)!=(z,w)]
    significant = eligible = 0
    for _ in range(repetitions):
        v, n = a, b
        for dz, dw in varied:
            if rng.getrandbits(1):
                v, n = v+dz, n+dw
        if n and n < b+d:
            diff = 2*(a+c-v)/(b+d-n)-2*v/n
            eligible += 1
            significant += abs(diff) >= abs(observed)-1e-12
    return dict(delta=round(observed, 6), p=round((significant+1)/(eligible+1),6),
                permutations=eligible, method="paired-scene/uncorrected") if eligible else None


def synthetic_case(model, cases):
    trials, missed, old, posterior = [], [], [], []
    for g, truth in cases:
        trials.append(lab.tally(truth, research.percentages(model,g), model.threshold))
        missed.append(lab.tally(truth, research.percentages(model,lab._thin(g)), model.threshold))
        old.append(lab.tally(truth, research.percentages(model.branch,g), model.branch_threshold))
        # Only the HMM has a posterior. Never interpret the centered display or a
        # graph anomaly score as a probability. Only consecutive intact chains.
        if g.edges == [(i,i+1) for i in range(len(g.ids)-1)]:
            posterior.extend((p,truth[k]) for p,k in zip(model.serial.smooth(g.ops,False),g.ids))
    def overall(rows):
        counts = Counter()
        for row in rows:
            counts.update(row)
        return lab.metrics(counts)
    result = dict(graphs=len(cases), baseline=overall(old), structural=overall(trials),
                  thinned=overall(missed), confidence=lab.confidence(trials, research.FIT_SEED))
    if any(c["tp"] + c["fn"] + c["missed_positive"] for c in trials):
        result["paired_f1"] = paired(old, trials)
    if posterior:
        result["substitution_calibration"] = reliability(posterior)
    return result


def synthetic():
    model = adaptive_structure.ready()
    sources = {
        "fixed": [research.holdout(base+i) for base in lab.FIXED for i in range(16)],
        "new": [research.holdout(3100+i) for i in range(160)],
        "random_swap": [development(4100+i) for i in range(160)],
        "changed_workflow": [shift(5100+i, True) for i in range(160)],
        "valid_bursts": [shift(6100+i, False) for i in range(160)],
        "additional_changes": [shift(81000+i, True) for i in range(500)],
        "additional_valid": [shift(82000+i, False) for i in range(500)],
    }
    data = {k: synthetic_case(model,v) for k,v in sources.items()}
    return dict(version=VERSION, seed=research.FIT_SEED, grid=model.grid,
                chain_cut=model.chain_threshold, branch_cut=model.branch_threshold, results=data,
                run_digest=digest(data))


def transfer(manifest):
    """Fit on source groups only. Reuse the existing split/identity/line overlap checks."""
    (train, validation, test), identity, stats = dataset_benchmark.suite(manifest)
    model = fit("sage", train, research.FIT_SEED)
    values = sorted(p for scene in validation for p in research.percentages(model, scene).values())
    check(values)
    cut = values[ceil(.97*len(values))-1]
    by_dataset = {}
    for stat, (scene, labels) in zip([x for x in stats if x["split"]=="holdout"],test,strict=True):
        profile = stat["profile"]
        row = by_dataset.setdefault(profile, dict(groups=0, observed=0, scored=0, counts=Counter()))
        observed = research.percentages(model, scene)
        row["groups"] += 1
        row["observed"] += len(labels)
        row["scored"] += len(observed)
        row["counts"].update(lab.tally(labels,observed,cut))
    for row in by_dataset.values():
        row["metrics"] = lab.metrics(row.pop("counts"))
    return dict(version=VERSION, run_digest=identity, algorithm="sage", threshold=cut, holdout=by_dataset,
                training=sorted({row["profile"] for row in stats if row["split"]=="train"}),
                calibration=sorted({row["profile"] for row in stats if row["split"]=="calibration"}))


def tex(result):
    """Fixed English labels, internal identifiers and numeric values only."""
    lines = [r"\begin{tabular}{lrrrr}", r"Scenario & Graphs & V4 F1 & V5 F1 & V5 FPR \\", r"\hline"]
    for name, row in result["results"].items():
        def cell(v):
            return "--" if v is None else f"{v:.4f}"
        base, current = row["baseline"], row["structural"]
        values = ("--", "--") if not current["tp"]+current["fn"]+current["unscored_positive"] else (
            cell(base["f1"]), cell(current["f1"]))
        lines.append(" & ".join([name.replace("_"," "),str(row["graphs"]),*values,
                                 cell(current["false_positive_rate"])])+r" \\")
    return "\n".join([*lines,r"\end{tabular}"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_mutually_exclusive_group()
    cmd.add_argument("--paths", type=Path)
    cmd.add_argument("--manifest", type=Path)
    cmd.add_argument("--latex", action="store_true")
    args = parser.parse_args()
    if args.paths:
        result = paths(review_labels.read(args.paths))
    elif args.manifest:
        result = transfer(args.manifest)
    else:
        result = synthetic()
    print(tex(result) if args.latex else json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, OSError, KeyError, OverflowError, AttributeError, IndexError,
            RuntimeError, EOFError, csv.Error, sqlite3.Error, zlib.error):
        raise SystemExit("INVALID_STUDY") from None
