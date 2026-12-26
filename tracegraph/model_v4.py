"""Small offline learning models. No event identifiers or labels enter the numerical features."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import exp, log, sqrt, tanh

from .graph_models import (H, Masked, N, SCALE, adjust, dot, softmax,
                           transpose_dot, weights)


def encode(g, net, i):
    """A denoising GraphSAGE embedding with a masked center, identical to v3."""
    features = g.mean_features(i, 2)
    hidden = [tanh(dot(w, features)) for w in net.layer] + [1.]
    return [dot(w, hidden) for w in net.out]


class Consistency:
    """Fuse bounded sum-product messages on learned directional transitions with GraphSAGE.

    This is a structured novelty score, not a calibrated probability of malicious activity.
    In particular, it knows nothing about event numbers, workflow positions or counts of
    corruptions. Do not use the synthetic transition table as a universal baseline.
    """
    def __init__(self, rng, corruption):
        self.net = Masked("sage", rng, corruption=corruption, relative=True)
        self.weight, self.penalty, self.guard, self.floor = .15, 3., 1, 18.

    def fit(self, graphs, rng):
        self.net.fit(graphs, rng)
        self.classes = sorted({op for g in graphs for op in g.ops})
        self.at = {v: i for i, v in enumerate(self.classes)}
        self.transitions = {(self.at[g.ops[i]], self.at[g.ops[j]]) for g in graphs for i, j in g.edges}
        self.sources = set(self.classes) - {self.classes[j] for i, j in self.transitions}
        # The noisy channel assumes an exchangeable error among remaining classes.
        self.keep = log(.88 * max(1, len(self.classes)-1) / .12)
        self.aligned = []
        for reverse in (False, True):
            by_dst = [[] for _ in self.classes]
            for i, j in sorted(self.transitions):
                if reverse:
                    i, j = j, i
                by_dst[j].append(i)
            self.aligned.append(by_dst)

    def logits(self, g):
        # The legacy MLP is frozen. Do not overwrite cached features on a shared graph.
        return [[row[k] for k in self.classes] for row in
                (encode(g, self.net, i) for i in range(len(g.ids)))]

    def infer(self, g, z):
        count = len(self.classes)
        if count < 2:
            return {}
        bias = [[v*self.weight + (self.keep if k == g.ops[i] else 0.)
                 for v, k in zip(row, self.classes)] for i, row in enumerate(z)]
        edges = []
        eligible = set()
        for a, b in g.edges:
            if g.ops[a] not in self.at or g.ops[b] not in self.at:
                continue
            eligible.update((a, b))
            # Avoid multiplying repeated messages from a single source-only action at
            # a fan-out. The action must have zero observed training predecessors.
            if self.guard == 1 and g.ops[a] in self.sources and len(g.children[a]) > 1:
                continue
            if self.guard == 3 and g.ops[a] in self.sources and not g.parents[a]:
                continue
            edges.extend(((a, b, 0), (b, a, 1)))
        penalty = exp(-self.penalty)
        prev = bias
        messages, zero = {}, [0.]*count
        for _ in range(3):
            updated = [row.copy() for row in bias]
            current = {}
            for src, dest, d in edges:
                # Exclude the reverse message. Otherwise the same observation becomes
                # its own support in the next round.
                p = softmax([w-m for w, m in zip(prev[src], messages.get((dest, src), zero))])
                msg = [log(penalty + (1-penalty)*sum(p[i] for i in row)) for row in self.aligned[d]]
                current[src, dest] = msg
                updated[dest] = [a+b for a, b in zip(updated[dest], msg)]
            messages, prev = current, updated
        return {g.ids[i]: 1-softmax(prev[i])[self.at[g.ops[i]]] for i in sorted(eligible)}

    def predict(self, graph):
        return self.infer(graph, self.logits(graph))


def _messages(g, i):
    """A bounded sample of typed incoming and outgoing links. No padded neighbors."""
    for reverse, side in enumerate((g.parents[i], g.children[i])):
        for j in side[:32]:
            edge = (i, j) if reverse else (j, i)
            # Untyped links still distinguish direction and elapsed time scale.
            yield j, (reverse, g.relations.get(edge, "adjacent"), int(g.lag(i, j) >= 1.))


class Relational:
    """One-layer relation-specific convolution or single-head heterogeneous attention.

    HGT projects distinct source types into key and value space, target types into
    queries and each relation into diagonal key/value transforms. A bounded time
    channel is concatenated through a learned logit. The R-GCN layer separately
    normalizes each directed relation and projects one-hot operations by relation.
    """
    def __init__(self, rng, attention):
        self.attention = attention
        self.table = {}
        self.key = {}
        self.value = {}
        self.query = {}
        self.default = weights(rng, N, H)
        self.sizes = weights(rng, H, 3)
        self.out = weights(rng, N, H+1)

    def fit(self, graphs, rng):
        for g in graphs:
            for i in g.active:
                kind = g.roles[i]
                if self.attention and kind not in self.key:
                    self.query[kind] = weights(rng, 1, H)[0]
                    self.key[kind] = weights(rng, N, H)
                    self.value[kind] = weights(rng, N, H)
                for _, r in _messages(g, i):
                    if r not in self.table:
                        self.table[r] = ([1.]*H, [1.]*H, [0.]) if self.attention else weights(rng, N, H)
        _train(self, graphs, rng)

    def forward(self, g, i, lr=0.):
        def role(j):
            kind = g.roles[j]
            return kind if kind in self.key else ("", *kind[1:])
        rows = [(j, r if r in self.table else (r[0], "adjacent", r[2]))
                for j, r in _messages(g, i)]
        if self.attention:
            q = self.query.get(role(i), [0.]*H)
            logits, packets = [], []
            for j, r in rows:
                kind, op = role(j), g.ops[j]
                key = self.key.get(kind, self.default)[op]
                value = self.value.get(kind, self.default)[op]
                scale, gate, clock = self.table.get(r, ([1.]*H, [1.]*H, [0.]))
                lag = min(1., log(1+g.lag(j, i))/8.)
                logits.append(sum(a*b*c for a, b, c in zip(q, key, scale))/SCALE + lag*clock[0])
                packets.append((key, value, scale, gate, clock, lag, [a*b for a, b in zip(value, gate)]))
            alpha = softmax(logits)
            context = [sum(a*p[-1][k] for a, p in zip(alpha, packets)) for k in range(H)]
        else:
            counts = Counter(r for _, r in rows)
            alpha = [1./counts[r] for _, r in rows]
            matrices = [self.table.get(r, self.default)[g.ops[j]] for j, r in rows]
            context = [dot(col, alpha) for col in zip(*matrices)]
        h = [tanh(a + dot(w, g.sizes[i])) for a, w in zip(context, self.sizes)] + [1.]
        p = softmax([dot(w, h) for w in self.out])
        if not lr:
            return 1-p[g.ops[i]]
        p[g.ops[i]] -= 1
        dx = [d*(1-v*v) for d, v in zip(transpose_dot(self.out, p)[:-1], h)]
        adjust(self.out, p, h, lr)
        adjust(self.sizes, dx, g.sizes[i], lr)
        if not self.attention:
            for row, a in zip(matrices, alpha):
                for k, d in enumerate(dx):
                    row[k] -= lr*a*d
            return
        dq = [0.]*H
        # Aggregate gradients when the same type or relation appears more than once.
        grads = {}
        for a, (key, value, scale, gate, clock, lag, transformed) in zip(alpha, packets):
            dz = a*(dot(dx, transformed)-dot(dx, context))
            for w, inp in ((key, [dz*x*y/SCALE for x, y in zip(q, scale)]),
                           (scale, [dz*x*y/SCALE for x, y in zip(q, key)]),
                           (value, [a*x*y for x, y in zip(dx, gate)]),
                           (gate, [a*x*y for x, y in zip(dx, value)]),
                           (clock, [dz*lag])):
                grad = grads.setdefault(id(w), (w, [0.]*len(w)))[1]
                for k, d in enumerate(inp):
                    grad[k] += d
            for k in range(H):
                dq[k] += dz*key[k]*scale[k]/SCALE
        for w, grad in grads.values():
            for k, d in enumerate(grad):
                w[k] -= lr*d
        for k, d in enumerate(dq):
            q[k] -= lr*d

    def predict(self, g):
        return {g.ids[i]: self.forward(g, i) for i in g.active}


def _train(model, graphs, rng):
    rows = [(g, i) for g in graphs for i in g.active]
    for epoch in range(12):
        rng.shuffle(rows)
        for g, i in rows:
            model.forward(g, i, .075/(1+epoch*.1))


class TimeMemory:
    """Past-only TGN variant with decayed incoming memory and a trainable message layer.

    Each event updates memory after its own forecast. History is detached between
    events (one-step truncated gradients). Equal timestamps never exchange messages.
    """
    def __init__(self, rng):
        self.embed = weights(rng, N, H)
        self.memory = weights(rng, H, H+2)
        self.out = weights(rng, N, H+1)

    def predict(self, g, lr=0., probes=None):
        states, result = [], {}
        for i, parents in enumerate(g.parents):
            incoming = []
            for j in parents:
                dt = g.lag(i, j)
                decay = exp(-dt/9)
                msg = [v*decay for v in states[j]] + [decay, 1.]
                hidden = [tanh(dot(w, msg)) for w in self.memory]
                incoming.append((j, msg, hidden))
            h = [sum(item[-1][k] for item in incoming)/(len(parents) or 1) for k in range(H)]
            p = softmax([dot(w, h+[1.]) for w in self.out])
            if parents:
                result[g.ids[i]] = 1-p[g.ops[i]]
                if probes is not None:
                    probes[i] = p.copy()
            states.append([tanh(a+b) for a, b in zip(h, self.embed[g.ops[i]])])
            if lr and parents:
                p[g.ops[i]] -= 1
                dh = transpose_dot(self.out, p)[:-1]
                adjust(self.out, p, h+[1.], lr)
                for j, msg, hid in incoming:
                    dz = [d*(1-v*v)/len(parents) for d, v in zip(dh, hid)]
                    prior = transpose_dot(self.memory, dz)
                    adjust(self.memory, dz, msg, lr)
                    for k, state in enumerate(states[j]):
                        self.embed[g.ops[j]][k] -= lr*prior[k]*msg[-2]*(1-state*state)
        return result

    def fit(self, graphs, rng):
        order = list(graphs)
        for epoch in range(15):
            rng.shuffle(order)
            for g in order:
                self.predict(g, .07/(1+epoch*.1))


class Contrastive:
    """Two stochastic feature views per node, in-batch negatives and an InfoNCE objective."""
    def __init__(self, rng):
        self.projection = weights(rng, H, 2*N+3)
        self.out = weights(rng, N, H+1)

    def _view(self, x, rng):
        z = [v if rng.random() > .15 else 0. for v in x]
        return z, [tanh(dot(w, z)) for w in self.projection]

    def fit(self, graphs, rng):
        rows = [(g, i) for g in graphs for i in g.active]
        for _ in range(6):
            rng.shuffle(rows)
            for start in range(0, len(rows), 12):
                batch = rows[start:start+12]
                if len(batch) < 2:
                    break
                left, right = [[self._view(g.mean_features(i), rng) for g, i in batch]
                               for _ in range(2)]
                grads = []
                for n, (x, h) in enumerate(left):
                    p = softmax([dot(h, b)/.5 for _, b in right])
                    p[n] -= 1.
                    dy = [dot(p, col)/.5 for col in zip(*(b for _, b in right))]
                    grads.append((x, [(1-a*a)*v for a, v in zip(h, dy)]))
                    for prob, (y, b) in zip(p, right):
                        grads.append((y, [2*prob*a*(1-z*z) for a, z in zip(h, b)]))
                for x, grad in grads:
                    adjust(self.projection, grad, x, .065/len(batch))
        _train(self, graphs, rng)

    def forward(self, g, i, lr=0.):
        h = [tanh(dot(w, g.mean_features(i))) for w in self.projection] + [1.]
        p = softmax([dot(w, h) for w in self.out])
        if lr:
            p[g.ops[i]] -= 1
            adjust(self.out, p, h, lr)
        else:
            return 1-p[g.ops[i]]

    def predict(self, g):
        return {g.ids[i]: self.forward(g, i) for i in g.active}


class GraphMAE:
    """Masked feature autoencoder. Re-mask the target at decoding, pool encoded neighbors."""
    def __init__(self, rng):
        # An extra learnable token represents the hidden center.
        self.embeddings = weights(rng, N+1, H)
        self.decoder = weights(rng, N, H+1)

    def forward(self, g, i, lr=0.):
        # For each direct neighbor, encode its own action plus the masked target
        # and other incident actions. Thus no target operation reaches either layer.
        neighborhood = [g.parents[i][:16], g.children[i][:16]]
        coeffs = Counter()
        for side in neighborhood:
            for j in side:
                context = [g.ops[j], N]
                context.extend(g.ops[k] for k in g.parents[j][:8] + g.children[j][:8] if k != i)
                coeffs.update(context)
        size = sum(coeffs.values())
        h = [tanh(sum(self.embeddings[t][d]*c for t, c in coeffs.items())/size) for d in range(H)]
        # Squared scaled cosine error against the center's one-hot feature.
        logits = [dot(w, h+[1.]) for w in self.decoder]
        norm = sqrt(sum(x*x for x in logits)+1e-8)
        sim = logits[g.ops[i]]/norm
        if not lr:
            return (1-sim)**2/4.
        dz = [-2*(1-sim)*((j == g.ops[i])/norm-sim*v/(norm*norm)) for j, v in enumerate(logits)]
        dh = transpose_dot(self.decoder, dz)[:-1]
        adjust(self.decoder, dz, h+[1.], lr)
        for t, c in coeffs.items():
            for k, d in enumerate(dh):
                self.embeddings[t][k] -= lr*d*(1-h[k]*h[k])*c/size

    def fit(self, graphs, rng):
        _train(self, graphs, rng)

    def predict(self, graph):
        return {graph.ids[i]: self.forward(graph, i) for i in graph.active}


class Ensemble:
    """Combine different scores by midrank relative to their own training distributions."""
    def __init__(self, rng, corruption):
        self.members = [Consistency(rng, corruption), Relational(rng, False), TimeMemory(rng)]
        self.references = []

    def fit(self, graphs, rng):
        for member in self.members:
            member.fit(graphs, rng)
            self.references.append(sorted(v for g in graphs for v in member.predict(g).values()))

    def predict(self, graph):
        from bisect import bisect_left, bisect_right
        sums = defaultdict(list)
        for member, values in zip(self.members, self.references):
            if values:
                for key, score in member.predict(graph).items():
                    sums[key].append((bisect_left(values, score)+bisect_right(values, score))/(2*len(values)))
        return {key: sum(scores)/len(scores) for key, scores in sums.items() if len(scores) >= 2}


def create(name, rng, corruption):
    if name == "sage4":
        return Consistency(rng, corruption)
    if name == "ensemble":
        return Ensemble(rng, corruption)
    if name in ("rgcn", "hgt"):
        return Relational(rng, name == "hgt")
    return {"tgn": TimeMemory, "contrastive": Contrastive, "graphmae": GraphMAE}[name](rng)


def _actor_groups(events, db):
    import json
    from .observed import actor_key, batch_keys
    from .cloud import _usable
    if len(events) > 2000:
        raise ValueError("MODEL_BUDGET")
    meta = {}
    if db is not None:
        for marks, chunk in batch_keys({row["id"] for row in events}):
            for ident, raw in db.execute(f"SELECT id,meta FROM events WHERE id IN ({marks})", chunk):
                record = json.loads(raw)
                meta[ident] = {k: record[k] for k in ("scope", "object_type", "action") if k in record}
    groups = defaultdict(list)
    for row in events:
        if not row.get("kind") or not _usable(row.get("host")) or not _usable(row.get("actor")):
            continue
        details = meta.get(row["id"], row.get("meta", {}))
        if isinstance(details, str):
            details = json.loads(details)
        scope = actor_key(dict(row, meta=details))
        op = row["op"]
        if details.get("action") and details.get("object_type"):
            op = (details["action"], details["object_type"])
        elif op == "other":
            op = None
        if scope:
            groups[scope].append((row["t"], row["id"], row.get("lo", row["t"]),
                                  row.get("hi", row["t"]), op))
    return groups


def transition_scores(events, db=None):
    """Prequential action transition graph. Fit only on strictly older intervals.

    Each disjoint block supplies at most one unit of evidence. Its state is the
    set of action categories, never an event ID. Preserve ambiguity within a block.
    """
    def blocks(records):
        grouped = []
        hi = None
        for _, key, lo, end, op in sorted(records, key=lambda r: (r[2], r[3], r[1])):
            if grouped and lo > hi:
                yield start, hi, grouped
                grouped = []
            if not grouped:
                start, hi = lo, end
            hi = max(hi, end)
            grouped.append((key, op))
        if grouped:
            yield start, hi, grouped

    result = {}
    for records in _actor_groups(events, db).values():
        counts = defaultdict(Counter)
        supports = Counter()
        previous, earliest = None, None
        for start, end, group in blocks(records):
            if earliest is not None and end-earliest > 300_000_000:
                previous = None
                counts.clear()
                supports.clear()
            actions = Counter(op for _, op in group)
            if None in actions or end-start > 300_000_000:
                previous = None
                continue
            if previous is not None:
                n = supports[previous]
                outgoing = counts[previous]
                if n >= 2:
                    for key, action in group:
                        # One escape unit for an unseen destination. The current
                        # block never participates in its own denominator.
                        mass = outgoing[action]
                        result[key] = dict(event_id=key, history=n, matched=round(mass, 4),
                                           score=round(100*(1-mass/(n+1)), 4))
                supports[previous] += 1
                for action, count in actions.items():
                    outgoing[action] += count/len(group)
            previous, earliest = frozenset(actions), start
    return result


def activity_scores(events, db=None):
    """Retrospective peer rarity in the same scope, host and actor, not a causal link.

    This auxiliary statistic is separate from learned predictions. It handles eCAR
    activity categories missing from the model vocabulary, without treating 'other'
    as an operation. At least two different peer observations are required.
    """
    groups = _actor_groups(events, db)
    result = {}
    for observations in groups.values():
        observations = sorted(item for item in observations if item[-1] is not None)
        for n, (t, key, lo, hi, op) in enumerate(observations):
            peers = same = 0
            # A symmetric comparison does not infer ordering within timestamp ties.
            for _, ident, left, right, observed in observations[max(0, n-32):n+33]:
                if key == ident or max(hi, right)-min(lo, left) > 300_000_000:
                    continue
                peers += 1
                same += op == observed
            if peers >= 2:
                result[key] = dict(event_id=key, peers=peers, same=same,
                                   score=round(100*(peers-same+1)/(peers+2), 4))
    return result
