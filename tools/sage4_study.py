"""Reproduce the development sweep and stress a frozen graph novelty model offline."""
import argparse
from collections import Counter
from copy import copy
from itertools import product
import json
from math import ceil
from pathlib import Path
from random import Random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph import lab, research  # noqa: E402
from tools.develop_sage import development  # noqa: E402


def select(model, validation, scenes):
    """Only the disjoint development set participates. No test scenes are constructed here."""
    def cache(samples):
        return [(g, model.logits(g), truth) for g, truth in samples]
    batches = [cache(scenes), cache([(lab._thin(g), truth) for g, truth in scenes])]
    val = [(g, model.logits(g)) for g in validation]
    results = []
    candidate = copy(model)
    for weight, penalty, guard in product((.15, .25, .35), (2., 3., 4.), (0, 1, 3)):
        candidate.weight, candidate.penalty, candidate.guard = weight, penalty, guard

        def scores(g, logits):
            return {k: round(100*v, 4) for k, v in candidate.infer(g, logits).items()}

        values = sorted(v for g, z in val for v in scores(g, z).values())
        cut = values[ceil(.95*len(values))-1]
        trials = [[(truth, scores(g, z)) for g, z, truth in batch] for batch in batches]
        for floor in (12., 15., 18., 21., 24.):
            f1 = []
            for batch in trials:
                counts = Counter()
                for truth, predicted in batch:
                    counts.update(lab.tally(truth, predicted, max(floor, cut)))
                f1.append(lab.metrics(counts)["f1"])
            results.append(dict(weight=weight, penalty=penalty, guard=guard, floor=floor,
                                f1=f1[0], dropped=f1[1], mean=sum(f1)/len(f1)))
    winner = max(results, key=lambda r: r["mean"])
    return dict(grid=results, winner=winner, matches_defaults=all(
        getattr(model, k) == winner[k] for k in ("weight", "penalty", "guard", "floor")))


def shift(seed, edits):
    """New legitimate workflow family with bursts, repeated reads and writes.

    Split a serial job into random bounded phases. Optional replacement locations
    are sampled independently of role and degree. Alternate actions may be entirely
    legitimate in their new location. Labels refer to substitution, not intent.
    """
    rng = Random(seed)
    steps = ["create"]
    for _ in range(rng.randint(2, 5)):
        steps.extend(["read"] * rng.randint(1, 4))
        if rng.random() < .4:
            steps.extend(["send", "bro", "receive"])
        steps.extend([rng.choice(["partial", "replace"]) for _ in range(rng.randint(1, 3))])
    changed = set(rng.sample(range(len(steps)), rng.randint(1, min(4, len(steps)))) if edits else ())
    for i in sorted(changed):
        steps[i] = rng.choice(sorted(set(("read", "replace", "partial", "send")) - {steps[i]}))
    edges = [(i, i+1) for i in range(len(steps)-1)]
    graph = research._build("burst", steps, edges, rng)
    return graph, {k: i in changed for i, k in enumerate(graph.ids)}


def evaluate(model, threshold, batch):
    counts, dropped = Counter(), Counter()
    whole, sparse = [], []
    for g, truth in batch:
        for view, totals, trials in ((g, counts, whole), (lab._thin(g), dropped, sparse)):
            row = lab.tally(truth, research.percentages(model, view), threshold)
            totals.update(row)
            trials.append(row)
    return dict(threshold=threshold, full=lab.metrics(counts), thinned=lab.metrics(dropped),
                confidence=lab.confidence(whole, research.FIT_SEED),
                thinned_confidence=lab.confidence(sparse, research.FIT_SEED))


def run(sweep):
    train, validation = research.reference()
    model, cut = research.ready("sage4")
    report = dict(version="tracegraph.study/4", fit_seed=research.FIT_SEED)
    if sweep:
        report["selection"] = select(model, validation, [development(i) for i in range(1000, 1120)])
        if not report["selection"]["matches_defaults"]:
            raise ValueError("SELECTION_CHANGED")
    baseline, legacy_cut = research.ready("sage")
    # No tuning or fitting inside the evaluation loop.
    for name, scenes in (
        ("fixed", [research.holdout(s+i) for s in lab.FIXED for i in range(16)]),
        ("new", [research.holdout(i) for i in range(3100, 3260)]),
        ("random_swap", [development(i) for i in range(4100, 4260)]),
        ("changed_workflow", [shift(i, True) for i in range(5100, 5260)]),
        ("valid_bursts", [shift(i, False) for i in range(6100, 6260)]),
    ):
        report[name] = dict(graphs=len(scenes), drift=lab.drift(train, scenes),
                            v3=evaluate(baseline, legacy_cut, scenes),
                            v4=evaluate(model, cut, scenes))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sweep", action="store_true", help="also reproduce 135 development configurations")
    print(json.dumps(run(parser.parse_args().sweep), indent=2, allow_nan=False))
