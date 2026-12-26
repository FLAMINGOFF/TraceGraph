"""Reproducible, offline anomaly ranking benchmark with held-out scenes."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter, process_time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import graph, research, store  # noqa: E402
from tracegraph.graph_models import NAMES, Graph, fit  # noqa: E402

SPLITS = {"train", "calibration", "holdout"}
SEEDS = (400, 500, 600, 700, 800)
MAX_NODES = 20_000


def require(condition):
    if not condition:
        raise ValueError("INVALID_MODEL_EXPERIMENT")


def unique(items):
    row = dict(items)
    require(len(row) == len(items))
    return row


def from_cases(root, plan):
    """Read bounded UTC windows. Labels remain separate from graph features."""
    require(isinstance(plan, dict) and set(plan) == {"version", "scenes"} and plan["version"] == 1)
    scenes = plan["scenes"]
    require(isinstance(scenes, list) and 3 <= len(scenes) <= 96)
    require({item["split"] for item in scenes} == SPLITS)
    train, calibration, holdout = [], [], []
    cases, sources, event_ids, digests = set(), set(), set(), set()
    for pos, item in enumerate(scenes):
        split = item["split"]
        keys = {"case_id", "snapshot_id", "start", "end", "split"}
        require(set(item) == keys | ({"labels"} if split == "holdout" else set()))
        case, sid = item["case_id"], store._token(item["snapshot_id"])
        require(case.casefold() not in cases)
        cases.add(case.casefold())
        low, high = item["start"], item["end"]
        require(type(low) is int and type(high) is int and -(2**63) <= low < high < 2**63)
        manifest = store.manifest(root, case, sid)
        require(manifest["rules"] == graph.RULESET and manifest["parser"] == store.PARSER)
        store.verify_index(root, case, sid)
        hashes = {row["sha256"] for row in manifest["sources"]}
        require(not sources.intersection(hashes))
        sources.update(hashes)
        for digest in hashes:
            path = store._source_path(store._case(root, case), digest)
            require(store._file_hash(path) == digest)
        with closing(store.open_snapshot(root, case, sid)) as db:
            events = [dict(row) for row in db.execute(
                "SELECT id,op,t FROM events WHERE lo>=? AND hi<? ORDER BY t,id LIMIT 2001", (low, high))]
            ids = {r["id"] for r in events}
            require(0 < len(ids) <= 2000 and not ids.intersection(event_ids))
            event_ids.update(ids)
            require(len(event_ids) <= MAX_NODES)
            observed, links = set(), []
            for key in sorted(ids):
                for digest, in db.execute(
                        "SELECT raw_digest FROM observations WHERE event_id=? AND status IN ('added','bridge')",
                        (key,)):
                    observed.add(digest)
                for source, in db.execute("SELECT src FROM edges WHERE dst=?", (key,)):
                    if source in ids:
                        links.append([source, key])
                        require(len(links) <= 6000)
            require(not digests.intersection(observed))
            digests.update(observed)
        g = Graph(events, links)
        if split == "train":
            train.append(g)
        elif split == "calibration":
            calibration.append(g)
        else:
            labels = item["labels"]
            require(isinstance(labels, dict) and set(labels) <= ids and labels)
            require(all(v is None or type(v) is bool for v in labels.values()))
            holdout.append((pos, [(g, {k: labels.get(k) for k in sorted(ids)})]))
    return train, calibration, holdout


def suite(root=None, path=None):
    if path is None:
        train, check = research.reference()
        trials = [(s, [research.holdout(s+i) for i in range(16)]) for s in SEEDS]
        return research.TRAINING, train, check, trials
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 8*1024**2)
    data = path.read_bytes()
    plan = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    return sha256(data).hexdigest(), *from_cases(root, plan)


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


def peak_mib():
    try:
        import resource
    except ImportError:
        return None
    factor = 1024**2 if sys.platform == "darwin" else 1024
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / factor, 2)


def benchmark(key, data):
    signature, train, calibration, tests = data
    start_cpu = process_time()
    start = perf_counter()
    model = fit(key, train, research.FIT_SEED)
    threshold = research.calibrate(model, calibration)
    fit_ms = (perf_counter() - start) * 1000
    counts, trials, times = Counter(), [], []
    for trial, graphs in tests:
        run = Counter()
        for scene, truth in graphs:
            t = perf_counter()
            predictions = research.percentages(model, scene)
            times.append((perf_counter() - t) * 1000)
            run.update(tally(truth, predictions, threshold))
        counts.update(run)
        trials.append(dict(trial=trial, **metrics(run)))
    values = [t["f1"] for t in trials if t["f1"] is not None]
    return dict(id=key, name=NAMES[key], training_seed=research.FIT_SEED, experiment=signature,
                threshold=threshold, trial_count=len(trials), graphs=len(times), trials=trials,
                pooled=metrics(counts),
                f1_range=[min(values), median(values), max(values)] if values else None,
                fit_calibration_ms=round(fit_ms, 3), prediction_ms=round(sum(times), 3),
                prediction_p95_ms=round(sorted(times)[ceil(.95*len(times))-1], 4),
                cpu_seconds=round(process_time() - start_cpu, 5), peak_rss_mib=peak_mib())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--algorithm", choices=tuple(NAMES))
    args = parser.parse_args()
    if bool(args.plan) != bool(args.root):
        parser.error("Specify --root and --plan together")
    if args.algorithm:
        output = benchmark(args.algorithm, suite(args.root, args.plan))
    else:
        # Fresh process per method isolates RSS, feature caches and model state.
        runs = []
        for name in NAMES:
            child = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                                    *sys.argv[1:], "--algorithm", name],
                                   capture_output=True, timeout=600)
            require(child.returncode == 0)
            runs.append(json.loads(child.stdout))
        require(len({r['experiment'] for r in runs}) == 1)
        output = dict(experiment=runs[0]["experiment"], source="local" if args.plan else "synthetic",
                      platform=sys.platform, python=sys.version.split()[0], models=runs)
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, AttributeError, TypeError, ValueError, OSError, OverflowError,
            subprocess.SubprocessError, RecursionError):
        raise SystemExit("INVALID_MODEL_EXPERIMENT") from None
