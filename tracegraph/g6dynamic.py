"""Small CPU temporal transformers for offline graph research and ranking.

The forecast of an operation uses incoming ancestry only. The target's operation
is read only for training loss or final surprise, never in attention features.
"""
from __future__ import annotations

from functools import lru_cache
from math import cos, log1p, sin, tanh
from random import Random

from .graph_models import H, N, SCALE, adjust, dot, softmax, transpose_dot, weights


def context(graph, i, typed=False):
    """Collect complete BFS levels up to a budget. A tied frontier is never split.

    Edge time is strictly increasing in Graph. Distinct keys are source nodes,
    even when more than one path reaches the source. We preserve the shortest
    path distance and sum all final-step relation types at that distance.
    """
    seen, frontier, keys = {i}, {i}, []
    query = [0.]*N
    for hop in range(4):
        layer = {}
        for child in frontier:
            for source in graph.parents[child]:
                if source in seen:
                    continue
                types = layer.setdefault(source, set())
                if typed:
                    relation = graph.relations.get((source, child), "")
                    if relation:
                        types.add(2 if relation == "peer" else 3)
                    types.add(int(graph.roles[source][0] != graph.roles[child][0]))
        if not layer or len(layer)+len(keys) > 32:
            break
        for index, kinds in layer.items():
            op = graph.ops[index]
            if hop == 0:
                query[op] += 1.
            lag = min(20., log1p(graph.lag(index, i)))
            vector = [0.]*(N+4)
            vector[op] = vector[N+hop] = 1.
            vector.extend([sin(lag), cos(lag), lag/20., 1/(1+lag)])
            if typed:
                vector.extend(float(k in kinds) for k in range(4))
            keys.append(vector)
        frontier = set(layer)
        seen.update(frontier)
    if not keys:
        return None
    count = sum(query)
    q = [w/count for w in query] + [min(count/8, 1.), 1.]
    return q, sorted(keys)


class Head:
    """Trainable scaled dot-product attention with an independent value projection."""
    def __init__(self, rng, features):
        self.query = weights(rng, H, N+2)
        self.key = weights(rng, H, features)
        self.value = weights(rng, H, features)

    def attend(self, q, x):
        query = [dot(row, q) for row in self.query]
        keys = [[dot(row, item) for row in self.key] for item in x]
        values = [[dot(row, item) for row in self.value] for item in x]
        alpha = softmax([dot(query, k)/SCALE for k in keys])
        z = [dot(alpha, column) for column in zip(*values)]
        return z, (query, keys, values, alpha, z)

    def backward(self, q, x, cache, dz, lr):
        query, keys, values, alpha, z = cache
        dq = [0.]*H
        mean = dot(dz, z)
        for a, k, v, item in zip(alpha, keys, values, x, strict=True):
            # dL/dlogit_i = alpha_i (dL/dalpha_i - E_alpha[dL/dalpha]).
            rate = lr*a*(dot(dz, v)-mean)/SCALE
            for j, entry in enumerate(k):
                dq[j] += rate*entry
            adjust(self.key, query, item, rate)
            adjust(self.value, dz, item, lr*a)
        adjust(self.query, dq, q, 1.)


class Dynamic:
    """Compact two-head graph transformer block with nonlinear residual readout."""
    def __init__(self, rng, typed=False):
        self.typed = typed
        self.heads = [Head(rng, N+(12 if typed else 8)) for _ in range(2)]
        self.residual = weights(rng, 2*H, N+2)
        self.mix = weights(rng, 2*H, 2*H+1)
        self.out = weights(rng, N, 2*H+1)

    def distribution(self, data, target=None, lr=0.):
        q, x = data
        heads = [head.attend(q, x) for head in self.heads]
        z = [v for values, _ in heads for v in values] + [1.]
        h = [tanh(dot(w, z)+dot(skip, q)) for w, skip in zip(self.mix, self.residual)] + [1.]
        p = softmax([dot(row, h) for row in self.out])
        if lr:
            error = p.copy()
            error[target] -= 1.
            dh = transpose_dot(self.out, error)[:-1]
            da = [(1-v*v)*delta for v, delta in zip(h, dh)]
            dz = transpose_dot(self.mix, da)
            adjust(self.out, error, h, lr)
            adjust(self.residual, da, q, lr)
            adjust(self.mix, da, z, lr)
            for index, (head, (_, cache)) in enumerate(zip(self.heads, heads)):
                head.backward(q, x, cache, dz[index*H:(index+1)*H], lr)
        return p

    def fit(self, graphs, rng, epochs=8):
        rows = [(data, g.ops[i]) for g in graphs for i in g.active
                if (data := context(g, i, self.typed)) is not None]
        if not rows:
            raise ValueError("EMPTY_TRAINING_CONTEXT")
        for epoch in range(epochs):
            rng.shuffle(rows)
            rate = .045/(1+.20*epoch)
            for features, target in rows:
                self.distribution(features, target, rate)
        return self

    def predict(self, graph):
        return {graph.ids[i]: 1-self.distribution(data)[graph.ops[i]]
                for i in graph.active if (data := context(graph, i, self.typed)) is not None}


@lru_cache(maxsize=1)
def ready():
    from . import research
    train, calibration = research.reference()
    rng = Random(research.FIT_SEED)
    model = Dynamic(rng).fit(train, rng)
    return model, research.calibrate(model, calibration)


def summary(graph):
    from . import g6route, research
    model, threshold = ready()
    return dict(g6route.ranking(graph, research.percentages(model, graph), threshold),
                training="synthetic-workflows/6", channel="ancestors")
