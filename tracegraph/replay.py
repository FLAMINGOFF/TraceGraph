"""Deterministic offline replay for the normalized M1 format (docs/REPLAY.md)."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from itertools import groupby
from operator import itemgetter
from pathlib import Path

LINE_LIMIT = 8 * 1024 * 1024
EVENT_KEYS = frozenset(("id", "host", "actor", "object", "pid", "t", "op"))
QUERY_KEYS = frozenset(("seed", "start", "end", "direction", "max_hops", "max_events"))


class InvalidInput(ValueError):
    """Only fixed error codes and source line numbers may be reported."""


class SeedUnavailable(ValueError):
    """The seed does not exist within the requested interval."""


def _identifier(value):
    return isinstance(value, str) and bool(value.strip()) and not any(
        0xD800 <= ord(c) <= 0xDFFF for c in value
    )


def validate_event(row, line=1):
    if (not isinstance(row, dict) or row.keys() != EVENT_KEYS
            or not all(_identifier(row[k]) for k in ("id", "host", "actor", "object"))
            or type(row["t"]) is not int
            or (row["pid"] is not None and type(row["pid"]) is not int)
            or row["op"] not in ("replace", "partial", "read")):
        raise InvalidInput(f"INVALID_EVENT {line}")


def validate_query(q):
    if (not isinstance(q, dict) or q.keys() != QUERY_KEYS
            or not _identifier(q["seed"])
            or not all(type(q[k]) is int for k in ("start", "end", "max_events", "max_hops"))
            or q["end"] <= q["start"] or q["max_events"] < 1 or q["max_hops"] < 0
            or q["direction"] not in ("forward", "backward")):
        raise InvalidInput("INVALID_QUERY")


def _records(numbered_rows):
    events = {}
    for number, row in numbered_rows:
        validate_event(row, number)
        if events.setdefault(row["id"], row) != row:
            raise InvalidInput(f"CONFLICTING_ID {number}")
    return events


def _relations(events, start, end):
    """Process complete time buckets so input order never resolves a tie."""
    latest = {}
    previous = {}
    issues = defaultdict(list)
    edges = []
    rows = sorted((v for v in events.values() if v["t"] < end), key=itemgetter("t"))
    for time, bucket in groupby(rows, key=itemgetter("t")):
        writes = {}
        actors = defaultdict(list)
        reads = []
        for row in bucket:
            key = row["host"], row["object"]
            if row["op"] != "read":
                # A key mapped to None means multiple writes at this time.
                writes[key] = row if key not in writes else None
            elif time >= start:
                reads.append((key, row["id"]))
            if time >= start:
                actors[row["host"], row["actor"]].append(row["id"])

        for key, target in reads:
            if key in writes:
                issues[target].append("ambiguous_version")
            elif key not in latest:
                issues[target].append("missing_version")
            elif latest[key] is None:
                issues[target].append("ambiguous_version")
            elif latest[key]["op"] == "partial":
                issues[target].append("partial_version")
            else:
                edges.append((latest[key]["id"], target, "version"))
        latest.update(writes)

        for actor, ids in actors.items():
            if len(ids) != 1:
                previous.pop(actor, None)
                for event_id in ids:
                    issues[event_id].append("ambiguous_actor")
            else:
                if actor in previous:
                    edges.append((previous[actor], ids[0], "actor"))
                previous[actor] = ids[0]
    return edges, issues


def _project(events, q):
    validate_query(q)
    start, end, seed = q["start"], q["end"], q["seed"]

    def order(key):
        return events[key]["t"], key

    if seed not in events or not start <= events[seed]["t"] < end:
        raise SeedUnavailable("SEED_UNAVAILABLE")
    edges, issues = _relations(events, start, end)
    adjacent = defaultdict(list)
    for src, dst, kind in edges:
        if events[src]["t"] >= start:
            here, there = (src, dst) if q["direction"] == "forward" else (dst, src)
            adjacent[here].append((there, kind))

    selected = {seed}
    layer = [seed]
    depth = 0
    truncated = False
    while layer:
        choices = {}
        for current in layer:
            for neighbor, kind in adjacent.get(current, ()):
                if neighbor not in selected:
                    rank = 0 if kind == "version" else 1
                    choices[neighbor] = min(rank, choices.get(neighbor, 1))
        if not choices:
            break
        room = q["max_events"] - len(selected)
        if not room or depth == q["max_hops"]:
            truncated = True
            break
        layer = sorted(choices, key=lambda key: (choices[key], order(key)))[:room]
        selected.update(layer)
        if len(choices) > room:
            truncated = True
            break
        depth += 1

    # Preserve all induced edges, even if another edge first reached a node.
    context = {a for a, b, kind in edges
               if b in selected and kind == "version" and events[a]["t"] < start}
    links = [[a, b, kind] for a, b, kind in edges
             if b in selected and (a in selected or a in context)]
    links.sort(key=lambda e: (order(e[0]), order(e[1]), e[2]))
    return {
        "events": sorted(selected, key=order),
        "context": sorted(context, key=order),
        "links": links,
        "issues": sorted(f"{tag}:{key}" for key in selected for tag in issues.get(key, ())),
        "truncated": truncated,
    }


def replay(events: list[dict], query: dict) -> dict:
    """Validate the entire input, deduplicate, then return the selected subgraph."""
    return _project(_records(enumerate(events, 1)), query)


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidInput("DUPLICATE_KEY")
    return result


def _read_events(path):
    with path.open("rb") as stream:
        number = 0
        while raw := stream.readline(LINE_LIMIT + 3):
            number += 1
            raw = raw.removesuffix(b"\n").removesuffix(b"\r")
            if len(raw) > LINE_LIMIT:
                raise InvalidInput(f"LINE_TOO_LONG {number}")
            if not raw.strip():
                continue
            try:
                row = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
            except (ValueError, RecursionError):
                raise InvalidInput(f"INVALID_JSON {number}") from None
            yield number, row


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise InvalidInput("INVALID_ARGUMENTS")


def cli(argv: list[str]) -> int:
    parser = _Parser(prog="tracegraph replay", allow_abbrev=False)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--query", type=Path, required=True)
    try:
        args = parser.parse_args(argv)
        events = _records(_read_events(args.input))
        query = json.loads(args.query.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
        result = _project(events, query)
        print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
        return 0
    except SeedUnavailable:
        print("SEED_UNAVAILABLE", file=sys.stderr)
        return 3
    except InvalidInput as exc:
        print(exc, file=sys.stderr)
    except (OSError, ValueError, RecursionError):
        print("INVALID_INPUT", file=sys.stderr)
    return 2
