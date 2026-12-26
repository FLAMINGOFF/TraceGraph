"""Learn and promote a local review policy using independently reconciled labels only."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from math import ceil
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import adaptive, lab, store
from tools import review_labels as review
from tools.adaptive_study import digest, check

VERSION = "tracegraph.feedback/5"
SPLITS = ("calibrate", "feedback", "gate", "holdout")


def blend(row, w):
    classic, neural, _ = row
    if classic is None:
        return None
    return classic if neural is None else (1-w)*classic + w*neural


def metrics(rows, policy):
    actual, observed = {}, {}
    for i, row in enumerate(rows):
        value = blend(row, policy["weight"])
        actual[i] = row[2]
        if value is not None:
            observed[i] = value
    counts = lab.tally(actual, observed, policy["threshold"])
    return lab.metrics(counts)


def calibrate(rows, weight, level=.97):
    # Only normal consensus from the dedicated calibration group sets a quantile.
    negatives = sorted(v for row in rows if row[2] is False and (v:=blend(row,weight)) is not None)
    check(len(negatives) >= 34)
    return dict(weight=weight, threshold=negatives[ceil(level*len(negatives))-1])


def quality(value):
    check(value["false_positive_rate"] is not None and value["f1"] is not None)
    return value["f1"], -value["false_positive_rate"]


def update(data):
    """Never tune on the promotion gate or on final evaluation."""
    check(tuple(sorted(data)) == tuple(sorted(SPLITS)))
    for name in ("feedback", "gate"):
        counts = Counter(y for _,_,y in data[name])
        check(counts[True]>=2 and counts[False]>=34)
    choices = [calibrate(data["calibrate"], i/4) for i in range(5)]
    feedback = [metrics(data["feedback"], option) for option in choices]
    selected = max(range(len(choices)), key=lambda i:quality(feedback[i]))
    base, proposal = choices[0], choices[selected]
    incumbent, candidate = [metrics(data["gate"], x) for x in (base, proposal)]
    ok = (quality(candidate) >= quality(incumbent) and candidate["false_positive_rate"] <= .03
          and candidate["coverage"] >= incumbent["coverage"])
    effective = proposal if ok else base
    # A strictly worse candidate is never used on the holdout. Suspend both when
    # even the incumbent is out of budget. No acquisition or enforcement action.
    if not ok and incumbent["false_positive_rate"] > .03:
        status, effective = "suspended", None
    elif not ok:
        status = "rolled_back"
    else:
        status = "retained" if effective==base else "promoted"
    return dict(version=VERSION, status=status, incumbent=base, candidate=proposal, active=effective,
                feedback=feedback, gate=dict(incumbent=incumbent,candidate=candidate),
                holdout=metrics(data["holdout"], effective) if effective else None)


def snapshot(root, packet):
    case, sid = packet["case_id"], packet["snapshot_id"]
    truth = packet["labels"]
    check(packet["version"] == review.VERSION and len(set(packet["sheets"])) == 2)
    check(isinstance(truth,dict) and 1<=len(truth)<=500
          and all(y is None or type(y) is bool for y in truth.values()))
    review.verify(root,case,sid)
    info = store.manifest(root,case,sid)
    counts = Counter(truth.values())
    stats = packet["stats"]
    check(stats["positives"] == counts[True] and stats["negatives"] == counts[False]
          and stats["unresolved"]==counts[None] and stats["total"]==len(truth))
    with closing(store.open_snapshot(root, case, sid)) as db:
        cursor = db.execute("SELECT id,kind,t,lo,hi,op,host,actor FROM events ORDER BY t,id")
        result = {}
        # The permitted projection is a sequence of disjoint 2,000-event windows.
        # Score complete windows only. No reviewer choice can become model input.
        while rows:=cursor.fetchmany(2000):
            targets = {r["id"] for r in rows} & truth.keys()
            if not targets:
                continue
            neural = dict(scores={},novel=0,excess=0)
            _, measures = adaptive.evaluate([dict(r) for r in rows], db, neural=neural)
            for key in sorted(targets):
                result[key] = (measures.get(key,{}).get("score"), neural["scores"].get(key), truth[key])
    check(result.keys()==truth.keys())
    return result, {item["sha256"] for item in info["sources"]}


def run(root, plan):
    data = review.read(plan)
    check(set(data)=={"version", "groups"} and data["version"]==1)
    check(isinstance(data["groups"],list) and len(data["groups"])<=64)
    seen, labels, sources = set(), set(), set()
    results = {name:[] for name in SPLITS}
    for group in data["groups"]:
        check(set(group)=={"split","file","digest"} and group["split"] in results)
        file = group["file"]
        check(isinstance(file,str) and Path(file).name==file and "\\" not in file)
        packet = review.read(plan.parent/file)
        check(digest(packet)==group["digest"])
        check(packet["case_id"] not in seen)
        rows, inputs = snapshot(root, packet)
        check(labels.isdisjoint(rows) and sources.isdisjoint(inputs))
        seen.add(packet["case_id"])
        labels.update(rows)
        sources.update(inputs)
        results[group["split"]].extend(rows.values())
    check(all(results.values()))
    return dict(update(results), study_digest=digest(data), sizes={k:len(v) for k,v in results.items()})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    result = run(args.root,args.plan)
    if args.output:
        args.output.parent.resolve(strict=True)
        check(not any(args.output.resolve().is_relative_to(p.resolve()) for p in (args.root, ROOT)))
        review.save(args.output,result)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__=="__main__":
    try:
        main()
    except (ValueError, TypeError, OSError, KeyError, OverflowError, AttributeError, IndexError,
            RuntimeError, sqlite3.Error):
        raise SystemExit("INVALID_FEEDBACK") from None
