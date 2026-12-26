"""Aggregate a pinned OpTC label file offline, without extracting paths or emitting logs."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import graph, research, store  # noqa: E402
from tracegraph.graph_models import Graph
from tracegraph.model_v4 import activity_scores, transition_scores  # noqa: E402
from tracegraph.adapters import InvalidRow  # noqa: E402

COMMIT = "64c9f9b2e1a15bf3c2789d89d93dc0724cb0d4fa"
MALICIOUS = "0296ea2e82cfc19df10617e447f79c52ee752059"
ADMIN = "b03582b5f567de215cab59c518a51232a9ecd41c"
MAX_ZIP = 512 * 1024**2
MAX_DATA = 4 * 1024**3
MAX_ROWS = 5_000_000
SAMPLE = 2_000


def check(condition):
    if not condition:
        raise ValueError("INVALID_PUBLIC_SAMPLE")


def blob_id(path):
    size = path.stat().st_size
    check(not path.is_symlink() and path.is_file() and 0 < size <= MAX_ZIP)
    # Git object identity for this repository's SHA-1 object format.
    h = hashlib.sha1(f"blob {size}\0".encode("ascii"), usedforsecurity=False)
    with path.open("rb") as f:
        for part in iter(lambda: f.read(1024**2), b""):
            h.update(part)
    return h.hexdigest()


def scan(path):
    # Only valid records with an explicit source identifier can join to case observations.
    counter = Counter(rows=0, invalid=0, duplicates=0, conflicts=0, valid=0)
    signatures, candidates = {}, {}
    with zipfile.ZipFile(path) as z:
        parts = [p for p in z.infolist() if not p.is_dir()]
        check(1 <= len(parts) <= 32 and sum(p.file_size for p in parts) <= MAX_DATA)
        for member in parts:
            check(member.filename.lower().endswith((".json", ".jsonl", ".ndjson")))
            with z.open(member) as f:
                while line := f.readline(store.LINE_LIMIT + 1):
                    counter["rows"] += 1
                    check(counter["rows"] <= MAX_ROWS and len(line) <= store.LINE_LIMIT)
                    try:
                        record, signature = store._parse(line, "ecar", None)
                    except InvalidRow:
                        counter["invalid"] += 1
                        continue
                    if record[9] is None:
                        counter["invalid"] += 1
                        continue
                    counter["valid"] += 1
                    key = bytes.fromhex(record[0].split(":", 1)[1])
                    if key in signatures:
                        if signatures[key] == signature:
                            counter["duplicates"] += 1
                        else:
                            counter["conflicts"] += 1
                            signatures[key] = None
                            candidates.pop(key, None)
                        continue
                    signatures[key] = signature
                    if len(candidates) < SAMPLE:
                        candidates[key] = record
    keys = sorted(k for k, sig in signatures.items() if sig is not None)
    check(keys and candidates)
    return dict(counter, unique=len(keys)), keys, list(candidates.values())


def score(records, positive):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript(store.SCHEMA)
        db.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", records)
        db.executescript(store.INDEXES)
        graph.build_graph(db)
        rows = [dict(r) for r in db.execute("SELECT id,op,t,lo,hi,kind,host,actor,meta FROM events ORDER BY t,id")]
        links = [tuple(r) for r in db.execute("SELECT DISTINCT src,dst FROM edges LIMIT 6001")]
        check(len(links) <= 6000)
    g = Graph(rows, links)
    model, threshold = research.ready("sage")
    scores = research.percentages(model, g)
    flags = sum(x > threshold for x in scores.values())
    # Retain the exact v3 benchmark. The two new channels are separate reports,
    # never extra votes, inputs to calibration, or replacements for missing labels.
    current, cut = research.ready("sage4")
    predictions = research.percentages(current, g)
    n = sum(v > cut for v in predictions.values())
    from tracegraph import adaptive, adaptive_structure
    neural = dict(scores={}, novel=0, excess=0)
    behavior, values = adaptive.evaluate(rows, neural=neural)
    supported = set(neural.pop("scores"))
    neural.update(scored=len(supported), abstained=len(rows)-len(supported),
                  only_online=len(supported-set(scores)), threshold=None, f1=None)
    behavior.update(only_adaptive=len(set(values)-set(scores)), threshold=None,
                    precision=None, f1=None, false_positive_rate=None)
    structural = adaptive_structure.summary(g)
    structural.pop("ranked")
    prior = set(transition_scores(rows))
    peer = activity_scores(rows)
    union = set(scores) | set(peer)
    return dict(training=research.TRAINING, threshold=threshold, sample=len(rows),
                v4=dict(training=research.EXTENDED_TRAINING, threshold=cut, scored=len(predictions),
                        abstained=len(rows)-len(predictions), flagged=n,
                        positive_hit_rate=round(n/len(rows), 6) if positive else None,
                        outside_vocabulary=len(rows)-len(g.ids), isolated=len(g.ids)-len(g.active),
                        outside_training_context=len(g.active)-len(predictions)),
                adaptive=behavior, structural=structural, online_sage=neural,
                transition_context=dict(scored=len(prior), abstained=len(rows)-len(prior),
                                        only_transition=len(prior-set(scores)), shared=len(prior&set(scores)),
                                        v3_or_transition=len(prior|set(scores)),
                                        v4_or_transition=len(prior|set(predictions))),
                peer_context=dict(scored=len(peer), abstained=len(rows)-len(peer),
                                  only_peer=len(set(peer)-set(scores)), shared=len(set(scores)&set(peer)),
                                  v3_or_peer=len(union), neither=len(rows)-len(union),
                                  v4_or_peer=len(set(predictions)|set(peer))),
                recognized=len(g.ids), edges=len(links), scored=len(scores), flagged=flags,
                abstained=len(rows)-len(scores), positive_hit_rate=round(flags/len(rows), 6) if positive else None,
                scored_positive_hit_rate=round(flags/len(scores), 6) if positive and scores else None,
                precision=None, false_positive_rate=None, f1=None)


def aggregate(path, output=None, admin=False):
    blob = blob_id(path)
    check(blob == (ADMIN if admin else MALICIOUS))
    totals, keys, records = scan(path)
    check(blob_id(path) == blob)
    report = dict(commit=COMMIT, blob=blob, population="unknown-fixture" if admin else "positives-only",
                  counts=totals, sage=score(records, not admin))
    if output:
        check(not admin and not output.resolve().is_relative_to(ROOT))
        with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.writelines(keys)
        report["output_sha256"] = store._file_hash(output)
    return report


def align(path, fingerprint, root, case, sid=None):
    check(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 32 * MAX_ROWS
          and path.stat().st_size % 32 == 0 and store._file_hash(path) == fingerprint)
    with path.open("rb") as stream:
        keys = set()
        previous = b""
        while key := stream.read(32):
            check(len(key) == 32 and key > previous)
            keys.add(key)
            previous = key
    sid = sid or store.current(root, case)
    info = store.manifest(root, case, sid)
    store.verify_index(root, case, sid)
    for source in info["sources"]:
        origin = store._source_path(store._case(root, case), source["sha256"])
        check(store._file_hash(origin) == source["sha256"])
    with closing(store.open_snapshot(root, case, sid)) as db:
        total = matched = 0
        for event, in db.execute("SELECT id FROM events WHERE kind='ecar'"):
            total += 1
            if bytes.fromhex(event.split(":", 1)[1]) in keys:
                matched += 1
    return dict(index=len(keys), observed=total, matched=matched, unknown=total-matched)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="?")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--admin-fixture", action="store_true")
    parser.add_argument("--align", type=Path)
    parser.add_argument("--digest")
    parser.add_argument("--case")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--snapshot")
    args = parser.parse_args()
    if args.align:
        check(not args.archive and not args.output and not args.admin_fixture and args.digest and args.root and args.case)
        result = align(args.align, args.digest, args.root, args.case, args.snapshot)
    else:
        check(args.archive and not (args.root or args.case or args.snapshot or args.digest or args.align))
        result = aggregate(args.archive, args.output, args.admin_fixture)
    print(json.dumps(result, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, RuntimeError, KeyError, TypeError, IndexError,
            OverflowError, RecursionError, AttributeError, zipfile.BadZipFile):
        raise SystemExit("INVALID_PUBLIC_SAMPLE") from None
