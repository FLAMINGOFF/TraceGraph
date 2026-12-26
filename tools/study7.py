"""Frozen V7 candidate comparison, independent review and vector output."""
from argparse import ArgumentParser
from collections import Counter
from html import escape
import json
from pathlib import Path

from tracegraph import lab, research, lab7_model
from tools import feedback_study
from tools.adaptive_study import digest, paired
from tools.develop_sage import development
from tools.sage4_study import shift
from tools.sixlab import metrics, public, study


def development_grid():
    """The only threshold search. Never reads a gate, holdout or public dataset."""
    model = lab7_model.Challenger()
    fixed = [Counter(), Counter()]
    variable = []
    for seed in range(718000, 718400):
        for j, edits in enumerate((True, False)):
            g, truth = shift(seed, edits)
            channel, baseline = model.v6.infer(g)
            if channel == "duration":
                variable.append((j, g, truth))
            else:
                fixed[j].update(lab.tally(truth, baseline, .5))
    grid = []
    for weight in (.05, .15, .25, .4):
        predictions = [(j, dict(zip(g.ids, lab7_model.pooled().posterior(g.ops,weight))), truth)
                       for j, g, truth in variable]
        for cut in (.275, .3, .325, .35, .375, .4, .425, .45):
            counters = [row.copy() for row in fixed]
            for j, values, truth in predictions:
                counters[j].update(lab.tally(truth, values, cut))
            grid.append(dict(clean=weight, cut=cut, f1=lab.metrics(counters[0])["f1"],
                             fpr=lab.metrics(counters[1])["false_positive_rate"]))
    winner = max((r for r in grid if r["fpr"] <= .006), key=lambda r: (r["f1"], -r["fpr"]))
    return dict(winner=winner, grid=grid, frozen_match=(winner["cut"], winner["clean"]) ==
                (model.cut, model.clean))


def evaluate(scenes, model):
    result, trials = {}, {}
    for name, engine in (("v5", model.v6.old), ("v6", model.v6), ("v7", model)):
        result[name], trials[name] = metrics.measure(scenes, engine, 50., detailed=name=="v7")
    result["v7"].pop("roc", None)
    result["v7"].pop("pr", None)
    if result["v7"]["f1"] is not None:
        result["paired_v6_v7"] = paired(trials["v6"], trials["v7"])
    return result


def gate(results):
    """Conjunction, not a cross-domain average. A failed control cannot be diluted."""
    reasons = []
    for domain in ("mixed", "swap", "normal"):
        for kind in ("full", "drop_edges"):
            rows = results[domain][kind]
            candidate = rows["v7"]
            key = domain+"."+kind
            old = rows["v6"]
            if candidate["coverage"] is None or candidate["coverage"] < (old["coverage"] or 0):
                reasons.append(key+".coverage")
            if domain == "normal":
                fpr = candidate["false_positive_rate"]
                if fpr is None or fpr > .006:
                    reasons.append(key+".false_alarm_budget")
                if fpr is None or old["false_positive_rate"] is None or fpr > old["false_positive_rate"]:
                    reasons.append(key+".false_alarm_regression")
            elif candidate["f1"] is None or old["f1"] is None or candidate["f1"] < old["f1"]:
                reasons.append(key+".regression")
            if domain == "mixed" and kind == "full" and (candidate["f1"] or 0) < .90:
                reasons.append(key+".target")
    return dict(eligible=not reasons, reasons=reasons, automatic_promotion=False)


def suite(start, size):
    model = lab7_model.Challenger()
    tables = {}
    for j, (name, make) in enumerate((("mixed", lambda i: shift(i, True)),
                                      ("swap", development), ("normal", lambda i: shift(i, False)))):
        scenes = [make(start+1000*j+i) for i in range(size)]
        tables[name] = dict(start=start+1000*j, full=evaluate(scenes, model),
                            drop_edges=evaluate([(lab._thin(g), truth) for g, truth in scenes], model))
    return tables


def svg(data):
    """Paired point plot with whole-scene confidence intervals for the candidate."""
    rows = [(name+" / "+version, group[version]) for name, group in data["holdout"].items()
            for version in ("full", "drop_edges") if group[version]["v7"]["f1"] is not None]
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 306" role="img">',
           '<title>TraceGraph · synthetic holdout F1 with V7 scene bootstrap intervals</title>',
           '<rect width="860" height="306" fill="white"/>',
           '<g font-family="sans-serif" font-size="13" fill="#16314b">',
           '<text x="16" y="28" font-weight="bold">Synthetic edits · F1</text>',
           '<text x="360" y="28" fill="#9e4917">□  V6</text>',
           '<text x="435" y="28" fill="#056559">●  V7 · 95% scene bootstrap</text>']
    scale = lambda x: 200 + 535*x
    for i in range(6):
        x = scale(i/5)
        out.append(f'<path d="M{x} 46V252" stroke="#d6e1ea"/><text x="{x}" y="272" text-anchor="middle">{i/5:g}</text>')
    for i, (name, series) in enumerate(rows):
        y = 73+i*49
        a, b = series["v6"]["f1"], series["v7"]["f1"]
        ci = series["v7"]["bootstrap"]["f1"]
        out.append(f'<text x="16" y="{y+4}">{escape(name.replace("_"," "))}</text>')
        out.append(f'<rect x="{scale(a)-4}" y="{y-9}" width="8" height="8" fill="#9e4917"/>')
        if ci is not None:
            out.append(f'<path d="M{scale(ci[0])} {y+6}H{scale(ci[1])}" stroke="#056559" stroke-width="2"/>')
        out.append(f'<circle cx="{scale(b)}" cy="{y+6}" r="4" fill="#056559"/>')
        out.append(f'<text x="752" y="{y+4}">{a:.3f} / {b:.3f}</text>')
    out.append('<text x="16" y="294">Unscored positives count as misses. Negative-only controls are reported separately.</text></g></svg>')
    return "".join(out)


def run(public_folder=None, manifest=None, root=None, plan=None):
    # Freeze the candidate on the gate, then evaluate even rejected candidates
    # to expose performance changes rather than silently replacing the baseline.
    validation = suite(720000, 200)
    decision = gate(validation)
    holdout = suite(730000, 500)
    model = lab7_model.Challenger()
    previous = [shift(i,True) for i in range(451000,451500)]
    data = dict(version="tracegraph.research/7", synthetic=dict(train=[710000,715999],
                development=[718000,718399], cut=model.cut, clean=model.clean),
                validation=validation, decision=decision, holdout=holdout,
                historical_mixed=evaluate(previous, model),
                independent_feedback={"status":"not_supplied"})
    if public_folder:
        data["system_anomalies"] = public.run(public_folder)
    if manifest:
        data["separate_domains"] = study.run(manifest, names=("sage4","dynamic","multiview"))
    if plan:
        data["independent_feedback"] = feedback_study.run(root, plan)
    data["digest"] = digest(data)
    return data


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("--development", action="store_true")
    for key in ("public-folder","manifest","root","plan","out"):
        p.add_argument("--"+key, type=Path)
    a = p.parse_args()
    if bool(a.root) != bool(a.plan):
        p.error("provide both --root and --plan")
    if a.development:
        if any((a.out,a.public_folder,a.plan,a.manifest)):
            p.error("development is a separate experiment")
        print(json.dumps(development_grid(),indent=2))
        return
    if a.out and (a.out.is_symlink() or not a.out.is_dir()):
        p.error("select an existing private output directory")
    result = run(a.public_folder,a.manifest,a.root,a.plan)
    if a.out:
        # Create a new directory exclusively, never overwrite earlier results.
        folder = a.out / ("study-"+result["digest"][:16])
        folder.mkdir(mode=0o700)
        (folder/"comparison.svg").write_text(svg(result),encoding="utf-8")
        (folder/"metrics.json").write_text(json.dumps(result, indent=2,allow_nan=False),encoding="utf-8")
        print(result["digest"])
    else:
        print(json.dumps(result,indent=2,allow_nan=False))


if __name__ == "__main__":
    main()
