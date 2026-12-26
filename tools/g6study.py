"""Frozen synthetic regression and missing-edge controls for the V6 retrospective model."""
import argparse
import json
from collections import Counter

from tracegraph import g6route, research, lab
from tools.adaptive_study import digest, paired
from tools.develop_sage import development
from tools.sage4_study import shift
from tools.sixlab.metrics import measure


def scenario(model, cases):
    result = {}
    for test, data in [("full", cases), ("thinned", [(lab._thin(g), y) for g, y in cases])]:
        v4, _ = measure(data, model.old.branch, model.old.branch_threshold)
        v5, old = measure(data, model.old, model.old.threshold)
        v6, current = measure(data, model, model.threshold, detailed=True)
        result[test] = dict(v4=v4, v5=v5, v6=v6,
                            paired_v5_v6=paired(old, current) if v6["f1"] is not None else None)
    return result


def development_grid():
    """Reproduce the detached development search without reading any regression data."""
    model = g6route.ready()
    # Isolate the duration expert so that the exchange classifier does not
    # influence its operating point. Negative controls share the clean skeleton.
    grid = []
    examples = [(shift(i, True), shift(i, False)) for i in range(311500, 311800)]
    for weight in (0., .05, .2, .5, None):
        rows = [[], []]
        for pair in examples:
            for j, (graph, labels) in enumerate(pair):
                pred = (model.serial.smooth(graph.ops, False) if weight is None else
                        model.count.posterior(graph.ops, weight))
                rows[j].extend(zip(pred, (labels[k] for k in graph.ids)))
        for cut in (.25, .30, .35, .40, .45, .50):
            mixed, normal = rows
            tp = sum(y and p > cut for p, y in mixed)
            denominator = sum(y+(p > cut) for p, y in mixed)
            fpr = sum(p > cut for p, y in normal)/len(normal)
            grid.append(dict(clean_weight=weight, threshold=cut, f1=2*tp/denominator, fpr=fpr))
    best = max((row for row in grid if row["fpr"] <= .006), key=lambda row: row["f1"])
    # Compare displayed thresholds on a separate broad swap population. This
    # reports the frozen mixture's sensitivity, not a new test-dependent cut.
    swap = [(labels, model.predict(graph)) for graph, labels in
            (development(i) for i in range(311000, 311400))]
    sensitivity = []
    for t in range(35, 71, 5):
        totals = Counter()
        for labels, values in swap:
            totals.update(lab.tally(labels, values, t/100))
        sensitivity.append(dict(display_cut=t, **lab.metrics(totals)))
    return dict(duration=grid, best=best, swap_sensitivity=sensitivity,
                matches_duration=best["clean_weight"] == .2 and best["threshold"] == model.cut)


def run():
    model = g6route.ready()
    suites = {
        "fixed": [research.holdout(b+i) for b in lab.FIXED for i in range(16)],
        "new": [research.holdout(3100+i) for i in range(160)],
        "random_swap": [development(4100+i) for i in range(160)],
        "changed_workflow": [shift(5100+i, True) for i in range(160)],
        "valid_bursts": [shift(6100+i, False) for i in range(160)],
        "additional_changes": [shift(81000+i, True) for i in range(500)],
        "additional_valid": [shift(82000+i, False) for i in range(500)],
        "fresh_swap": [development(450000+i) for i in range(500)],
        "fresh_changes": [shift(451000+i, True) for i in range(500)],
        "fresh_valid": [shift(452000+i, False) for i in range(500)],
    }
    results = {k: scenario(model, cases) for k, cases in suites.items()}
    return dict(version="tracegraph.edit-study/6", synthetic=True, results=results,
                support_ceiling=model.density, duration_cut=model.cut, digest=digest(results))


def latex(data):
    def cell(value):
        return f"{value:.4f}" if value is not None else "--"
    rows = [r"\begin{tabular}{lrrrrrr}", r"Scenario & Graphs & V4 F1 & V5 F1 & V6 F1 & V6 FPR & Thin F1 \\", r"\hline"]
    for name, row in data["results"].items():
        full = row["full"]
        vals = [cell(full[model]["f1"]) for model in ("v4", "v5", "v6")]
        rows.append(" & ".join([name.replace("_", " "), str(full["v6"]["graphs"]), *vals,
                                 cell(full["v6"]["false_positive_rate"]), cell(row["thinned"]["v6"]["f1"])]) + r" \\")
    return "\n".join([*rows, r"\end{tabular}"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--latex", action="store_true")
    parser.add_argument("--development", action="store_true")
    args = parser.parse_args()
    if args.development and args.latex:
        parser.error("choose either development or latex")
    data = development_grid() if args.development else run()
    print(latex(data) if args.latex else json.dumps(data, indent=2, allow_nan=False))
