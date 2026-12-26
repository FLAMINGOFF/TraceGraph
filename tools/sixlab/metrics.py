"""Scene-level paired metrics with explicit support and abstention."""
from collections import Counter
from math import sqrt

from tracegraph import lab, research


def measure(scenes, model, cut, detailed=False):
    counts = Counter()
    trials, pairs = [], []
    scored = total = 0
    for g, labels in scenes:
        values = research.percentages(model, g)
        scored += len(values)
        total += g.total
        row = lab.tally(labels, values, cut)
        counts.update(row)
        trials.append(row)
        pairs.extend((v, labels[k]) for k, v in values.items() if labels[k] is not None)
    result = lab.metrics(counts)
    tp, fp, tn, fn = (counts[k] for k in ("tp", "fp", "tn", "fn"))
    denominator = sqrt((tp+fp)*(tp+fn)*(tn+fp)*(tn+fn))
    result.update(graphs=len(scenes), observed=total, scored=scored,
                  mcc_scored=round((tp*tn-fp*fn)/denominator, 6) if denominator else None)
    positives, negatives = tp+fn+counts["missed_positive"], tn+fp+counts["missed_negative"]
    if not positives or not negatives:
        result.update(f1=None, precision=None, recall=None)
    if detailed:
        result.update(lab.curves(pairs, points=40))
        if not tp+fn or not tn+fp:
            result.update(pr=[], average_precision=None)
        if positives and negatives:
            result["bootstrap"] = lab.confidence(trials, research.FIT_SEED)
    return result, trials
