"""Run pinned public structured CSV comparisons locally. Counts and metrics only.

HDFS labels belong to blocks. BGL labels belong to observations. We never copy
a block outcome to its individual lines, even for training the optional readout.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from functools import lru_cache
from hashlib import sha256
import json
from math import exp, log1p
from pathlib import Path
from random import Random
import re

from tracegraph import g6models, lab
from tracegraph.graph_models import Graph, H, N, OPS, dot
from tools import verify_public6 as pinned
from tools.adaptive_study import digest, paired
from tools.dataset_benchmark import check, token
from .datasets import _clock, _keyword
from .study import choose, gate

VERSION = "tracegraph.public-graph/6"
PROFILES = ("hdfs", "bgl")
ROLES = ("fit", "readout", "calibration", "select", "gate", "holdout")
# Categorical slots have no semantic meaning in this experiment.
CAP = 1200


@lru_cache(maxsize=65536)
def _hdfs_clock(date, time):
    return _clock(date.zfill(6)+time.zfill(6), "%y%m%d%H%M%S")


def sources(root, profile):
    """Use supplied columns directly, without inferring missing raw text or fitting a parser."""
    records = defaultdict(list)
    dropped = 0
    if profile == "hdfs":
        for row in pinned.read(root, pinned.SOURCES[1]):
            blocks = set(re.findall(r"blk_-?\d+", row["Content"]))
            if len(blocks) != 1:
                dropped += 1
                continue
            t = _hdfs_clock(row["Date"], row["Time"])
            activity = token(row["Component"], row["Level"], _keyword(row["Content"]))
            records[blocks.pop()].append((t, activity, None))
        truth = {}
        for row in pinned.read(root, pinned.SOURCES[2]):
            key = row["BlockId"]
            if key in records:
                check(key not in truth and row["Label"] in ("Anomaly", "Normal"))
                truth[key] = row["Label"] == "Anomaly"
        check(set(records) == set(truth))
        return [(k, rows, truth[k]) for k, rows in records.items()], dropped
    check(profile == "bgl")
    for row in pinned.read(root, pinned.SOURCES[0]):
        # Preserve the provided seconds. Only use the fractional part of the
        # component clock, without inferring a timezone from its calendar fields.
        fraction = row["Time"].rsplit(".", 1)[1]
        check(fraction.isdigit() and len(fraction) <= 6)
        t = int(row["Timestamp"])*1_000_000 + int(fraction.ljust(6, "0"))
        activity = token(row["Type"], row["Component"], row["Level"], _keyword(row["Content"]))
        records[row["Node"]].append((t, activity, row["Label"] != "-"))
    return [(k, rows, None) for k, rows in records.items()], dropped


def split(units, seed):
    """50% train (30% representation, 20% readout), 10% each internal split, 20% final."""
    assignments = dict.fromkeys(ROLES)
    for key in assignments:
        assignments[key] = []
    seen = set()
    for scope, rows, label in units:
        key = int(sha256(f"{seed}/{scope}".encode()).hexdigest(), 16)
        check(key not in seen)
        seen.add(key)
        bucket = key % 10
        role = ("fit", "fit", "fit", "readout", "readout", "calibration",
                "select", "gate", "holdout", "holdout")[bucket]
        assignments[role].append((key, rows, label))
    return {k: sorted(rows) for k, rows in assignments.items()}


def graph(rows, label, vocabulary):
    # Co-timed observations have no directed relationship. Link all observations
    # in each distinct time group with the next, without breaking ties by ID.
    events, labels, slices = [], {}, defaultdict(list)
    for i, (t, activity, outcome) in enumerate(rows):
        ident = str(i)
        events.append(dict(id=ident, t=t, op=vocabulary.get(activity, OPS[-1])))
        if label is None:
            labels[ident] = outcome
        slices[t].append(ident)
    groups = [slices[t] for t in sorted(slices)]
    links = [(a, b, "peer") for left, right in zip(groups, groups[1:]) for a in left for b in right]
    return Graph(events, links), labels if label is None else {"unit": label}


def prepare(data, seed):
    assignments = split(data, seed)
    tags = Counter(tag for _, rows, _ in assignments["fit"] for _, tag, _ in rows)
    vocab = dict(zip(sorted(tags, key=lambda k: (-tags[k], k)), OPS[:-1]))
    sets, stats = {}, {}
    for name, items in assignments.items():
        total = sum(len(x) for _, x, _ in items)
        n = 0
        sets[name] = []
        for _, rows, label in items:
            # Take a deterministic hash-ordered prefix of whole training groups.
            if name == "fit" and n+len(rows) > CAP:
                break
            sets[name].append(graph(rows, label, vocab))
            n += len(rows)
        stats[name] = dict(assigned=len(items), observations=total, used_groups=len(sets[name]),
                           used_observations=n, active=sum(len(g.active) for g, _ in sets[name]),
                           positive=sum(sum(y.values()) for _, y in sets[name]),
                           unknown_activity=sum(g.ops.count(N-1) for g, _ in sets[name]))
        check(sets[name])
    check(any(g.active for g, _ in sets["fit"]))
    return sets, stats


def features(model, g, block, mode):
    """Pooled graph embedding plus observed category counts. No times, IDs or labels."""
    active = set(g.active)
    z = [model.encode(g.mean_features(i)) if i in active else [0.]*H for i in range(len(g.ids))]
    if block:
        counts = Counter(g.ops)
        bag = [log1p(counts[i]) for i in range(N)]
        mean = [sum(col)/len(col) for col in zip(*z)]
        embedding = mean+[max(col) for col in zip(*z)]+[len(active)/g.total]
        return {"unit": (bag if mode == "counts" else bag+embedding)+[1.]}
    values = {}
    for i, key in enumerate(g.ids):
        bag = [float(g.ops[i] == k) for k in range(N)]
        values[key] = (bag if mode == "counts" else bag+z[i]+[float(i in active)])+[1.]
    return values


def probability(w, x):
    return 1/(1+exp(-max(-50., min(50., dot(w, x)))))


def train_head(model, scenes, block, mode, seed):
    rows = [(x, truth[k]) for g, truth in scenes for k, x in features(model, g, block, mode).items()]
    classes = Counter(y for _, y in rows)
    check(classes[True] and classes[False])
    rng = Random(seed)
    w = [0.]*len(rows[0][0])
    for epoch in range(18):
        rng.shuffle(rows)
        lr = .045/(1+epoch*.25)
        for x, y in rows:
            delta = (probability(w, x)-y)*min(8., len(rows)/(2*classes[y]))
            for i, value in enumerate(x):
                w[i] -= lr*(delta*value+.0005*w[i])
    return w


def predict(scenes, model, head, block, mode):
    for g, labels in scenes:
        if head is None:
            scores = model.predict(g)
            if block:
                scores = {"unit": max(scores.values())} if scores else {}
        else:
            scores = {k: probability(head, x) for k, x in features(model, g, block, mode).items()}
        yield labels, scores


def threshold(rows):
    """Choose a single strict threshold maximizing calibration F1, grouping ties."""
    positives = sum(sum(y.values()) for y, _ in rows)
    values = sorted((score, y[k]) for y, scores in rows for k, score in scores.items())
    check(positives and values)
    tp = sum(bool(y) for _, y in values)
    n = len(values)
    high = (2*tp/(n+positives), -1.)
    for i, (score, y) in enumerate(values):
        tp -= y
        if i+1 == n or values[i+1][0] != score:
            high = max(high, (2*tp/(n-i-1+positives), score))
    return high[1]


def evaluate(rows, cut, detailed=False):
    counts = Counter()
    trials, pairs = [], []
    for labels, scores in rows:
        trial = lab.tally(labels, scores, cut)
        counts.update(trial)
        trials.append(trial)
        pairs.extend((value, labels[k]) for k, value in scores.items())
    result = lab.metrics(counts)
    result.update(graphs=len(rows), units=sum(len(y) for y, _ in rows), scored=len(pairs))
    if detailed:
        curve = lab.curves(pairs)
        result.update(roc_auc=curve["roc_auc"], average_precision=curve["average_precision"],
                      intervals=lab.confidence(trials, 9216, repetitions=200))
    return result, trials


def study(data, profile, seed=613):
    sets, stats = prepare(data, seed)
    train = [g for g, _ in sets["fit"]]
    block = profile == "hdfs"
    model = g6models.fit("multiview", train, 9216)
    variants = {
        "counts": (model, train_head(model, sets["readout"], block, "counts", seed)),
        "multiview": (model, None),
        "readout": (model, train_head(model, sets["readout"], block, "readout", seed)),
    }

    def scores(name, partition):
        return list(predict(sets[partition], *variants[name], block, name))

    cuts = {k: threshold(scores(k, "calibration")) for k in variants}
    selection = {k: {profile: evaluate(scores(k, "select"), cuts[k])[0]} for k in variants}
    winner = choose(selection, "counts")
    validation = {k: {profile: evaluate(scores(k, "gate"), cuts[k])[0]} for k in variants}
    decision = gate(winner, "counts", validation)
    holdout = {}
    for name in variants:
        report, trials = evaluate(scores(name, "holdout"), cuts[name], detailed=True)
        if name == "counts":
            reference = trials
        else:
            report["paired_counts"] = paired(reference, trials, seed)
        holdout[name] = report
    return dict(seed=seed, unit="block" if block else "event", splits=stats, thresholds=cuts,
                candidate=winner, selection=selection, validation=validation, decision=decision,
                holdout=holdout)


def run(root, profiles=PROFILES, seeds=(613,)):
    results = {}
    for profile in profiles:
        units, dropped = sources(root, profile)
        results[profile] = dict(dropped=dropped, runs=[study(units, profile, seed) for seed in seeds])
    return dict(version=VERSION, fit_cap=CAP, results=results, digest=digest(results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--profile", choices=PROFILES)
    parser.add_argument("--all-seeds", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.folder, (args.profile,) if args.profile else PROFILES,
                             tuple(range(613, 618)) if args.all_seeds else (613,)), indent=2, allow_nan=False))
    except (ValueError, OSError, csv.Error, KeyError, OverflowError):
        raise SystemExit("INVALID_PINNED_BENCHMARK") from None
