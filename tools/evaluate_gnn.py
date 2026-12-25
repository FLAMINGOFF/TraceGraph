"""Synthetic stress test. No real telemetry, data leakage or threat labels."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
from random import Random
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph import analytics_gnn as gnn


def scene(rng):
    """Generate a variable-depth handoff with unrelated read-only leaves."""
    roles = ["create", "read"]
    for _ in range(rng.randint(2, 5)):
        if rng.random() < 0.5:
            roles.extend(("replace", "read"))
        roles.extend(("send", "bro", "receive", "replace", "read"))
    roles.append(rng.choice(["partial", "replace"]))
    links = [(i, i+1, "synthetic") for i in range(len(roles)-1)]
    for i in range(len(roles)):
        if roles[i] == "replace" and rng.random() < 0.6:
            links.append((i, len(roles), "synthetic"))
            roles.append("read")
    # Random labels prevent ordinal tie-breaking from exploiting scenario roles.
    labels = rng.sample(range(10_000), len(roles))
    ops = dict(zip(labels, roles))
    graph = [(labels[i], labels[j], rel) for i, j, rel in links]
    first = rng.choice(labels)
    second = rng.choice([i for i in labels if ops[i] != ops[first]])
    changed = dict(ops)
    changed[first], changed[second] = changed[second], changed[first]
    return ops, changed, graph, {first, second}


def run(seed):
    rng = Random(seed)
    recovered, rarity, clean_flags, clean_count = 0, 0, 0, 0
    stream = hashlib.sha256()

    def top2(scores, target):
        return len(target.intersection(sorted(scores, key=lambda key: (-scores[key], key))[:2]))

    for _ in range(50):
        ops, changed, graph, target = scene(rng)
        stream.update(json.dumps([ops, changed, graph, sorted(target)], sort_keys=True).encode())
        normal = gnn.novelty(ops, graph)
        scores = gnn.novelty(changed, graph)
        frequencies = Counter(changed.values())
        recovered += top2(scores, target)
        rarity += top2({key: -frequencies[op] for key, op in changed.items()}, target)
        clean_flags += sum(score >= 80 for score in normal.values())
        clean_count += len(normal)
    return dict(seed=seed, input_sha256=stream.hexdigest(), changed=100, gnn_hits=recovered,
                rarity_hits=rarity, unmodified=clean_count, unmodified_high_score=clean_flags)


if __name__ == "__main__":
    samples = [run(seed) for seed in range(100, 110)]
    metrics = {}
    for k in ("gnn_hits", "rarity_hits", "unmodified", "unmodified_high_score"):
        v = [row[k] for row in samples]
        metrics[k] = dict(total=sum(v), minimum=min(v), maximum=max(v), median=median(v))
    print(json.dumps(dict(model=gnn.MODEL, metrics=metrics, samples=samples), sort_keys=True))
