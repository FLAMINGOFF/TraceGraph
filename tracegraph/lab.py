"""Reproducible graph experiments. The desktop endpoint never reads active case data."""
from __future__ import annotations

from collections import Counter
import csv
from hashlib import sha256
import json
from math import ceil, log2
from pathlib import Path
from random import Random
from copy import copy
import secrets
import tempfile
from time import perf_counter

from . import research
from .adapters import canonical
from .graph_models import Graph, CATALOG as NAMES, EXTENDED, fit

VERSION = "tracegraph.lab/4.0"
FIXED = (400, 500, 600, 700, 800)


def tally(truth, predictions, threshold):
    counts = Counter()
    for key, label in truth.items():
        if label is None:
            counts['unknown'] += 1
        elif key not in predictions:
            counts['missed_positive' if label else 'missed_negative'] += 1
        elif predictions[key] > threshold:
            counts['tp' if label else 'fp'] += 1
        else:
            counts['fn' if label else 'tn'] += 1
    return counts


def metrics(counts):
    def ratio(n, d):
        return round(n / d, 6) if d else None
    tp, fp, tn, fn, mp, mn, unknown = [
        counts.get(k, 0) for k in ("tp", "fp", "tn", "fn", "missed_positive", "missed_negative", "unknown")]
    # Abstentions on known positives count against overall recall and F1.
    return dict(tp=tp, fp=fp, tn=tn, fn=fn, unscored_positive=mp, unscored_negative=mn,
                unknown=unknown, precision=ratio(tp, tp+fp), recall=ratio(tp, tp+fn+mp),
                f1=ratio(2*tp, 2*tp+fp+fn+mp), false_positive_rate=ratio(fp, fp+tn),
                coverage=ratio(tp+fp+tn+fn, tp+fp+tn+fn+mp+mn))


def curves(rows, points=128):
    """Group tied scores, then compute exact AUC and non-interpolated average precision."""
    bins = {}
    for score, truth in rows:
        bins.setdefault(score, [0, 0])[int(truth)] += 1
    pos = sum(v[1] for v in bins.values())
    neg = sum(v[0] for v in bins.values())
    roc = [[0., 0.]] if pos and neg else []
    pr = [[0., 1.]] if pos else []
    auc = ap = tp = fp = 0
    for score in sorted(bins, reverse=True):
        n, p = bins[score]
        tp += p
        fp += n
        if pos and neg:
            auc += (tp - p / 2) * n / (neg * pos)
            roc.append([fp / neg, tp / pos])
        if pos:
            ap += (p / pos) * (tp / (tp + fp))
            pr.append([tp / pos, tp / (tp + fp)])

    def trim(pairs):
        if len(pairs) > points:
            pairs = [pairs[i * (len(pairs)-1) // (points-1)] for i in range(points)]
        return [[round(x, 8), round(y, 8)] for x, y in pairs]
    return dict(roc=trim(roc), pr=trim(pr), roc_auc=round(auc, 6) if roc else None,
                average_precision=round(ap, 6) if pr else None, curve_scored=pos+neg)


def drift(training, tests):
    """Jensen-Shannon divergence, in bits, of the known operation mixes."""
    left = Counter(op for g in training for op in g.ops)
    right = Counter(op for g, _ in tests for op in g.ops)
    value = None
    if left and right:
        a, b = left.total(), right.total()
        value = 0.
        for op in sorted(left.keys() | right.keys()):
            p, q = left[op] / a, right[op] / b
            mid = (p + q) / 2
            value += sum(0.5 * x * log2(x / mid) for x in (p, q) if x)
        value = round(value, 8)
    return dict(js=value, train_known=left.total(), holdout_known=right.total())


def confidence(trials, seed, repetitions=400):
    """Resample whole scenes rather than treating correlated nodes as independent."""
    rng = Random(seed)
    columns = ("f1", "precision", "recall", "coverage")
    samples = {field: [] for field in columns}
    if len(trials) > 1:
        for _ in range(repetitions):
            total = Counter()
            for _ in trials:
                total.update(rng.choice(trials))
            outcome = metrics(total)
            for field in columns:
                if outcome[field] is not None:
                    samples[field].append(outcome[field])
    result = {}
    for field, values in samples.items():
        values.sort()
        n = len(values)
        result[field] = ([values[ceil(.025*n)-1], values[ceil(.975*n)-1]]
                         if n >= max(2, repetitions//2) else None)
    return dict(result, method="scene-bootstrap-95", repetitions=repetitions,
                defined={k: len(v) for k, v in samples.items()})


def _thin(g, rng=None):
    """Remove every fifth edge by default, or sample the same number without replacement."""
    events = [dict(id=key, t=g.times[i], op=research.OPS[g.ops[i]]) for i, key in enumerate(g.ids)]
    removed = set(range(0, len(g.edges), 5))
    if rng is not None:
        removed = set(rng.sample(range(len(g.edges)), len(removed)))
    for row, role in zip(events, g.roles):
        row["kind"] = role[0]
    edges = [(g.ids[i], g.ids[j], g.relations.get((i, j), "adjacent"))
             for n, (i, j) in enumerate(g.edges) if n not in removed]
    result = Graph(events, edges)
    result.total = g.total
    return result


def _check(cancelled):
    if cancelled():
        raise ValueError("CANCELLED")


def _fit(name, seed, train, validation, percentile, noise, relative):
    model = fit(name, train, seed, corruption=noise / 100, relative=relative)
    return model, _cut(model, validation, percentile)


def _cut(model, validation, percentile):
    values = sorted(v for g in validation for v in research.percentages(model, g).values())
    if not values:
        raise ValueError("EMPTY_CALIBRATION")
    return max(getattr(model, "floor", 0.), values[ceil(percentile * len(values) / 100) - 1])


def transitions(g):
    return Counter((g.ops[i], g.ops[j]) for i, j in g.edges)


def transition_distance(training, graph):
    """Jensen-Shannon divergence in bits between directed operation-pair distributions."""
    test = transitions(graph)
    if not training or not test:
        return 1.
    a, b = training.total(), test.total()
    value = 0.
    for k in training.keys() | test.keys():
        p, q = training[k] / a, test[k] / b
        mid = (p + q) / 2
        value += sum(.5*x*log2(x/mid) for x in (p, q) if x)
    return round(value, 8)


def local_policy(model, train, calibration, percentile):
    """A split-calibration guard fitted without access to held-out events or labels."""
    if len(calibration) < 10:
        raise ValueError("INSUFFICIENT_REFERENCE")
    pairs = Counter()
    for graph in train:
        pairs.update(transitions(graph))
    distances, coverage, values = [], [], []
    for g in calibration:
        scores = research.percentages(model, g)
        if len(scores) < 8:
            raise ValueError("INSUFFICIENT_REFERENCE")
        values.extend(scores.values())
        distances.append(transition_distance(pairs, g))
        coverage.append(len(scores)/g.total)
    # Two independent bounds, not a claimed joint false-positive guarantee.
    n = len(calibration)
    policy = dict(min_scored=8, min_coverage=sorted(coverage)[ceil(.05*n)-1],
                  max_pair_js=sorted(distances)[ceil(.95*n)-1], calibration_scores=len(values),
                  calibration_graphs=n, threshold=sorted(values)[ceil(percentile*len(values)/100)-1])
    return pairs, policy


def screened(model, scene, policy=None):
    values = research.percentages(model, scene)
    if policy is None:
        return values, None
    pairs, limits = policy
    if len(values) < limits["min_scored"]:
        return {}, "small_sample"
    if len(values)/scene.total < limits["min_coverage"]:
        return {}, "low_coverage"
    if transition_distance(pairs, scene) > limits["max_pair_js"]:
        return {}, "transition_shift"
    return values, None


def _hash(data):
    return sha256(canonical(data).encode()).hexdigest()


def synthetic():
    train, validation = research.reference()
    tests = [research.holdout(base+i) for base in FIXED for i in range(16)]
    return train, validation, tests


def experiment(params, cancelled=lambda: False, *, data=None, source=None, points=128):
    """Synthetic by default. Local data is supplied by a separate trusted CLI only."""
    _check(cancelled)
    name = params.get("algorithm", "sage")
    seed = params.get("seed", research.FIT_SEED)
    percentile = params.get("percentile", 95)
    noise = params.get("corruption", 30)
    if (not isinstance(name, str) or name not in NAMES or type(seed) is not int
            or not 0 <= seed < 2**31 or type(percentile) is not int or not 80 <= percentile <= 99
            or type(noise) is not int or not 0 <= noise <= 75):
        raise ValueError("INVALID_EXPERIMENT")
    guarded = params.get("guarded", False)
    if type(guarded) is not bool or guarded and data is None:
        raise ValueError("INVALID_EXPERIMENT")
    train, validation, tests = synthetic() if data is None else data
    dataset = "synthetic-regression/2" if data is None else "local-" + source
    options = dict(id=name, name=NAMES[name], seed=seed, percentile=percentile, version=VERSION,
                   dataset=dataset, training=("local-" + source if data is not None else
                      research.EXTENDED_TRAINING if name in EXTENDED else research.TRAINING),
                   corruption=noise if name in ("sage", "sage4", "ensemble") else 0)
    options["guarded"] = guarded
    start = perf_counter()
    model, threshold = _fit(name, seed, train, validation, percentile, noise, True)
    policy = local_policy(model, train, validation, percentile) if guarded else None
    if policy is not None:
        threshold = policy[1]["threshold"]
    rejected = Counter()
    fit_ms = round((perf_counter() - start) * 1000, 3)
    scores, durations, trials = [], [], []
    counts, edge_loss, random_loss = Counter(), Counter(), Counter()
    graph_counts = []
    rng = Random(seed)
    for scene, labels in tests:
        _check(cancelled)
        start = perf_counter()
        values, cause = screened(model, scene, policy)
        if cause:
            rejected[cause] += 1
        durations.append((perf_counter() - start) * 1000)
        scores.extend((v, labels[k]) for k, v in values.items() if labels[k] is not None)
        trial = tally(labels, values, threshold)
        counts.update(trial)
        trials.append(metrics(trial))
        graph_counts.append(trial)
        random_loss.update(tally(labels, screened(model, _thin(scene, rng), policy)[0], threshold))
        edge_loss.update(tally(labels, screened(model, _thin(scene), policy)[0], threshold))
    ablations = [dict(name="drop-20pct-edges", **metrics(edge_loss)),
                 dict(name="random-20pct-edges", **metrics(random_loss))]
    if not guarded and name == "sage4":
        for label in ("v3", "no-neural", "no-fanout-guard"):
            other = copy(model)
            if label == "v3":
                other = model.net
            elif label == "no-neural":
                other.weight = 0.
            else:
                other.guard = 0
            cut = _cut(other, validation, percentile)
            reduced = Counter()
            for g, truth in tests:
                _check(cancelled)
                reduced.update(tally(truth, research.percentages(other, g), cut))
            ablations.append(dict(name=label, threshold=cut, **metrics(reduced)))
    if not guarded and name == "sage":
        for label, amount, relative in (("v2", 0, False), ("no-denoising", 0, True),
                                        ("no-relative", noise, False)):
            _check(cancelled)
            other, cut = _fit(name, seed, train, validation, percentile, amount, relative)
            reduced = Counter()
            for g, truth in tests:
                _check(cancelled)
                reduced.update(tally(truth, research.percentages(other, g), cut))
            ablations.append(dict(name=label, threshold=cut, **metrics(reduced)))
    return dict(**options, run_id=_hash(options), threshold=threshold, fit_ms=fit_ms,
                p95_ms=round(sorted(durations)[ceil(.95 * len(durations)) - 1], 4),
                graphs=len(tests), nodes=sum(len(y) for _, y in tests), pooled=metrics(counts),
                guard=dict(limits=policy[1], abstained=dict(rejected)) if policy else None,
                confidence=confidence(graph_counts, seed),
                split=dict(train=len(train), calibration=len(validation), holdout=len(tests)),
                drift=drift(train, tests), ablation=ablations, **curves(scores, points),
                trials=trials if data is not None else [])


def _svg(rows, kind, name):
    title = "ROC" if kind == "roc" else "Precision–recall"
    x_label, y_label = ("False positive rate", "True positive rate") if kind == "roc" else ("Recall", "Precision")
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="720" height="500" viewBox="0 0 720 500">',
             '<rect width="720" height="500" fill="#fff"/>',
             '<g fill="#102b3b" font-family="sans-serif" font-size="14">',
             f'<text x="88" y="34" font-size="21" font-weight="bold">{name} · {title}</text>']
    for i in range(6):
        x, y = 88 + i*116, 420-i*72
        parts += [f'<path d="M{x} 60V420 M88 {y}H668" fill="none" stroke="#d6e2e8"/>',
                  f'<text text-anchor="middle" x="{x}" y="443">{i/5:.1f}</text>',
                  f'<text text-anchor="end" x="76" y="{y+5}">{i/5:.1f}</text>']
    if rows:
        points = " ".join(f"{88+580*x:.3f},{420-360*y:.3f}" for x, y in rows)
        parts.append(f'<polyline points="{points}" fill="none" stroke="#00766f" stroke-width="2.5"/>')
    else:
        parts.append('<text text-anchor="middle" x="378" y="245">Insufficient labeled observations</text>')
    parts += [f'<text text-anchor="middle" x="378" y="478">{x_label}</text>',
              f'<text transform="translate(32 240) rotate(-90)" text-anchor="middle">{y_label}</text>',
              '</g></svg>']
    return "\n".join(parts)


def export(params, cancelled=lambda: False, *, data=None, source=None):
    """Export only aggregate statistics, no source names, example identifiers or model payloads."""
    parent = Path(params["path"])
    if not parent.is_dir() or parent.is_symlink():
        raise ValueError("INVALID_EXPORT_LOCATION")
    run = experiment(params, cancelled, data=data, source=source, points=20002)
    with tempfile.TemporaryDirectory(dir=parent) as temp:
        folder = Path(temp) / "lab"
        folder.mkdir(mode=0o700)
        (folder / "run.json").write_text(canonical(run), encoding="utf-8")
        with (folder / "metrics.csv").open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["variant", "threshold", *run["pooled"]])
            writer.writerow(["full", run["threshold"], *run["pooled"].values()])
            for row in run["ablation"]:
                writer.writerow([row["name"], row.get("threshold", run["threshold"]),
                                 *(row[k] for k in run["pooled"])])
        with (folder / "curves.csv").open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["curve", "x", "y"])
            for kind in ("roc", "pr"):
                writer.writerows([kind, *row] for row in run[kind])
                (folder / (kind + ".svg")).write_text(_svg(run[kind], kind, run["name"]), encoding="utf-8")
        manifest = {p.name: sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
        (folder / "checksums.json").write_text(canonical(manifest), encoding="utf-8")
        dest = parent / ("TraceGraph-lab-" + secrets.token_hex(8))
        _check(cancelled)
        folder.rename(dest)
    return dict(folder=dest.name, digest=_hash(manifest))
