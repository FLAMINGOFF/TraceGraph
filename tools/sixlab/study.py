"""Separate fit, calibration, selection, non-regression gate, and final reporting."""
from __future__ import annotations

from math import ceil

from tracegraph import g6models, lab, research
from tools.adaptive_study import digest, paired
from tools.dataset_benchmark import check
from tools.develop_sage import development
from tools.sage4_study import shift

from .datasets import SPLITS, suite
from .metrics import measure

VERSION = "tracegraph.sixlab/6"
DEFAULTS = ("sage", *g6models.FAMILY)
POLICY = dict(min_coverage=.80, max_fpr=.05, min_positive=10, min_negative=10,
              min_graphs=3, min_f1_gain=0., calibration_quantile=.95)


def synthetic():
    """Five disjoint input partitions. Labels indicate synthetic substitutions."""
    sets = {
        "train": {"normal": [(research._normal(i), {}) for i in range(600000, 600012)]},
        "calibration": {"normal": [(research._normal(i), {}) for i in range(600100, 600112)]},
        "select": {"swap": [development(i) for i in range(600200, 600212)]},
        "gate": {"swap": [development(i) for i in range(600300, 600312)]},
        "holdout": {"swap": [development(i) for i in range(600400, 600416)],
                    "changed": [shift(i, True) for i in range(600500, 600516)],
                    "clean": [shift(i, False) for i in range(600600, 600616)]},
    }
    stats = [dict(profile=k, split=s, observations=g.total, linked=len(g.active),
                  pairs=len(g.edges), recognized=len(g.ids))
             for s in SPLITS for k in sets[s] for g, _ in sets[s][k]]
    return sets, digest([VERSION, stats, "synthetic/1"]), stats


def support(row):
    positive = row["tp"]+row["fn"]+row["unscored_positive"]
    negative = row["tn"]+row["fp"]+row["unscored_negative"]
    return (positive >= POLICY["min_positive"] and negative >= POLICY["min_negative"]
            and row["graphs"] >= POLICY["min_graphs"] and row["f1"] is not None
            and row["false_positive_rate"] is not None and row["coverage"] is not None)


def choose(selection, incumbent):
    """Maximize the worst source F1, then minimize worst FPR, using selection only."""
    ranks = {}
    for name, profiles in selection.items():
        rows = list(profiles.values())
        if rows and all(support(r) and r["coverage"] >= POLICY["min_coverage"] and
                        r["false_positive_rate"] <= POLICY["max_fpr"] for r in rows):
            ranks[name] = (min(r["f1"] for r in rows), -max(r["false_positive_rate"] for r in rows),
                           min(r["coverage"] for r in rows), name == incumbent)
    return max(sorted(ranks), key=ranks.get) if ranks else None


def gate(candidate, incumbent, validation):
    """Veto on any source regression. A failed gate never nominates a second candidate."""
    if candidate is None:
        return dict(approved=False, reasons=["selection_insufficient"])
    reasons = set()
    if not validation[candidate] or set(validation[candidate]) != set(validation[incumbent]):
        reasons.add("profile_mismatch")
    for profile, row in validation[candidate].items():
        base = validation[incumbent].get(profile)
        if not base or not support(row) or not support(base):
            reasons.add("insufficient_support")
            continue
        if row["f1"] <= 0 or row["f1"] < base["f1"]+POLICY["min_f1_gain"]:
            reasons.add("f1_regression_or_zero")
        if row["false_positive_rate"] > min(base["false_positive_rate"], POLICY["max_fpr"]):
            reasons.add("false_positive_budget")
        if row["coverage"] < max(base["coverage"], POLICY["min_coverage"]):
            reasons.add("coverage_regression")
    return dict(approved=not reasons, reasons=sorted(reasons))


def _flatten(sets):
    return [g for key in sorted(sets) for g, _ in sets[key]]


def _calibrate(model, graphs):
    # Fixed percentile over scored calibration observations only.
    values = [research.percentages(model, g) for g in graphs]
    scores = sorted(p for row in values for p in row.values())
    if not scores:
        return None
    cut = max(getattr(model, "floor", 0.), scores[ceil(POLICY["calibration_quantile"]*len(scores))-1])
    return dict(threshold=cut, n=len(scores), response_digest=digest(values))


def run(manifest=None, names=DEFAULTS, seed=research.FIT_SEED):
    check(type(seed) is int and 0 <= seed < 2**31 and names and len(names) == len(set(names)))
    check(all(name in g6models.MODELS for name in names))
    sets, identity, stats = synthetic() if manifest is None else suite(manifest)
    train = _flatten(sets["train"])
    calibration = _flatten(sets["calibration"])
    models, cuts, skipped = {}, {}, {}
    for name in names:
        try:
            model = g6models.fit(name, train, seed)
        except ValueError as exc:
            if str(exc) != "EMPTY_TRAINING_CONTEXT":
                raise
            skipped[name] = "empty_training_context"
            continue
        cut = _calibrate(model, calibration)
        if cut is None:
            skipped[name] = "empty_calibration"
            continue
        cuts[name] = cut
        models[name] = model

    def assess(split):
        return {name: {k: measure(rows, model, cuts[name]["threshold"])[0] for k, rows in sets[split].items()}
                for name, model in models.items()}

    incumbent = names[0]
    selection = assess("select")
    winner = choose(selection, incumbent)
    validation = assess("gate")
    decision = (gate(winner, incumbent, validation) if incumbent in models else
                dict(approved=False, reasons=["incumbent_unavailable"]))
    if set(sets["select"]) != set(sets["gate"]):
        decision = dict(approved=False, reasons=["gate_domains_changed"])
    # Only now inspect holdout outcomes. Domains stay separate even for tiny cohorts.
    results = {}
    for profile, rows in sets["holdout"].items():
        table, reference = {}, None
        for name, model in models.items():
            item, trials = measure(rows, model, cuts[name]["threshold"], detailed=True)
            if name == incumbent:
                reference = trials
            elif reference is not None and item["f1"] is not None:
                item["paired_incumbent"] = paired(reference, trials, seed)
            table[name] = item
        results[profile] = dict(models=table, drift=lab.drift(train, rows),
                                gated_domain=profile in sets["gate"])
    return dict(version=VERSION, synthetic=manifest is None, dataset_digest=identity,
                recipe=dict(seed=seed, names=list(names), policy=POLICY.copy()), observations=stats,
                cuts=cuts, skipped=skipped, selection=selection, incumbent=incumbent, candidate=winner,
                validation=validation, decision=decision, holdout=results)
