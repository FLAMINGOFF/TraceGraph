"""Small CPU reference models. Inputs are projected operations, times and adjacency only."""
from __future__ import annotations

from collections import deque
from copy import copy
from math import ceil, exp, log1p, log2, sqrt, tanh
from random import Random

OPS = ("create", "read", "replace", "partial", "send", "bro", "receive", "flow",
       "auth", "cloud", "alert", "file", "dns")
N = len(OPS)
H = 6
SCALE = sqrt(H)
NAMES = {"sage": "GraphSAGE", "gat": "GAT", "temporal": "Temporal GNN",
         "autoencoder": "Graph Autoencoder", "forest": "Isolation Forest",
         "transformer": "Graph Transformer"}
# 'all' is the stable six-model v2/v3 comparison. The v4 family is opt-in.
EXTENDED = {"sage4": "GraphSAGE v4", "rgcn": "R-GCN", "hgt": "HGT", "tgn": "TGN",
            "contrastive": "Contrastive", "graphmae": "GraphMAE", "ensemble": "Ensemble"}
CATALOG = {**NAMES, **EXTENDED}


def dot(x, y):
    return sum(a * b for a, b in zip(x, y))


def weights(rng, n, m):
    return [[rng.uniform(-0.34, 0.34) for _ in range(m)] for _ in range(n)]


def softmax(z):
    high = max(z)
    terms = [exp(v - high) for v in z]
    total = sum(terms)
    return [v / total for v in terms]


def adjust(w, gradient, x, lr):
    for i, g in enumerate(gradient):
        row = w[i]
        for j, val in enumerate(x):
            row[j] -= lr * g * val


def transpose_dot(w, delta):
    return [dot(col, delta) for col in zip(*w)]


class Graph:
    """Topological order is explicit. Ignore unknown operations, never bridge a missing node."""

    def __init__(self, events, links):
        if not isinstance(events, list) or not isinstance(links, list) or len(events) > 2000 or len(links) > 6000:
            raise ValueError("MODEL_BUDGET")
        if any(not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id']
               or type(row.get('t')) is not int or abs(row['t']) > 2**63 or not isinstance(row.get('op'), str)
               for row in events):
            raise ValueError("INVALID_TRAINING_DATA")
        known = {e["id"]: e["t"] for e in events}
        if len(known) != len(events):
            raise ValueError("INVALID_TRAINING_DATA")
        data = sorted(((r["t"], r["id"], OPS.index(r["op"])) for r in events if r["op"] in OPS))
        self.total = len(events)
        self.ids = [item[1] for item in data]
        self.ops = [item[2] for item in data]
        self.times = [item[0] for item in data]
        self.parents = [[] for _ in data]
        self.children = [[] for _ in data]
        idx = {key: i for i, key in enumerate(self.ids)}
        edges = set()
        self.relations = {}
        sources = {e["id"]: e.get("kind") for e in events}
        for link in links:
            if (not isinstance(link, (tuple, list)) or len(link) not in (2, 3)
                    or not all(isinstance(k, str) and k in known for k in link[:2])):
                raise ValueError("INVALID_TRAINING_DATA")
            a, b = link[:2]
            if known[a] >= known[b]:
                raise ValueError("NON_TEMPORAL_LINK")
            if a in idx and b in idx:
                pair = (idx[a], idx[b])
                edges.add(pair)
                if len(link) == 3 and isinstance(link[2], str) and len(link[2]) <= 48:
                    # Parallel observations of different types collapse deterministically.
                    previous = self.relations.get(pair, link[2])
                    self.relations[pair] = link[2] if previous == link[2] else "mixed"
        self.edges = sorted(edges)
        for i, j in self.edges:
            self.parents[j].append(i)
            self.children[i].append(j)
        self.active = [i for i in range(len(data)) if self.parents[i] or self.children[i]]
        self.sizes = [[1., min(4, len(p)) / 4, min(4, len(c)) / 4]
                      for p, c in zip(self.parents, self.children)]
        # Source type and structural role are independent of an operation being predicted.
        self.roles = [(sources[k] if isinstance(sources[k], str) and len(sources[k]) <= 48 else "",
                       bool(self.parents[i]), bool(self.children[i])) for i, k in enumerate(self.ids)]
        self._contexts = {}

    def lag(self, i, j):
        return abs(self.times[i] - self.times[j]) / 1_000_000

    def neighbors(self, i, depth):
        """Deterministically sample a bounded directed neighborhood, excluding the target."""
        if (i, depth) in self._contexts:
            return self._contexts[i, depth]
        rows = []
        for direction, adjacent in enumerate((self.parents, self.children)):
            seen = {i}
            todo = deque([(i, 0)])
            while todo and len(seen) < 33:
                current, level = todo.popleft()
                if level >= depth:
                    continue
                for j in adjacent[current]:
                    if j not in seen:
                        seen.add(j)
                        # Relative position, direction, elapsed time and operation.
                        rows.append((self.ops[j], direction, level, min(1., log1p(self.lag(i, j)) / 8)))
                        todo.append((j, level + 1))
                        if len(seen) == 33:
                            break
        self._contexts[i, depth] = rows
        return rows

    def mean_features(self, i, depth=1, own=False):
        key = i, depth, own
        if key in self._contexts:
            return self._contexts[key]
        rows = self.neighbors(i, depth)
        xs = [0.] * (depth * 2 * N)
        counts = [0] * (depth * 2)
        for op, direction, level, _ in rows:
            bucket = level * 2 + direction
            xs[bucket * N + op] += 1
            counts[bucket] += 1
        xs = [x / (counts[k // N] or 1) for k, x in enumerate(xs)] + self.sizes[i]
        if own:
            xs += [float(j == self.ops[i]) for j in range(N)]
        self._contexts[key] = xs
        return xs


class Attention:
    """One additive GAT head or one scaled dot-product graph Transformer head."""

    def __init__(self, rng, transformer):
        self.transformer = transformer
        self.query = weights(rng, H, 3)
        self.key = weights(rng, N, H)
        self.value = weights(rng, N, H)
        # Learned, directed relative position embeddings and time coefficients.
        self.pos = weights(rng, 8, H)
        self.timing = weights(rng, 1, H)[0]
        self.attn = weights(rng, 2, H)

    def forward(self, graph, i):
        q = [dot(w, graph.sizes[i]) for w in self.query]
        items = graph.neighbors(i, 4 if self.transformer else 1)
        keys, values, logits = [], [], []
        for op, direction, level, lag in items:
            pos = self.pos[2 * level + direction]
            k = [self.key[op][d] + pos[d] + lag * self.timing[d] for d in range(H)]
            v = [self.value[op][d] + pos[d] for d in range(H)]
            if self.transformer:
                logit = dot(q, k) / SCALE
            else:
                linear = dot(q, self.attn[0]) + dot(k, self.attn[1])
                logit = max(linear, 0.2 * linear)
            logits.append(logit)
            keys.append(k)
            values.append(v)
        a = softmax(logits)
        mean = [dot(col, a) for col in zip(*values)]
        x = [m + residual for m, residual in zip(mean, q)]
        return x, (items, q, keys, values, logits, a, mean)

    def backward(self, state, dx, sizes, lr):
        items, q, keys, values, logits, alpha, mean = state
        dq = dx.copy()
        da = [[0.] * H for _ in range(2)]
        for (op, direction, level, lag), k, v, z, a in zip(items, keys, values, logits, alpha):
            # Softmax Jacobian contracted with the weighted value sum.
            dz = a * (dot(dx, v) - dot(dx, mean))
            if not self.transformer and z < 0:
                dz *= .2
            for d in range(H):
                if self.transformer:
                    dk = dz * q[d] / SCALE
                    dq[d] += dz * k[d] / SCALE
                else:
                    dk = dz * self.attn[1][d]
                    dq[d] += dz * self.attn[0][d]
                    da[0][d] += dz * q[d]
                    da[1][d] += dz * k[d]
                dv = a * dx[d]
                self.value[op][d] -= lr * dv
                self.key[op][d] -= lr * dk
                self.pos[2 * level + direction][d] -= lr * (dk + dv)
                self.timing[d] -= lr * lag * dk
        adjust(self.query, dq, sizes, lr)
        for a, grad in zip(self.attn, da):
            for i, x in enumerate(grad):
                a[i] -= lr * x


class Masked:
    """Predict the center operation without using it as an input feature."""

    def __init__(self, name, rng, *, corruption=0., relative=False):
        self.corruption = corruption
        self.relative = relative
        count = {"sage": 0, "gat": 1, "transformer": 2}[name]
        self.heads = [Attention(rng, name == "transformer") for _ in range(count)]
        width = count * H if count else 4 * N + 3
        self.layer = weights(rng, 10, width)
        self.out = weights(rng, N, 11)

    def forward(self, g, i, lr=0, target=None):
        if self.heads:
            reps = [head.forward(g, i) for head in self.heads]
            x = [f for output, _ in reps for f in output]
        else:
            x = g.mean_features(i, 2)
        h = [tanh(dot(w, x)) for w in self.layer] + [1.]
        probs = softmax([dot(w, h) for w in self.out])
        if lr:
            probs[g.ops[i] if target is None else target] -= 1
            dh = [d * (1-v*v) for d, v in zip(transpose_dot(self.out, probs)[:-1], h)]
            if self.heads:
                dx = transpose_dot(self.layer, dh)
                for j, head in enumerate(self.heads):
                    head.backward(reps[j][1], dx[j*H:(j+1)*H], g.sizes[i], lr)
            adjust(self.layer, dh, x, lr)
            adjust(self.out, probs, h, lr)
        else:
            # Relative surprise discounts ambiguous neighborhoods with a diffuse posterior.
            return 1 - probs[g.ops[i]] / (max(probs) if self.relative else 1.)

    def fit(self, graphs, rng):
        rows = [(n, i) for n, g in enumerate(graphs) for i in g.active]
        for epoch in range(14):
            rng.shuffle(rows)
            views = graphs
            if self.corruption:
                # Denoising objective. Corrupt the context, never the target.
                # The clean graph and its cached means remain unchanged.
                views = []
                for graph in graphs:
                    noisy = copy(graph)
                    noisy._contexts = {}
                    noisy.ops = [rng.choice(graph.ops) if rng.random() < self.corruption else op
                                 for op in graph.ops]
                    views.append(noisy)
            for n, i in rows:
                self.forward(views[n], i, .105 / (1 + epoch * .09), graphs[n].ops[i])

    def predict(self, graph):
        return {graph.ids[i]: self.forward(graph, i) for i in graph.active}


class Temporal:
    """Time-decayed graph recurrence with reverse topological backpropagation."""

    def __init__(self, rng):
        self.embedding = weights(rng, N, H)
        self.transition = weights(rng, H, H)
        self.decoder = weights(rng, N, H + 1)

    def forward(self, g, lr=0, probe=None):
        states, saved, scores = [], [], {}
        for i, parents in enumerate(g.parents):
            incoming = [(j, exp(-g.lag(i, j) / 9) / len(parents)) for j in parents]
            history = [sum(w * states[j][k] for j, w in incoming) for k in range(H)]
            logits = [dot(row, history + [1.]) for row in self.decoder]
            probs = softmax(logits)
            if parents:
                scores[g.ids[i]] = 1 - probs[g.ops[i]]
                if probe is not None:
                    probe[i] = tuple(probs)
            probs[g.ops[i]] -= 1.
            # The prediction above is made BEFORE seeing the current operation.
            states.append([tanh(dot(w, history) + b) for w, b in
                           zip(self.transition, self.embedding[g.ops[i]])])
            saved.append((history, incoming, probs))
        if lr:
            ds = [[0.] * H for _ in states]
            grads = []
            for i in reversed(range(len(states))):
                history, incoming, error = saved[i]
                dz = [d * (1 - s*s) for d, s in zip(ds[i], states[i])]
                dh = transpose_dot(self.transition, dz)
                if incoming:
                    dy = transpose_dot(self.decoder, error)
                    dh = [a + b for a, b in zip(dh, dy)]
                for j, weight in incoming:
                    for k in range(H):
                        ds[j][k] += weight * dh[k]
                grads.append((g.ops[i], dz, history, error if incoming else None))
            for op, dz, history, error in grads:
                adjust(self.transition, dz, history, lr)
                if error:
                    adjust(self.decoder, error, history + [1.], lr)
                for d in range(H):
                    self.embedding[op][d] -= lr * dz[d]
        return scores

    def fit(self, graphs, rng):
        order = list(graphs)
        for epoch in range(22):
            rng.shuffle(order)
            for g in order:
                self.forward(g, .085 / (1 + epoch * .07))

    def predict(self, graph):
        return self.forward(graph)


class Autoencoder:
    """Directed edge reconstruction with source and destination graph encoders."""

    def __init__(self, rng):
        self.left = weights(rng, H, 3 * N + 3)
        self.right = weights(rng, H, 3 * N + 3)

    def edge(self, g, i, j, target=None, lr=0):
        x, y = g.mean_features(i, own=True), g.mean_features(j, own=True)
        a = [tanh(dot(w, x)) for w in self.left]
        b = [tanh(dot(w, y)) for w in self.right]
        p = 1 / (1 + exp(-dot(a, b)))
        if target is not None:
            adjust(self.left, [(p-target)*v*(1-u*u) for u, v in zip(a, b)], x, lr)
            adjust(self.right, [(p-target)*u*(1-v*v) for u, v in zip(a, b)], y, lr)
        return p

    def fit(self, graphs, rng):
        pairs = []
        for g in graphs:
            edges = set(g.edges)
            for i, j in g.edges:
                pairs.append((g, i, j, 1.))
                for _ in range(16):
                    other = rng.randrange(len(g.ops))
                    if other != i and (i, other) not in edges:
                        pairs.append((g, i, other, 0.))
                        break
        for epoch in range(12):
            rng.shuffle(pairs)
            for g, i, j, y in pairs:
                self.edge(g, i, j, y, .12 / (1 + epoch * .1))

    def predict(self, g):
        losses = {i: [] for i in g.active}
        for i, j in g.edges:
            loss = 1 - self.edge(g, i, j)
            losses[i].append(loss)
            losses[j].append(loss)
        return {g.ids[i]: sum(x)/len(x) for i, x in losses.items()}


class Forest:
    """Subsampled isolation trees, corrected for non-singleton leaves."""

    def __init__(self, rng):
        self.trees = []
        self.c = [0., 0.]
        for size in range(2, 65):
            self.c.append(self.c[-1] + 2 / size)

    def _build(self, xs, depth, rng):
        if depth <= 0 or len(xs) <= 1:
            return self.c[len(xs)]
        varying = []
        for i, values in enumerate(zip(*xs)):
            lo, hi = min(values), max(values)
            if lo < hi:
                varying.append((i, lo, hi))
        if not varying:
            return self.c[len(xs)]
        i, lo, hi = rng.choice(varying)
        threshold = lo + rng.random() * (hi - lo)
        left = [x for x in xs if x[i] <= threshold]
        right = [x for x in xs if x[i] > threshold]
        return (i, threshold, self._build(left, depth-1, rng), self._build(right, depth-1, rng))

    def fit(self, graphs, rng):
        xs = [g.mean_features(i, own=True) for g in graphs for i in g.active]
        size = min(64, len(xs))
        self.norm = self.c[size]
        for _ in range(48):
            self.trees.append(self._build(rng.sample(xs, size), ceil(log2(size)), rng))

    @staticmethod
    def _length(node, x):
        depth = 0
        while isinstance(node, tuple):
            i, threshold, left, right = node
            node = left if x[i] <= threshold else right
            depth += 1
        return depth + node

    def score_one(self, g, i):
        x = g.mean_features(i, own=True)
        mean = sum(self._length(tree, x) for tree in self.trees) / len(self.trees)
        return 2 ** (-mean / self.norm)

    def predict(self, g):
        return {g.ids[i]: self.score_one(g, i) for i in g.active}


def fit(name, graphs, seed, *, corruption=.30, relative=True):
    if not isinstance(name, str) or name not in CATALOG or not graphs or not any(g.active for g in graphs):
        raise ValueError("INVALID_MODEL_DATA")
    rng = Random(seed)
    if name in EXTENDED:
        from .model_v4 import create
        if type(corruption) not in (int, float) or not 0 <= corruption < 1:
            raise ValueError("INVALID_MODEL_DATA")
        model = create(name, rng, corruption)
    elif name == "sage":
        if type(corruption) not in (int, float) or not 0 <= corruption < 1 or type(relative) is not bool:
            raise ValueError("INVALID_MODEL_DATA")
        model = Masked(name, rng, corruption=corruption, relative=relative)
    elif name in ("gat", "transformer"):
        model = Masked(name, rng)
    else:
        model = {"temporal": Temporal, "autoencoder": Autoencoder, "forest": Forest}[name](rng)
    model.fit(graphs, rng)
    return model
