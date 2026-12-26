"""Plan grouped experiments, export reproducible runs and compare local benchmark records."""
from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import lab, research, store  # noqa: E402
from tracegraph.graph_models import CATALOG as NAMES  # noqa: E402
from tools.evaluate_models import from_cases, require, suite, unique  # noqa: E402


def load(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 8 * 1024**2)
    return json.loads(path.read_text("utf-8"), object_pairs_hook=unique)


def outside(path, root):
    require(not path.resolve().is_relative_to(ROOT) and
            (not root or not path.resolve().is_relative_to(root.resolve())))


def split(root, scenes, seed):
    """Assign whole cases deterministically, before labels or outcomes are visible."""
    require(isinstance(scenes, list) and 3 <= len(scenes) <= 96 and type(seed) is int and 0 <= seed < 2**31)
    for row in scenes:
        require(isinstance(row, dict) and set(row) == {"case_id", "snapshot_id", "start", "end"})
        require(isinstance(row["case_id"], str) and isinstance(row["snapshot_id"], str))
        require(type(row["start"]) is int and type(row["end"]) is int
                and -(2**63) <= row["start"] < row["end"] < 2**63)
    n = max(1, round(len(scenes) / 5))
    data = []
    order = sorted(scenes, key=lambda s: sha256(f"{seed}/{s['case_id'].casefold()}".encode()).digest())
    for i, row in enumerate(order):
        kind = "holdout" if i < n else "calibration" if i < n * 2 else "train"
        item = dict(row, split=kind)
        if kind == "holdout":
            with closing(store.open_snapshot(root, row["case_id"], row["snapshot_id"])) as db:
                keys = db.execute("SELECT id FROM events WHERE lo>=? AND hi<? ORDER BY t,id LIMIT 2001",
                                  (row["start"], row["end"]))
                item["labels"] = {key: None for key, in keys}
        data.append(item)
    plan = dict(version=1, scenes=data)
    from_cases(root, plan)  # refuses shared files, IDs, observations or invalid windows
    return plan


def run(args):
    require(bool(args.root) == bool(args.plan))
    outside(args.output, args.root)
    data = source = None
    if args.plan:
        source, train, validation, tests = suite(args.root, args.plan)
        data = train, validation, [scene for _, cases in tests for scene in cases]
    return lab.export(dict(path=args.output, algorithm=args.algorithm, percentile=args.percentile,
                           corruption=args.corruption, seed=args.seed, guarded=args.guarded), data=data, source=source)


def verify(folder):
    """Detect changed files before comparing runs. This checksum does not prove authorship."""
    require(not folder.is_symlink() and folder.is_dir())
    recorded = load(folder / "checksums.json")
    require(set(recorded) == {"run.json", "metrics.csv", "curves.csv", "roc.svg", "pr.svg"})
    for name, digest in recorded.items():
        file = folder / name
        require(not file.is_symlink() and file.is_file() and file.stat().st_size <= 8 * 1024**2)
        require(store._file_hash(file) == digest)
    row = load(folder / "run.json")
    require(row["id"] in NAMES and row["name"] == NAMES[row["id"]])
    return row


def dashboard(folders, output):
    """Generate a static offline benchmark dashboard without scripts or external resources."""
    outside(output, None)
    require(1 <= len(folders) <= 128)
    rows = [verify(folder) for folder in folders]
    lines = ['<!doctype html><html lang="en"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             '<title>TraceGraph · Research</title><style>',
             'body{background:#0c1723;color:#f3f8fa;font:16px Arial,"DejaVu Sans",sans-serif;padding:3vw}',
             'table{border-collapse:collapse;width:100%}td,th{text-align:right;padding:.8em;',
             'border-bottom:1px solid #263849;font-variant-numeric:tabular-nums}',
             'th{color:#76e6cb}td:first-child,th:first-child{text-align:left}',
             'tr:hover{background:#142a3d}small{color:#b7c5d2}meter{width:6em;display:block}',
             'section{overflow-x:auto}h1{letter-spacing:-1px}</style><body><h1>TraceGraph · Research</h1>',
             '<p>Compare runs on the same labeled population. A dash indicates an undefined metric.</p>',
             '<section><table><thead><tr><th>Experiment</th><th>Nodes</th><th>Cut</th><th>Precision</th>',
             '<th>Recall</th><th>F1</th><th>Coverage</th><th>AUROC</th><th>AP</th><th>JS bits</th>',
             '<th>Fit ms</th><th>P95 ms</th></tr></thead><tbody>']
    for row in rows:
        meta = escape(f"{row['version']} · {row['dataset']} · {row['run_id'][:12]}")
        label = escape(f"{row['name']} · seed {row['seed']} · P{row['percentile']} · {row['corruption']}%")
        p = row["pooled"]
        lines.append(f'<tr><td>{label}<br><small>{meta}</small></td><td>{int(row["nodes"])}</td>')
        for i, value in enumerate((row["threshold"], p["precision"], p["recall"], p["f1"], p["coverage"],
                                   row["roc_auc"], row["average_precision"], row["drift"]["js"],
                                   row["fit_ms"], row["p95_ms"])):
            if value is None:
                lines.append("<td>—</td>")
            else:
                require(type(value) in (int, float) and 0 <= value < 1e12)
                bar = f'<meter value="{value}" max="1"></meter>' if i in (3, 4) else ""
                lines.append(f"<td>{value:.4f}{bar}</td>")
        lines.append("</tr>")
    lines.append("</tbody></table></section></body></html>")
    with output.open("x", encoding="utf-8") as file:
        file.write("\n".join(lines))
    return dict(runs=len(rows), sha256=store._file_hash(output))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "split", "dashboard"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--output", type=Path, required=True)
        if name != "dashboard":
            cmd.add_argument("--root", type=Path, required=name == "split")
            cmd.add_argument("--seed", type=int, default=research.FIT_SEED)
        if name == "run":
            cmd.add_argument("--plan", type=Path)
            cmd.add_argument("--guarded", action="store_true", help="local plan only, calibrate abstention bounds")
            cmd.add_argument("--algorithm", choices=tuple(NAMES), default="sage")
            cmd.add_argument("--percentile", type=int, default=95)
            cmd.add_argument("--corruption", type=int, default=30)
        if name == "split":
            cmd.add_argument("--scenes", required=True, type=Path)
        if name == "dashboard":
            cmd.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    if args.command == "split":
        outside(args.output, args.root)
        plan = split(args.root, load(args.scenes), args.seed)
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(plan, file, indent=2, allow_nan=False)
        result = dict(scenes=len(plan["scenes"]), seed=args.seed, sha256=store._file_hash(args.output))
    elif args.command == "dashboard":
        result = dashboard(args.reports, args.output)
    else:
        result = run(args)
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, IndexError, TypeError, OverflowError, RecursionError,
            sqlite3.Error, AttributeError):
        raise SystemExit("INVALID_LAB_RUN") from None
