"""Optional offline topology acceleration. Never modifies a case or its evidence."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from tracegraph import analytics_index, store


def _digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("INDEX_CHANGED")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(folder, digest, case_id, sid):
    path = folder / "index.json"
    if folder.is_symlink() or _digest(path) != digest or path.stat().st_size > 65536:
        raise ValueError("INDEX_CHANGED")
    metadata = json.loads(path.read_bytes())
    if metadata["case_id"] != case_id or metadata["snapshot_id"] != sid:
        raise ValueError("SNAPSHOT_CHANGED")
    for filename in ("identities.sqlite", "forward.csr", "backward.csr"):
        if _digest(folder / filename) != metadata["sha256"][filename]:
            raise ValueError("INDEX_CHANGED")


def preview(folder, *, seed, direction, strict, hops, max_nodes, max_edges, reveal, mapped=False):
    table = folder / "identities.sqlite"
    uri = table.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db, \
            closing(analytics_index.Index(folder / (direction + ".csr"), mapped=mapped)) as index:
        db.execute("PRAGMA trusted_schema=OFF")
        start = db.execute("SELECT ord FROM nodes WHERE id=?", (seed,)).fetchone()
        if not start:
            raise ValueError("SEED_UNAVAILABLE")
        events, links, limited = analytics_index.walk(index, start[0], strict=strict, max_hops=hops,
                                                     max_nodes=max_nodes, max_edges=max_edges)
        if reveal:
            lookup = {i: db.execute("SELECT id FROM nodes WHERE ord=?", (i,)).fetchone()[0]
                      for i in events}
            events = [lookup[i] for i in events]
            links = [(lookup[src], lookup[dst], kind) for src, dst, kind in links]
        return dict(events=events, links=links, truncated=limited, identifiers="id" if reveal else "ordinal",
                    direction=direction, strict=strict, topology_only=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("build", "walk"):
        command = commands.add_parser(name)
        command.add_argument("--root", type=Path,
                             default=Path(os.environ.get("TRACEGRAPH_HOME", Path.home()/".tracegraph"/"cases")))
        command.add_argument("--case", required=True, dest="case_id")
        command.add_argument("--snapshot")
        command.add_argument("--index", type=Path, required=True)
    command.add_argument("--digest", required=True, help="index manifest SHA-256 returned by build")
    command.add_argument("--seed", required=True)
    command.add_argument("--direction", choices=["forward", "backward"], default="backward")
    command.add_argument("--strict", action="store_true")
    command.add_argument("--max-hops", type=int, default=6)
    command.add_argument("--max-nodes", type=int, default=300)
    command.add_argument("--max-edges", type=int, default=600)
    command.add_argument("--show-ids", action="store_true")
    command.add_argument("--mapped",action="store_true")
    args = parser.parse_args()
    try:
        dest = args.index
        if dest.resolve().is_relative_to(PROJECT) or dest.resolve().is_relative_to(args.root.resolve()):
            raise ValueError("USE_PRIVATE_EXTERNAL_DIRECTORY")
        sid = args.snapshot if args.snapshot is not None else store.current(args.root, args.case_id)
        store.verify_index(args.root, args.case_id, sid)
        if args.action == "build":
            with closing(store.open_snapshot(args.root, args.case_id, sid)) as db:
                meta = analytics_index.snapshot_index(db, dest)
            result = dict(digest=_digest(dest / "index.json"), forward=meta["forward"], backward=meta["backward"])
        else:
            verify(dest, args.digest, args.case_id, sid)
            result = preview(dest, seed=args.seed, direction=args.direction, strict=args.strict,
                             hops=args.max_hops, max_nodes=args.max_nodes, max_edges=args.max_edges,
                             reveal=args.show_ids, mapped=args.mapped)
        print(json.dumps(dict(result, snapshot_id=sid)))
    except ImportError:
        print("INSTALL_NUMPY_FOR_BUILD", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        code = str(error) if type(error) is ValueError else ""
        print(code if code.isupper() and code.replace("_", "").isalpha() else "INDEX_FAILED", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
