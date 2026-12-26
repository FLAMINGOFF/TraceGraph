"""Versioned, opt-in model families. The v2 and v4 catalogues stay frozen."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from math import tanh
from random import Random
from statistics import median

from . import graph_models as base
from .graph_models import H, N, adjust, dot, softmax, transpose_dot, weights
from .g6dynamic import Dynamic

FAMILY = {
    "dynamic": "Dynamic graph transformer",
    "heterotime": "Heterogeneous temporal attention",
    "denoising": "Masked graph denoising autoencoder",
    "multiview": "Contrastive graph reconstruction",
    "consensus": "Median rank ensemble",
}
MODELS = {**base.CATALOG, **FAMILY}
WIDTH = 2*N+3


class Reconstruction:
    """Reconstruct hidden centre actions and clean directed neighbourhood features.

    The contrastive variant jointly optimizes symmetric two-view InfoNCE,
    centre cross-entropy and context denoising. The encoder never sees the
    target operation. Per-view losses use the same pre-update weights.
    """
    def __init__(self, rng, contrastive):
        self.contrastive = contrastive
        self.encoder = weights(rng, H, WIDTH)
        self.centre = weights(rng, N, H+1)
        self.decoder = weights(rng, WIDTH, H+1)

    def encode(self, x):
        return [tanh(dot(row, x)) for row in self.encoder]

    @staticmethod
    def contrast(left, right, size, gradients, temperature=.5):
        for j in range(size):
            a = left+j
            p = softmax([dot(gradients[a][0], gradients[right+k][0])/temperature for k in range(size)])
            p[j] -= 1.
            for k, probability in enumerate(p):
                b = right+k
                for h in range(H):
                    scale = .10*probability/temperature
                    gradients[a][1][h] += scale*gradients[b][0][h]
                    gradients[b][1][h] += scale*gradients[a][0][h]

    def step(self, rows, rng, lr):
        size = len(rows)
        samples = rows*2 if self.contrastive else rows
        views = [[v if rng.random() >= .15 else 0. for v in x] for x, _ in samples]
        gradients = []
        updates = []
        for (x, op), view in zip(samples, views):
            h = self.encode(view)
            z = h+[1.]
            dp = softmax([dot(row, z) for row in self.centre])
            dp[op] -= 1.
            dr = [.2*(dot(row, z)-v) for row, v in zip(self.decoder, x)]
            dh = [a+b for a, b in zip(transpose_dot(self.centre, dp), transpose_dot(self.decoder, dr))]
            gradients.append((h, dh[:-1]))
            updates.append((dp, dr, z))
        if self.contrastive:
            self.contrast(0, size, size, gradients)
            self.contrast(size, 0, size, gradients)
        for view, (h, dh), (dp, dr, z) in zip(views, gradients, updates):
            rate = lr/len(samples)
            adjust(self.centre, dp, z, rate)
            adjust(self.decoder, dr, z, rate)
            adjust(self.encoder, [d*(1-v*v) for d, v in zip(dh, h)], view, rate)

    def fit(self, graphs, rng):
        rows = [(g.mean_features(i), g.ops[i]) for g in graphs for i in g.active]
        for epoch in range(10):
            rng.shuffle(rows)
            for i in range(0, len(rows), 8):
                self.step(rows[i:i+8], rng, .26/(1+epoch*.15))
        return self

    def predict(self, graph):
        result = {}
        for i in graph.active:
            x = graph.mean_features(i)
            z = self.encode(x)+[1.]
            p = softmax([dot(row, z) for row in self.centre])
            loss = sum((dot(row, z)-v)**2 for row, v in zip(self.decoder, x))
            result[graph.ids[i]] = .85*(1-p[graph.ops[i]]) + .15*loss/(1+loss)
        return result


class Consensus:
    """Robust empirical-rank ensemble. Two experts must support each result."""
    def __init__(self, graphs, seed):
        self.members = []
        for name in ("heterotime", "multiview", "sage"):
            model = fit(name, graphs, seed)
            reference = sorted(p for graph in graphs for p in model.predict(graph).values())
            if reference:
                self.members.append((model, reference))

    def predict(self, graph):
        ranks = {}
        for model, reference in self.members:
            for k, p in model.predict(graph).items():
                rank = (bisect_left(reference, p)+bisect_right(reference, p))/(2*len(reference))
                ranks.setdefault(k, []).append(rank)
        return {k: median(scores) for k, scores in ranks.items() if len(scores) >= 2}


def fit(name, graphs, seed):
    if name not in MODELS or not graphs or not any(g.active for g in graphs):
        raise ValueError("INVALID_MODEL_DATA")
    if name in base.CATALOG:
        return base.fit(name, graphs, seed)
    rng = Random(seed)
    if name in ("dynamic", "heterotime"):
        return Dynamic(rng, name == "heterotime").fit(graphs, rng)
    if name in ("denoising", "multiview"):
        return Reconstruction(rng, name == "multiview").fit(graphs, rng)
    return Consensus(graphs, seed)
