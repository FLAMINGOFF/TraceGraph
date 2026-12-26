"""Bounded five-way offline experiments, local registry and publication tables."""
import argparse
import csv
import json
from pathlib import Path
import sqlite3
import zlib

from tracegraph.g6models import MODELS
from tools.adaptive_study import digest
from . import registry, report, study


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("models")
    for name in ("run", "replay", "list", "activate", "rollback"):
        sub = commands.add_parser(name)
        sub.add_argument("--registry", type=Path, required=name != "run")
        if name in ("run", "replay"):
            sub.add_argument("manifest", type=Path, nargs="?", help="omit for synthetic scenes")
            sub.add_argument("--format", choices=("json", "csv", "latex", "svg"), default="json")
        if name == "run":
            sub.add_argument("--seed", type=int, default=9216)
            sub.add_argument("--models", default=",".join(study.DEFAULTS),
                             help="comma separated. First is the fixed incumbent")
        if name in ("activate", "replay"):
            sub.add_argument("--id", required=name == "activate")
    args = parser.parse_args()
    if args.command == "models":
        data = MODELS
    elif args.command == "list":
        data = registry.inventory(args.registry)
    elif args.command in ("activate", "rollback"):
        data = registry.switch(args.registry, getattr(args, "id", None))
    else:
        if args.command == "run":
            data = study.run(args.manifest, args.models.split(","), args.seed)
            if args.registry:
                registry.record(args.registry, data)
        else:
            data = registry.replay(args.registry, args.manifest, args.id)
        if args.format == "svg":
            print(report.svg(data))
            return
        if args.format != "json":
            print(report.table(data, args.format == "latex"))
            return
        data = dict(data, id=digest(data))
    print(json.dumps(data, indent=2, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, OSError, OverflowError, RuntimeError, IndexError, KeyError,
            AttributeError, UnicodeError, EOFError, StopIteration, csv.Error, sqlite3.Error, zlib.error):
        raise SystemExit("INVALID_SIXLAB_INPUT_OR_VERSION") from None
