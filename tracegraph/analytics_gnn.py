"""A small, deterministic directed mean-aggregation GNN for optional triage.

Self labels are masked. Train only on a synthetic corpus, never on case data.
Neither training nor inference modifies the evidence graph.
"""
from __future__ import annotations

from functools import lru_cache
import math
import random

MODEL = "synthetic-neighbor-v1"
OPS = ("read", "replace", "partial", "send", "bro", "receive", "create", "flow", "other")
_WIDTH = 10


def messages(ops, links):
    """Concatenate mean one-hot incoming and outgoing neighbor operation vectors."""
    n = len(OPS)
    features = {i: [0.0] * (2 * n) for i in ops}
    for src, dst, _ in links:
        if src in ops and dst in ops:
            features[dst][OPS.index(ops[src])] += 1
            features[src][n + OPS.index(ops[dst])] += 1
    for i, x in features.items():
        inbound = sum(x[:n]) or 1
        outbound = sum(x[n:]) or 1
        features[i] = [(k, y / (inbound if k < n else outbound)) for k, y in enumerate(x) if y]
    return features


def _training_rows():
    # Frequency-weighted motifs. Each row predicts a node's operation from
    # incident neighbors. No case IDs, absolute times or future answers.
    templates = [
        ("replace", "read", "replace", "read", "replace"),
        ("replace", "read", "send", "bro", "receive", "replace"),
        ("create", "read", "replace", "read", "partial"),
        ("create", "read", "send", "bro", "receive", "partial"),
        ("receive", "replace", "read", "send", "bro"),
        ("create", "flow", "read", "replace"),
        ("read", "partial", "read", "send"),
    ]
    rows = []
    for path in templates:
        ops = dict(enumerate(path))
        edges = [(i, i + 1, None) for i in range(len(path)-1)]
        for i, vec in messages(ops, edges).items():
            rows.append((vec, OPS.index(path[i])))
    return rows


def _forward(features, weights, head):
    hidden = [math.tanh(row[-1] + sum(row[i] * x for i, x in features)) for row in weights]
    logits = [row[-1] + sum(a*b for a, b in zip(row, hidden)) for row in head]
    maximum = max(logits)
    probs = [math.exp(z - maximum) for z in logits]
    total = sum(probs)
    return hidden, [p / total for p in probs]


@lru_cache(maxsize=1)
def train():
    """Fit a directed graph convolution layer and softmax head by SGD."""
    rng = random.Random(7362)
    rows = _training_rows()
    weights = [[rng.uniform(-0.25, 0.25) for _ in range(2*len(OPS)+1)] for _ in range(_WIDTH)]
    head = [[rng.uniform(-0.25, 0.25) for _ in range(_WIDTH+1)] for _ in OPS]
    for epoch in range(60):
        rng.shuffle(rows)
        lr = 0.065 / (1 + 0.03 * epoch)
        for features, label in rows:
            hidden, delta = _forward(features, weights, head)
            delta[label] -= 1
            for j, h in enumerate(hidden):
                grad = (1 - h*h) * sum(d*w[j] for d, w in zip(delta, head))
                for k, x in features:
                    weights[j][k] -= lr * grad * x
                weights[j][-1] -= lr * grad
            for d, w in zip(delta, head):
                for j, h in enumerate(hidden):
                    w[j] -= lr * d * h
                w[-1] -= lr * d
    return tuple(map(tuple, weights)), tuple(map(tuple, head))


def novelty(operations, links):
    """Rank atypical observed node roles. Abstain on isolated or unknown nodes."""
    ops = {k: v for k, v in operations.items() if v in OPS and v != "other"}
    out = {}
    for i, features in messages(ops, links).items():
        if features:
            _, probs = _forward(features, *train())
            out[i] = round(100 * (1 - probs[OPS.index(ops[i])]), 3)
    return out
