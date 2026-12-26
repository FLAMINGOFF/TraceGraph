"""Create separately pseudonymized blind sheets and reconcile two independent reviews."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import secrets
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import graph, labels, research, store  # noqa: E402
from tracegraph.adapters import canonical  # noqa: E402
from tracegraph.graph_models import CATALOG as NAMES, Graph, OPS  # noqa: E402
from tools.evaluate_models import metrics, tally, unique  # noqa: E402

VERSION = "tracegraph.blind/1"


def check(value):
    if not value:
        raise ValueError("INVALID_REVIEW_STUDY")


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def save(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def read(path):
    check(path.is_file() and not path.is_symlink() and path.stat().st_size <= 24 * 1024**2)
    return json.loads(path.read_text("utf-8"), object_pairs_hook=unique)


def verify(root, case, sid):
    meta = store.manifest(root, case, sid)
    check(meta["parser"] == store.PARSER and meta["rules"] == graph.RULESET)
    store.verify_index(root, case, sid)
    for source in meta["sources"]:
        path = store._source_path(store._case(root, case), source["sha256"])
        check(store._file_hash(path) == source["sha256"])


def sample(db, count, seed):
    """Uniform sample from all observations in the events table, before applying any model."""
    size = db.execute("SELECT count(*) FROM events").fetchone()[0]
    check(type(count) is int and 1 <= count <= min(size, 500))
    check(type(seed) is int and 0 <= seed < 2**31)
    wanted = set(Random(seed).sample(range(size), count))
    rows = []
    for i, row in enumerate(db.execute("SELECT id FROM events ORDER BY t,id")):
        if i in wanted:
            rows.append(row[0])
            if len(rows) == count:
                break
    check(len(rows) == count)
    return rows


def context(db, event_id):
    """At most eight direct neighbors on each side. Context is evidence, never a label."""
    row = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
    check(row is not None)
    details = [("target", row)]
    capped = False
    for name, field, other in (("before", "dst", "src"), ("after", "src", "dst")):
        cursor = db.execute(f"SELECT DISTINCT {other} FROM edges WHERE {field}=? ORDER BY {other} LIMIT 9",
                            (event_id,))
        ids = [item[0] for item in cursor]
        capped |= len(ids) > 8
        for key in ids[:8]:
            details.append((name, db.execute("SELECT * FROM events WHERE id=?", (key,)).fetchone()))
    return details, capped


def project(context_rows, aliases):
    details, capped = context_rows
    origin = details[0][1]["t"]

    def masked(kind, value):
        if value is None or value == "":
            return None
        key = (kind, value)
        if key not in aliases:
            aliases[key] = secrets.token_hex(6)
        return aliases[key]

    return dict(limited=capped, observations=[
        dict(position=position, delta_us=row["t"] - origin, uncertainty_us=row["hi"] - row["lo"],
             op=row["op"] if row["op"] in OPS else "other",
             host=masked("h", row["host"]), actor=masked("a", (row["host"], row["actor"])) if row["actor"] else None,
             obj=masked("o", (row["host"], row["object"])) if row["object"] else None)
        for position, row in details])


def prepare(root, case, output, count=100, seed=9216, snapshot=None):
    root = Path(root)
    output = Path(output)
    check(not output.exists() and not output.is_symlink() and output.parent.is_dir())
    check(not output.resolve().is_relative_to(root.resolve()) and not output.resolve().is_relative_to(ROOT))
    sid = snapshot or store.current(root, case)
    verify(root, case, sid)
    with closing(store.open_snapshot(root, case, sid)) as db:
        ids = sample(db, count, seed)
        rows = {eid: context(db, eid) for eid in ids}
    study = dict(version=VERSION, case_id=case, snapshot_id=sid, seed=seed, count=count, keys={})
    linked = sum(len(detail) > 1 for detail, _ in rows.values())
    limited = sum(capped for _, capped in rows.values())
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        prepared = Path(tmp) / "study"
        prepared.mkdir(mode=0o700)
        for channel in ("A", "B"):
            folder = prepared / channel
            folder.mkdir(mode=0o700)
            keys, items, aliases = {}, [], {}
            for eid in ids:
                token = secrets.token_hex(16)
                data = project(rows[eid], aliases)
                keys[token] = dict(event_id=eid, digest=digest(data))
                items.append(dict(token=token, evidence=data, vote=None, reason=""))
            secrets.SystemRandom().shuffle(items)
            study["keys"][channel] = keys
            save(folder / "review.json", dict(version=VERSION, reviewer="", items=items))
        save(prepared / "private.json", study)
        prepared.rename(output)
    return dict(digest=digest(study), selected=count, connected=linked, limited=limited,
                pending=count, rated=0)


def read_sheet(path, tasks):
    sheet = read(path)
    check(set(sheet) == {"version", "reviewer", "items"} and sheet["version"] == VERSION)
    name = sheet["reviewer"]
    check(isinstance(name, str) and store.CASE.fullmatch(name))
    check(isinstance(sheet["items"], list) and len(sheet["items"]) == len(tasks))
    decisions = {}
    for row in sheet["items"]:
        check(set(row) == {"token", "vote", "reason", "evidence"} and row["token"] in tasks)
        target = tasks[row["token"]]
        check(digest(row["evidence"]) == target["digest"] and target["event_id"] not in decisions)
        labels.validate(row["vote"], row["reason"])
        decisions[target["event_id"]] = row["vote"]
    return name.casefold(), decisions


def agreement(x, y):
    """Binary Cohen kappa on mutually definite pairs, including disagreements."""
    check(x.keys() == y.keys())
    table = [[0, 0], [0, 0]]
    unknown_a = unknown_b = both = 0
    for key, a in x.items():
        b = y[key]
        check(a in labels.VOTES and b in labels.VOTES)
        unknown_a += a == "unknown"
        unknown_b += b == "unknown"
        both += a == b == "unknown"
        if "unknown" not in (a, b):
            table[int(labels.VOTES[a])][int(labels.VOTES[b])] += 1
    (nn, na), (an, aa) = table
    n = nn+na+an+aa
    expected = (nn+na)*(nn+an) + (an+aa)*(na+aa)
    denom = n*n - expected
    return dict(definite=n, definite_disagreement=na+an,
                unknown_a=unknown_a, unknown_b=unknown_b, both_unknown=both,
                excluded_unknown=len(x)-n, table_normal_anomaly=table,
                observed=round((nn+aa)/n, 6) if n else None,
                expected=round(expected/(n*n), 6) if n else None,
                cohen_kappa=round(((nn+aa)*n-expected)/denom, 6) if denom else None)


def merge(root, private, fingerprint, a, b, output):
    study = read(private)
    check(study["version"] == VERSION and digest(study) == fingerprint)
    check(not output.resolve().is_relative_to(Path(root).resolve()) and not output.resolve().is_relative_to(ROOT))
    first, x = read_sheet(a, study["keys"]["A"])
    second, y = read_sheet(b, study["keys"]["B"])
    check(first != second and x.keys() == y.keys())
    case, sid = study["case_id"], study["snapshot_id"]
    verify(root, case, sid)
    with closing(store.open_snapshot(root, case, sid)) as db:
        check(set(sample(db, study["count"], study["seed"])) == x.keys())
    truth = {k: labels.reconcile(x[k], y[k]) for k in sorted(x)}
    counts = Counter(truth.values())
    stats = dict(total=len(truth), positives=counts[True], negatives=counts[False],
                 unresolved=counts[None], disagreements=sum(x[k] != y[k] for k in truth),
                 agreement=agreement(x, y))
    data = dict(version=VERSION, case_id=case, snapshot_id=sid, labels=truth, stats=stats,
                packet=fingerprint, sheets=[digest(read(p)) for p in (a, b)])
    save(output, data)
    return dict(**stats, digest=digest(data))


def evaluate(root, path, fingerprint, algorithm="sage"):
    data = read(path)
    check(data["version"] == VERSION and digest(data) == fingerprint and algorithm in NAMES)
    case, sid, truth = data["case_id"], data["snapshot_id"], data["labels"]
    check(1 <= len(truth) <= 500 and all(v is None or type(v) is bool for v in truth.values()))
    verify(root, case, sid)
    model, threshold = research.ready(algorithm)
    counts = Counter()
    with closing(store.open_snapshot(root, case, sid)) as db:
        for key, label in truth.items():
            details, _ = context(db, key)
            links = [(r["id"], key) if pos == "before" else (key, r["id"]) for pos, r in details[1:]]
            g = Graph([dict(r) for _, r in details], links)
            counts.update(tally({key: label}, research.percentages(model, g), threshold))
    return dict(algorithm=algorithm, training=research.EXTENDED_TRAINING if algorithm in research.EXTENDED
                else research.TRAINING, threshold=threshold,
                context="direct-star/8+8", pooled=metrics(counts))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "merge", "evaluate"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--root", type=Path, required=True)
        if name != "evaluate":
            cmd.add_argument("--output", type=Path, required=True)
        if name != "prepare":
            cmd.add_argument("--digest", required=True)
        if name == "prepare":
            cmd.add_argument("--case", required=True)
            cmd.add_argument("--snapshot")
            cmd.add_argument("--count", type=int, default=100)
            cmd.add_argument("--seed", type=int, default=9216)
        elif name == "merge":
            cmd.add_argument("--private", type=Path, required=True)
            cmd.add_argument("--a", type=Path, required=True)
            cmd.add_argument("--b", type=Path, required=True)
        else:
            cmd.add_argument("--labels", type=Path, required=True)
            cmd.add_argument("--algorithm", choices=tuple(NAMES), default="sage")
    args = parser.parse_args()
    if args.command == "prepare":
        result = prepare(args.root, args.case, args.output, args.count, args.seed, args.snapshot)
    elif args.command == "merge":
        result = merge(args.root, args.private, args.digest, args.a, args.b, args.output)
    else:
        result = evaluate(args.root, args.labels, args.digest, args.algorithm)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, AttributeError, OSError, TypeError, OverflowError, RecursionError, sqlite3.Error):
        raise SystemExit("INVALID_REVIEW_STUDY") from None
