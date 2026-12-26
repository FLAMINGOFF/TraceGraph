"""Window-local, prequential behavior graph. No identifiers enter the returned metrics."""
from collections import Counter, defaultdict
import json
from math import log2, log, tanh, sqrt
from random import Random

from .graph_models import dot, softmax, weights
from .cloud import _usable
from .observed import batch_keys, source_scope, token, TENANT_SOURCES


def divergence(left, right):
    """Jensen-Shannon divergence of empirical activity distributions, in bits."""
    if not left or not right:
        return None
    n, m = left.total(), right.total()
    value = 0.
    for key in sorted(left.keys() | right.keys()):
        p, q = left[key]/n, right[key]/m
        mid = (p+q)/2
        value += sum(.5*x*log2(x/mid) for x in (p, q) if x)
    return round(max(0., min(1., value)), 6)


def project(events, db=None):
    """Recover only scoped activity keys, preserving the original uncertainty bounds."""
    if len(events) > 2000:
        raise ValueError("MODEL_BUDGET")
    metadata = {}
    if db is not None:
        for marks, chunk in batch_keys({e["id"] for e in events}):
            for key, raw in db.execute(f"SELECT id,meta FROM events WHERE id IN ({marks})", chunk):
                meta = json.loads(raw)
                metadata[key] = {k: meta[k] for k in ("scope", "action", "object_type", "principal") if k in meta}
    for e in events:
        kind, host, op = e.get("kind"), e.get("host"), e.get("op")
        if not kind or not _usable(host):
            continue
        meta = metadata.get(e["id"], e.get("meta") or {})
        if isinstance(meta, str):
            meta = json.loads(meta)
        if kind in TENANT_SOURCES and not _usable(meta.get("scope")):
            continue
        detail = (meta.get("action"), meta.get("object_type"))
        if all(isinstance(v, str) and _usable(v) for v in detail):
            activity = token("raw", detail)
        elif op and op != "other":
            activity = token("semantic", op)
        else:
            continue
        device = token(source_scope(dict(e, meta=meta)), host)
        actor = e.get("actor")
        principal = meta.get("principal")
        if _usable(actor):
            subject = token(device, "actor", actor)
        elif isinstance(principal, str) and _usable(principal):
            subject = token(device, "principal", principal)
        else:
            subject = None
        lo, hi = e.get("lo", e["t"]), e.get("hi", e["t"])
        if not lo <= e["t"] <= hi:
            raise ValueError("INVALID_TIME")
        yield device, (lo, hi, e["id"], subject, activity)


def _cohorts(rows):
    """Unordered connected components of overlapping time intervals."""
    block, high = [], None
    for row in sorted(rows):
        lo, hi = row[:2]
        if high is not None and lo > high:
            yield block
            block = []
        high = max(hi, high) if block else hi
        block.append(row)
    if block:
        yield block


class OnlineSAGE:
    """Inductive, relation-wise mean aggregation with a trainable shared head.

    Event nodes carry one-hot actions. Pool previous neighbors at each typed
    context vertex. For every observed candidate class, an MLP consumes that
    coordinate of the neighborhood means, with a residual host prior. The same
    weights score all classes. The identity of a class is not an input feature.
    """
    def __init__(self):
        rng = Random(5)
        self.layer = weights(rng, 5, 9)
        self.out = weights(rng, 1, 5)[0]
        self.trained = self.novel = self.excess = 0
        self.values = {}

    def forward(self, graph, actor, labels):
        src = list(graph._sources(actor))
        rows = [(graph.weights[u], graph.strength[u]) for u in src]
        rows += [(Counter(), 0)]*(4-len(rows))
        mass, n = rows[0]
        packets, logits = [], []
        for action in labels:
            agg = [counts[action]/degree if degree else 0. for counts,degree in rows]
            x = agg + [a*degree/(degree+4) for a,(_,degree) in zip(agg,rows)] + [1.]
            z = [tanh(dot(w,x)) for w in self.layer]
            logits.append(log((mass[action]+1)/(n+len(labels))) + dot(self.out, z))
            packets.append((x,z))
        return packets, softmax(logits)

    def observe(self, graph, group):
        # Do not update within a simultaneous batch, even across actors.
        labels = sorted(graph.weights["device",])
        if len(labels) > 32:
            self.excess += len(group)
            return
        by_actor = defaultdict(list)
        for _,_,key,actor,action in group:
            if action not in labels:
                self.novel += 1
            else:
                by_actor[actor].append((key, action))
        if len(labels) < 2 or not by_actor:
            return
        grad = [[0.]*9 for _ in self.out]
        head = [0.]*len(self.out)
        seen = 0
        for actor, pairs in by_actor.items():
            packets, pred = self.forward(graph, actor, labels)
            truth = Counter(act for _, act in pairs)
            if self.trained >= 8:
                for key, action in pairs:
                    self.values[key] = round(100*(1-pred[labels.index(action)]), 4)
            for action, (x, z), p in zip(labels, packets, pred):
                residual = p*len(pairs)-truth[action]
                for j, unit in enumerate(z):
                    head[j] += residual*unit
                    delta = residual*self.out[j]*(1-unit*unit)
                    for k, value in enumerate(x):
                        grad[j][k] += delta*value
            seen += len(pairs)
        rate = .2/(seen*sqrt(1+self.trained/200))
        for j, row in enumerate(self.layer):
            self.out[j] -= rate*head[j]
            for k in range(len(row)):
                row[k] -= rate*grad[j][k]
        self.trained += seen


class BehaviorGraph:
    """Directed weighted edges host→action, actor→action and prior state→action.

    The prior state is a set of actions, never an arbitrary ordering of simultaneous
    events. Partial pooling toward the host supplies a cold-actor fallback. This
    model learns unlabelled behavior, not a normality or threat classification.
    """
    def __init__(self):
        self.weights = defaultdict(Counter)
        self.strength = Counter()
        self.last = {}

    def _sources(self, subject):
        yield ("device",)
        if subject:
            yield ("actor", subject)
            if subject in self.last:
                yield ("state", self.last[subject])
                yield ("local", subject, self.last[subject])

    def step(self, group):
        states = defaultdict(set)
        predicted = {}
        for _, _, key, actor, observed in group:
            if actor:
                states[actor].add(observed)
            history = self.strength["device",]
            if history < 2:
                continue
            prob = 0.
            evidence = "host"
            for src in self._sources(actor):
                n = self.strength[src]
                if not n:
                    continue
                matched = self.weights[src][observed]
                if src[0] == "device":
                    prob = matched/(n+1)
                else:
                    prob = (matched+4*prob)/(n+4)
                    if src[0] in ("actor", "local"):
                        evidence = "actor"
            predicted[key] = dict(event_id=key, score=round(100*(1-prob), 4),
                                  level=evidence, history=history, support=self.weights["device",][observed])
        # All predictions precede all updates, including updates by other actors.
        for _, _, _, actor, observed in group:
            for src in self._sources(actor):
                self.weights[src][observed] += 1
                self.strength[src] += 1
        self.last.update({a: frozenset(values) for a, values in states.items()})
        return predicted


def evaluate(events, db=None, *, neural=None):
    groups = defaultdict(list)
    actors = set()
    for device, item in project(events, db):
        groups[device].append(item)
        if item[3] is not None:
            actors.add(item[3])
    values = {}
    drift_sum = drift_n = 0
    for rows in groups.values():
        graph = BehaviorGraph()
        net = OnlineSAGE() if neural is not None else None
        early, late = Counter(), Counter()
        for block in _cohorts(rows):
            dest = early if early.total() < len(rows)/2 else late
            dest.update(r[-1] for r in block)
            if net:
                net.observe(graph, block)
            values.update(graph.step(block))
        if net:
            neural["scores"].update(net.values)
            neural["novel"] += net.novel
            neural["excess"] += net.excess
        js = divergence(early, late)
        if js is not None:
            drift_sum += len(rows)*js
            drift_n += len(rows)
    report = dict(scored=len(values), abstained=len(events)-len(values), hosts=len(groups), actors=len(actors),
                  ood=sum(item["support"] == 0 for item in values.values()),
                  drift=round(drift_sum/drift_n, 6) if drift_n else None)
    return report, values


def summary(events, db=None):
    neural = dict(scores={}, novel=0, excess=0)
    result, entries = evaluate(events, db, neural=neural)
    scores = neural.pop("scores")
    ordered = sorted(scores, key=lambda key: (-scores[key],key))
    neural.update(scored=len(scores), abstained=len(events)-len(scores),
                  ranked=[dict(event_id=k, score=scores[k]) for k in ordered[:24]])
    result["ranked"] = sorted(entries.values(), key=lambda e: (-e["score"], e["event_id"]))[:24]
    return result, neural
