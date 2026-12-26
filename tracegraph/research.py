"""Model comparison and local event ranking. No model creates or edits evidence."""
from __future__ import annotations

from collections import Counter
from copy import copy
from functools import lru_cache
from math import ceil
from random import Random
import threading

from .graph_models import Autoencoder, Forest, Graph, Masked, Temporal, fit, NAMES, OPS, EXTENDED, CATALOG

TRAINING = "synthetic-workflows/3"
EXTENDED_TRAINING = "synthetic-workflows/4"
FIT_SEED = 9216
_LOCK = threading.Lock()


def _build(prefix, ops, edges, timing):
    t = 0
    rows = []
    for i, op in enumerate(ops):
        t += timing.randint(60_000, 1_600_000)
        rows.append(dict(id=f"{prefix}:{i}", op=op, t=t))
    return Graph(rows, [(rows[a]["id"], rows[b]["id"]) for a, b in edges])


def _normal(seed):
    """Directed synthetic workflows generated before calibration or evaluation."""
    rng = Random(seed)
    steps = ["create", "read", "replace"]
    for _ in range(rng.randrange(1, 4)):
        steps.extend(rng.choice([["read", "partial"], ["read", "replace"],
                                 ["read", "send", "bro", "receive", "replace"]]))
    steps += ["read", rng.choice(["replace", "partial"])]
    edges = [(i, i+1) for i in range(len(steps)-1)]
    for _ in range(rng.randrange(1, 4)):
        writer = rng.choice([j for j, x in enumerate(steps) if x == "replace"])
        edges.append((writer, len(steps)))
        steps.append("read")
    return _build(f"workflow{seed}", steps, edges, rng)


def reference():
    """Disjoint generated cases. No records from the active case are used for fitting."""
    return ([_normal(s) for s in range(10)], [_normal(s) for s in range(101, 113)])


def holdout(seed):
    """Different generator with fan-in and side jobs. Labels describe deliberate substitutions."""
    rng = Random(seed)
    ops = ["create", "replace", "read", "partial"]
    edges = [(0, 1), (1, 2), (2, 3)]
    writers = []
    for _ in range(rng.randint(2, 5)):
        start = len(ops)
        ops += ["replace", "read"]
        edges.extend([(0, start), (start, start+1)])
        if rng.random() < .6:
            ops += ["send", "bro", "receive"]
            edges.extend((i, i+1) for i in range(start+1, start+4))
        edges.append((len(ops)-1, len(ops)))
        writers.append(len(ops))
        ops.append("replace")
    reads = []
    for i in writers:
        reads.append(len(ops))
        edges.append((i, len(ops)))
        ops.append("read")
    edges.extend((i, len(ops)) for i in reads)
    ops.extend(["replace", "read"])
    edges.append((len(ops)-2, len(ops)-1))
    # Swap two unequal categories. Operation frequencies and topology are unchanged.
    i = rng.choice(reads)
    j = rng.choice([k for k in range(1, len(ops)) if ops[k] != ops[i]])
    ops[i], ops[j] = ops[j], ops[i]
    graph = _build(f"evaluation{seed}", ops, edges, rng)
    labels = {key: n in (i, j) for n, key in enumerate(graph.ids)}
    return graph, labels


def percentages(model, graph):
    return {key: round(100 * value, 4) for key, value in model.predict(graph).items()}


def calibrate(model, graphs):
    """Fixed upper tail on uncensored, independently generated reference cases."""
    values = sorted(value for g in graphs for value in percentages(model, g).values())
    if not values:
        raise ValueError("EMPTY_CALIBRATION")
    return max(getattr(model, "floor", 0.), values[ceil(.95 * len(values)) - 1])


@lru_cache(maxsize=len(CATALOG))
def ready(name):
    train, validation = reference()
    model = fit(name, train, FIT_SEED)
    return model, calibrate(model, validation)


@lru_cache(maxsize=1)
def _common():
    frequencies = Counter(op for g in reference()[0] for op in g.ops)
    return sorted(frequencies, key=lambda i: (-frequencies[i], i))


def _explain(model, graph, values, ranked):
    """Measure score sensitivity to a single replacement. No change to the evidence graph."""
    probe = {}
    if isinstance(model, Temporal):
        model.forward(graph, probe=probe)
    indices = {key: pos for pos, key in enumerate(graph.ids)}
    rows = []
    for key in ranked:
        i = indices[key]
        op = graph.ops[i]
        alternative = next(v for v in _common() if v != op)
        trial = copy(graph)
        trial._contexts = {}
        trial.ops = graph.ops.copy()
        trial.ops[i] = alternative
        if isinstance(model, Temporal):
            # The current operation is predicted before updating the recurrent state.
            new = 1 - probe[i][alternative]
        elif isinstance(model, Masked):
            new = model.forward(trial, i)
        elif isinstance(model, Forest):
            new = model.score_one(trial, i)
        elif isinstance(model, Autoencoder):
            losses = [1 - model.edge(trial, j, i) for j in trial.parents[i]]
            losses.extend(1 - model.edge(trial, i, j) for j in trial.children[i])
            new = sum(losses) / len(losses)
        else:
            # Some v4 methods change the entire context on replacement. Recompute
            # rather than approximating the local effect with frozen neighbors.
            new = model.predict(trial).get(key)
            if new is None:
                continue
        delta = round(values[key] - round(100 * new, 4), 4)
        rows.append(dict(event_id=key, score=values[key], alternative=OPS[alternative], delta=delta,
                         explanation=f"{OPS[op]} → {OPS[alternative]} · Δ {delta:+.2f} pp"))
    return rows


def score(trace, params, cancelled=lambda: False, *, db=None):
    """Offline, bounded novelty ranking. The frozen query and its results stay untouched."""
    name = params.get("algorithm", "all")
    if not isinstance(name, str) or (name not in ("all", "extended") and name not in CATALOG):
        raise ValueError("INVALID_ALGORITHM")
    if cancelled():
        raise ValueError("CANCELLED")
    events = trace["events"]
    ids = {r["id"] for r in events}
    links = [link for link in trace["links"] if link[0] in ids and link[1] in ids]
    graph = Graph(events, links)
    outputs = []
    family = NAMES if name == "all" else EXTENDED if name == "extended" else {name: CATALOG[name]}
    for key, label in family.items():
        if cancelled():
            raise ValueError("CANCELLED")
        # Do not train the same weights concurrently in two open cases.
        with _LOCK:
            model, threshold = ready(key)
        values = percentages(model, graph)
        if cancelled():
            raise ValueError("CANCELLED")
        ranked = sorted(values, key=lambda k: (-values[k], k))
        limit = 24 if key in NAMES or len(events) <= 100 else 8 if len(events) <= 500 else 3
        unknown = len(events)-len(graph.ids)
        isolated = len(graph.ids)-len(graph.active)
        outputs.append(dict(id=key, name=label, threshold=threshold, scored=len(values),
                            reasons=dict(unknown=unknown, isolated=isolated,
                                         other=len(graph.active)-len(values)),
                            abstained=len(events) - len(values),
                            flagged=sum(x > threshold for x in values.values()),
                            ranked=_explain(model, graph, values, ranked[:limit])))
    result = dict(models=outputs, events=len(events), truncated=trace["truncated"], training=TRAINING)
    if name in EXTENDED or name == "extended":
        from .model_v4 import activity_scores, transition_scores
        if name in ("extended", "sage4"):
            from . import adaptive, adaptive_structure
            result["adaptive"], result["online_sage"] = adaptive.summary(events, db)
            result["structural"] = adaptive_structure.summary(graph)
            from . import g6route, g6dynamic
            if cancelled():
                raise ValueError("CANCELLED")
            with _LOCK:
                g6route.ready()
                g6dynamic.ready()
            result["candidate_v6"] = g6route.summary(graph)
            result["dynamic_v6"] = g6dynamic.summary(graph)
        result["training"] = EXTENDED_TRAINING
        earlier = transition_scores(events, db)
        result["transition"] = dict(scored=len(earlier), abstained=len(events)-len(earlier),
                                    ranked=sorted(earlier.values(), key=lambda x: (-x["score"], x["event_id"]))[:24])
        local = activity_scores(events, db)
        result["activity"] = dict(scored=len(local), abstained=len(events)-len(local),
                                  ranked=sorted(local.values(), key=lambda x: (-x["score"], x["event_id"]))[:24])
    return result
