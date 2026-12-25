"""Offline, pre-registered comparison on independent, locally imported OpTC slices."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import adapters, graph, store  # noqa: E402

ARMS = ("time", "unversioned", "versioned")
VERDICTS = ("confirmed", "denied", "unknown")
MAX_QUERY_EVENTS = 100_000
MAX_PAIRS = 1_000_000
QUERY = {"seed", "start", "end", "direction", "max_hops", "max_events", "max_edges"}


def digest(obj):
    return sha256(adapters.canonical(obj).encode()).hexdigest()


def check(ok, code="INVALID_PLAN"):
    if not ok:
        raise ValueError(code)


def ratio(n, d):
    return round(n / d, 8) if d else None


def _isolation(root, scenarios):
    """No artifacts, event IDs or original observational records shared between scenes."""
    with closing(sqlite3.connect("")) as index:
        index.execute("CREATE TABLE seen(key TEXT PRIMARY KEY,scene INTEGER) WITHOUT ROWID")
        for i, scene in enumerate(scenarios):
            case, sid = scene["case_id"], store._token(scene["snapshot_id"])
            store.verify_index(root, case, sid)
            meta = store.manifest(root, case, sid)
            check(meta["rules"] == graph.RULESET and meta["parser"] == adapters.PARSER, "VERSION_MISMATCH")
            check(all(s["kind"] in ("ecar", "bro", "ecar-bro", "zeek") for s in meta["sources"])
                  and any(s["kind"] == "ecar" for s in meta["sources"]), "NOT_OPTC_SLICE")
            with closing(store.open_snapshot(root, case, sid)) as db:
                for src in meta["sources"]:
                    path = store._source_path(store._case(root, case), src["sha256"])
                    check(store._file_hash(path) == src["sha256"], "EVIDENCE_CHANGED")
                index.execute("CREATE TEMP TABLE incoming(key TEXT PRIMARY KEY) WITHOUT ROWID")
                for sql, prefix in (("SELECT sha256 FROM sources", "source:"),
                                    ("SELECT event_id FROM observations WHERE event_id IS NOT NULL", "event:"),
                                    ("SELECT raw_digest FROM observations WHERE event_id IS NOT NULL", "record:")):
                    index.executemany("INSERT OR IGNORE INTO incoming VALUES (?)",
                                      ((prefix + row[0],) for row in db.execute(sql)))
                check(not index.execute("SELECT 1 FROM incoming i JOIN seen s ON i.key=s.key LIMIT 1").fetchone(),
                      "SHARED_EVIDENCE")
                index.execute("INSERT INTO seen SELECT key,? FROM incoming", (i,))
                index.execute("DROP TABLE incoming")


def _baseline(path, q, arm):
    """Use the production BFS/budgets and non-file edges. Replace file-link rules only."""
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("ATTACH DATABASE ? AS evidence", (path.resolve().as_uri() + "?mode=ro&immutable=1",))
        # All writes in this connection go to the private in-memory database.
        db.execute("CREATE TABLE edges(src TEXT,dst TEXT,kind TEXT,rule TEXT,PRIMARY KEY(src,dst,kind)) WITHOUT ROWID")
        db.execute("""INSERT INTO edges
                      SELECT e.src,e.dst,e.kind,e.rule FROM evidence.edges e
                      JOIN evidence.events s ON e.src=s.id JOIN evidence.events d ON e.dst=d.id
                      WHERE e.kind!='version' AND s.hi>=? AND d.lo<? LIMIT ?""",
                   (q["start"], q["end"], MAX_PAIRS + 1))
        count = db.total_changes
        check(count <= MAX_PAIRS, "BASELINE_TOO_DENSE")
        writes = """SELECT id FROM evidence.events WHERE kind=? AND host=? AND hi<?
                    AND op IN ('replace','partial')"""
        if arm == "time":
            writes += " ORDER BY hi DESC,id LIMIT 1"
        else:
            writes += " AND object=? LIMIT ?"
        for dst, kind, host, lo, obj in db.execute(
            """SELECT id,kind,host,lo,object FROM evidence.events WHERE op='read'
               AND hi>=? AND lo<? AND object IS NOT NULL""", (q["start"], q["end"])
        ):
            args = (kind, host, lo) if arm == "time" else (kind, host, lo, obj, MAX_PAIRS - count + 1)
            for (src,) in db.execute(writes, args):
                count += 1
                check(count <= MAX_PAIRS, "BASELINE_TOO_DENSE")
                db.execute("INSERT INTO edges VALUES (?,?,?,?)", (src, dst, "version", arm))
        db.execute("CREATE INDEX backwards ON edges(dst,src,kind)")
        return graph.trace(db, **q)


def _predictions(root, plan):
    """Only pinned inputs and frozen query parameters enter prediction."""
    check(plan.get("version") == 1)
    check(type(plan.get("sample_seed")) is int)
    graph.integer(plan["sample_size"], 1, 1000)
    scenes = plan["scenarios"]
    check(isinstance(scenes, list) and 2 <= len(scenes) <= 256)
    check({s["split"] for s in scenes} == {"dev", "holdout"})
    check(len({s["id"] for s in scenes}) == len(scenes))
    for s in scenes:
        check(isinstance(s["id"], str) and s["id"])
        check(isinstance(s["queries"], list) and 0 < len(s["queries"]) <= 500)
    _isolation(root, scenes)
    for scene in scenes:
        case, sid = scene["case_id"], scene["snapshot_id"]
        path = store._snapshot(root, case, sid) / "index.sqlite"
        with closing(store.open_snapshot(root, case, sid)) as db:
            for idx, q in enumerate(scene["queries"]):
                check(isinstance(q, dict) and set(q) == QUERY)
                check(db.execute("SELECT count(*) FROM events WHERE hi>=? AND lo<?",
                                 (q["start"], q["end"])).fetchone()[0] <= MAX_QUERY_EVENTS,
                      "WINDOW_TOO_LARGE")
                outputs = {"versioned": graph.trace(db, **q)}
                for arm in ARMS[:2]:
                    outputs[arm] = _baseline(path, q, arm)
                yield scene, idx, q, outputs


def _score(outputs, scene, idx, q, anchors, reviews, plan, sheet):
    obs = {event for event, status in anchors.items() if status == "observable"}
    check(q["seed"] not in anchors and anchors, "INVALID_ANCHORS")
    result = {}
    for arm in ARMS:
        prediction = outputs[arm]
        found = {r["id"] for r in prediction["events"]}
        edges = defaultdict(list)
        for src, dst, kind in prediction["links"]:
            check(kind in graph.RULES, "INVALID_RELATION")
            edges[kind].append((src, dst, kind))
        counts = {}
        for kind, options in sorted(edges.items()):
            sample = sorted(options, key=lambda e: digest([plan["sample_seed"], scene["id"], idx, e]))
            chosen = sample[:plan["sample_size"]]
            totals = Counter(reviews.get(edge, "unknown") for edge in chosen)
            for edge in chosen:
                sheet.add((scene["id"], idx, *edge))
            counts[kind] = {"available": len(options), "sampled": len(chosen),
                            **{status: totals[status] for status in VERDICTS},
                            "review_quality": ratio(totals["confirmed"], len(chosen) - totals["unknown"]),
                            "unknown_rate": ratio(totals["unknown"], len(chosen))}
        result[arm] = dict(anchor_hits=len(obs & found), anchor_coverage=ratio(len(obs & found), len(obs)),
                           review_events=len(found), context=len(prediction["context"]),
                           truncated=prediction["truncated"], reviews=counts,
                           denied_sampled_links=sum(group["denied"] for group in counts.values()))
    return dict(split=scene["split"], query_ref=digest([scene["id"], idx, q]), snapshot_ref=scene["snapshot_id"],
                observable=len(obs), unobservable=list(anchors.values()).count("unobservable"),
                unknown=list(anchors.values()).count("unknown"), methods=result)


def evaluate(root, plan, labels):
    """Return an aggregate summary and an independent, non-public reviewer sheet."""
    check(isinstance(labels.get("anchors"), list) and isinstance(labels.get("reviews"), list), "INVALID_LABELS")
    anchors, reviews = defaultdict(dict), defaultdict(dict)
    for a in labels["anchors"]:
        check(a["status"] in ("observable", "unobservable", "unknown"), "INVALID_ANCHORS")
        group = anchors[a["scenario"], a["query"]]
        check(type(a["query"]) is int and isinstance(a["event"], str) and a["event"]
              and a["event"] not in group, "INVALID_ANCHORS")
        group[a["event"]] = a["status"]
    for r in labels["reviews"]:
        link = (r["src"], r["dst"], r["kind"])
        group = reviews[r["scenario"], r["query"]]
        check(type(r["query"]) is int and link not in group and r["verdict"] in VERDICTS,
              "INVALID_REVIEWS")
        group[link] = r["verdict"]
    samples, sheet = [], set()
    for scene, idx, q, outputs in _predictions(root, plan):
        key = scene["id"], idx
        group = anchors.pop(key, {})
        with closing(store.open_snapshot(root, scene["case_id"], scene["snapshot_id"])) as db:
            for event, status in group.items():
                if status == "observable":
                    check(db.execute("SELECT 1 FROM events WHERE id=? AND lo>=? AND hi<?",
                                     (event, q["start"], q["end"])).fetchone(), "ANCHOR_NOT_VISIBLE")
        recs = reviews.pop(key, {})
        samples.append(_score(outputs, scene, idx, q, group, recs, plan, sheet))
        check(all((*key, *edge) in sheet for edge in recs), "OUT_OF_SAMPLE")
    check(not anchors and not reviews, "UNUSED_LABELS")
    fixed = {key: value for key, value in plan.items() if key != "sample_seed"}
    report = dict(plan_sha256=digest(plan), labels_sha256=digest(labels), parser=adapters.PARSER,
                  experiment_sha256=digest([fixed, labels["anchors"], adapters.PARSER, graph.RULESET]),
                  rules=graph.RULESET, sample_seed=plan["sample_seed"], sample_size=plan["sample_size"],
                  samples=samples, totals={})
    for split in ("dev", "holdout"):
        results = [s for s in samples if s["split"] == split]
        total = sum(s["observable"] for s in results)
        report["totals"][split] = {}
        for arm in ARMS:
            stats = [s["methods"][arm] for s in results]
            hits = sum(b["anchor_hits"] for b in stats)
            report["totals"][split][arm] = dict(queries=len(stats), observable=total, hits=hits,
                coverage=ratio(hits, total), review_events=sum(b["review_events"] for b in stats),
                truncated=sum(b["truncated"] for b in stats),
                denied_sampled_links=sum(b["denied_sampled_links"] for b in stats))
    review = [dict(scenario=scenario, query=i, src=src, dst=dst, kind=kind, verdict="unknown")
              for scenario, i, src, dst, kind in sorted(sheet)]
    return report, dict(anchors=labels["anchors"], reviews=review)


def summarize(reports):
    """Compare per-seed aggregate measures of a single frozen experiment."""
    check(len(reports) >= 2, "TOO_FEW_SEEDS")
    experiment = store._token(reports[0]["experiment_sha256"])
    runs = {}
    for report in reports:
        seed = report["sample_seed"]
        check(type(seed) is int and seed not in runs and report["experiment_sha256"] == experiment,
              "EXPERIMENT_MISMATCH")
        runs[seed] = digest(report)
    summary = {}
    for split in ("dev", "holdout"):
        summary[split] = {}
        for arm in ARMS:
            values = {}
            for metric in ("coverage", "review_events", "truncated", "denied_sampled_links"):
                data = [r["totals"][split][arm][metric] for r in reports]
                check(all(v is None or (type(v) in (float, int) and 0 <= v < 2**63) for v in data))
                defined = [v for v in data if v is not None]
                values[metric] = (dict(n=len(defined), median=median(defined), min=min(defined), max=max(defined))
                                  if defined else None)
            summary[split][arm] = values
    return dict(experiment_sha256=experiment, results=summary,
                runs=[dict(seed=s, report_sha256=runs[s]) for s in sorted(runs)])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "plan", "labels"):
        p.add_argument("--" + name, type=Path)
    p.add_argument("--summarize", nargs="+", type=Path, help="Summarize several frozen sample seeds")
    p.add_argument("--review-sheet", type=Path, help="New private JSON file outside the repo and case store")
    args = p.parse_args()
    try:
        def read(path):
            check(path.is_file() and not path.is_symlink() and path.stat().st_size <= 16 * 1024**2)
            return json.loads(path.read_bytes(), object_pairs_hook=store._strict_object)
        inputs = (args.root, args.plan, args.labels)
        if args.summarize:
            check(not any(inputs) and not args.review_sheet)
            print(adapters.canonical(summarize([read(path) for path in args.summarize])))
            return 0
        check(all(inputs))
        report, sheet = evaluate(args.root, read(args.plan), read(args.labels))
        if args.review_sheet:
            path = args.review_sheet.resolve()
            check(not args.review_sheet.is_symlink() and not path.is_relative_to(ROOT)
                  and not path.is_relative_to(args.root.resolve()), "INVALID_LOCATION")
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
                file.write(adapters.canonical(sheet).encode())
        print(adapters.canonical(report))
        return 0
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError, sqlite3.Error, OSError):
        print("EVALUATION_FAILED", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
