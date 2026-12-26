"""Reproduce the V3 context denoising selection on a separate synthetic development set."""
from collections import Counter
import json
from pathlib import Path
from random import Random
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import lab, research  # noqa: E402
from tracegraph.graph_models import Graph, Masked, OPS, fit  # noqa: E402


def rebuild(g, ops, edges):
    rows = [dict(id=x, t=t, op=OPS[o]) for x, t, o in zip(g.ids, g.times, ops)]
    return Graph(rows, [(g.ids[i], g.ids[j]) for i, j in edges])


def development(seed):
    """Independent from the evaluation generator. Perturb generic links and any two unequal roles."""
    g = research._normal(seed)
    rng = Random(seed)
    edges = [(i, j) for i, j in g.edges if rng.random() > .1]
    edges.extend((i, i+2) for i in range(len(g.ids)-2) if rng.random() < .1)
    i, j = rng.sample(range(len(g.ids)), 2)
    while g.ops[i] == g.ops[j]:
        j = rng.randrange(len(g.ids))
    ops = g.ops.copy()
    ops[i], ops[j] = ops[j], ops[i]
    return rebuild(g, ops, edges), {k: n in (i, j) for n, k in enumerate(g.ids)}


def variant(g, rng, rate, mode):
    ops = g.ops.copy()
    edges = g.edges
    if mode == "edge":
        edges = [pair for pair in edges if rng.random() >= rate]
    elif mode == "swap":
        for i in range(len(ops)):
            if rng.random() < rate:
                j = rng.randrange(len(ops))
                ops[i], ops[j] = ops[j], ops[i]
    else:
        raise ValueError("INVALID_VARIANT")
    return rebuild(g, ops, edges)


def train_reference(graphs, mode, rate):
    if mode == "mask":
        return fit("sage", graphs, research.FIT_SEED, corruption=rate)
    rng = Random(research.FIT_SEED)
    model = Masked("sage", rng)
    rows = [(n, i) for n, g in enumerate(graphs) for i in g.active]
    for epoch in range(14):
        rng.shuffle(rows)
        views = [variant(g, rng, rate, mode) for g in graphs]
        for n, i in rows:
            model.forward(views[n], i, .105 / (1 + epoch * .09), graphs[n].ops[i])
    return model


def evaluate(model, calibration, scenes):
    threshold = research.calibrate(model, calibration)
    counts = Counter()
    for g, labels in scenes:
        counts.update(lab.tally(labels, research.percentages(model, g), threshold))
    return dict(threshold=threshold, **lab.metrics(counts))


def select(train, validation, dev):
    grid = []
    for mode in ("mask", "edge", "swap"):
        for rate in (.05, .10, .20, .30):
            model = train_reference(train, mode, rate)
            for relative in (False, True):
                model.relative = relative
                grid.append(dict(mode=mode, corruption=rate, relative=relative,
                                 **evaluate(model, validation, dev)))
    return grid, max(grid, key=lambda x: x["f1"])


def main():
    train, validation = research.reference()
    dev = [development(seed) for seed in range(1000, 1120)]
    grid, winner = select(train, validation, dev)
    # No test labels, thresholds, graph IDs, or test scenes enter selection.
    v2 = fit("sage", train, research.FIT_SEED, corruption=0, relative=False)
    selected = train_reference(train, winner["mode"], winner["corruption"])
    selected.relative = winner["relative"]
    regression = [research.holdout(base+i) for base in lab.FIXED for i in range(16)]
    confirmation = [research.holdout(seed) for seed in range(2000, 2160)]
    print(json.dumps(dict(dev=grid, winner=winner,
                          results={name: dict(graphs=len(scenes), nodes=sum(len(y) for _, y in scenes),
                                              v2=evaluate(v2, validation, scenes),
                                              selected=evaluate(selected, validation, scenes))
                                   for name, scenes in (("regression", regression), ("fresh", confirmation))}),
                     allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
