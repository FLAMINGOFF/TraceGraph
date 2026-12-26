"""Read bounded, authorized offline benchmark slices. No source or label identifiers in output."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import csv
import gzip
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from zlib import error as ZlibError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph import lab, store  # noqa: E402
from tracegraph.adapters import EPOCH, canonical, normalize  # noqa: E402
from tracegraph.cloud import _usable  # noqa: E402
from tracegraph.graph_models import CATALOG, Graph, OPS  # noqa: E402
from tools.evaluate_models import unique  # noqa: E402
from tools.research_lab import load, outside  # noqa: E402

PROFILES = ("optc", "tc3", "tc5", "lanl-auth", "cert-logon")
LIMIT = 64 * 1024**2
CDM = {
    "READ": "read", "WRITE": "partial", "UPDATE": "partial", "TRUNCATE": "partial",
    "FORK": "create", "CLONE": "create", "SENDTO": "send", "SENDMSG": "send",
    "RECVFROM": "receive", "RECVMSG": "receive", "CONNECT": "flow", "ACCEPT": "flow",
    "LOGIN": "auth", "LOGOUT": "auth", "OPEN": "file", "CLOSE": "file",
}


def check(value):
    if not value:
        raise ValueError("INVALID_DATASET")


def scalar(value):
    if isinstance(value, dict):
        check(len(value) == 1)
        value = next(iter(value.values()))
    check(isinstance(value, str) and 0 < len(value.strip()) <= 4096 and "\x00" not in value)
    return value


def token(*parts):
    return sha256(canonical(parts).encode()).hexdigest()


def event(system, t, host, actor, op, activity, ident, width=0):
    check(type(t) is int and -(2**63) <= t <= t+width < 2**63)
    host, actor = scalar(host), scalar(actor) if actor else None
    check(_usable(host))
    return dict(t=t, lo=t, hi=t+width, op=op, kind=system, activity=activity,
                key=token(system, host, actor) if _usable(actor) else None,
                fingerprint=token(system, host, scalar(ident)))


def parse(profile, text, host_override=None):
    """No operation data from labels, usernames, IPs, filenames, or record identifiers."""
    if profile == "lanl-auth":
        # LANL relative seconds and no header. Do not presume a calendar epoch.
        fields = next(csv.reader([text], strict=True))
        check(len(fields) == 9 and fields[0].isdigit() and 0 < int(fields[0]) < 2**42)
        seconds, source, _, machine, _, method, logon, orientation, result = fields
        tag = [scalar(v).upper() for v in (method, logon, orientation, result)]
        return event(profile, int(seconds)*1_000_000, machine, source, "auth", token(tag),
                     token(fields), 999999)
    if profile == "cert-logon":
        fields = next(csv.reader([text], strict=True))
        check(len(fields) == 5)
        ident, clock, account, machine, activity = fields
        check(activity.casefold() in {"logon", "logoff"})
        # Dataset-local clock. The zero offset is a coordinate system, not an inference of UTC.
        when = datetime.strptime(clock, "%m/%d/%Y %H:%M:%S").replace(tzinfo=timezone.utc)
        t = (when-EPOCH).days*86400 + (when-EPOCH).seconds
        return event(profile, t*1_000_000, machine, account, "auth", activity.casefold(), ident, 999999)
    obj = json.loads(text, object_pairs_hook=unique)
    check(isinstance(obj, dict))
    if profile == "optc":
        _, t, lo, hi, host, actor, _, _, op, origin, _, _ = normalize(
            obj, "ecar", fallback=None)
        check(origin)
        row = event(profile, t, host, actor, op, token(obj["object"].upper(), obj["action"].upper()), origin)
        return dict(row, lo=lo, hi=hi)
    check(profile in ("tc3", "tc5"))
    expected = "18" if profile == "tc3" else "20"
    datum = obj["datum"]
    check(isinstance(datum, dict) and len(datum) == 1)
    category, body = next(iter(datum.items()))
    namespace = "com.bbn.tc.schema.avro.cdm" + expected + "."
    check(category.startswith(namespace))
    if category != namespace + "Event":
        return None
    check(isinstance(body, dict) and type(body["timestampNanos"]) is int)
    raw = scalar(body["type"])
    check(raw.startswith("EVENT_"))
    host = obj.get("hostId") or body.get("hostId") or host_override
    if obj.get("hostId") and body.get("hostId"):
        check(scalar(obj["hostId"]) == scalar(body["hostId"]))
    if host_override and host:
        check(scalar(host) == host_override)
    actor = scalar(body["subject"]) if body.get("subject") else None
    return event(profile, body["timestampNanos"]//1000, host, actor,
                 CDM.get(raw[6:], "other"), raw, body["uuid"])


def source_file(home, value):
    check(isinstance(value, str) and Path(value).name == value and "\\" not in value)
    path = home / value
    check(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= LIMIT)
    return path


def collect(path, profile, bound=2000, host=None):
    """Raw or gzip. Limit physical line count, decompressed size and per-line bytes."""
    check(profile in PROFILES and type(bound) is int and 1 <= bound <= 2000)
    check(host is None or profile in ("tc3", "tc5") and scalar(host))
    raw = path.read_bytes()
    check(len(raw) <= LIMIT)
    if path.suffix == ".gz":
        stream = gzip.open(BytesIO(raw), "rb")
    else:
        stream = BytesIO(raw)
    rows = []
    total = 0
    with stream as f:
        for line_no in range(1, 100_002):
            line = f.readline(store.LINE_LIMIT+1)
            if not line:
                break
            total += len(line)
            check(line_no <= 100_000 and len(line) <= store.LINE_LIMIT and total <= LIMIT)
            text = line.decode("utf-8-sig").rstrip("\r\n")
            if profile == "cert-logon" and line_no == 1:
                check([k.casefold() for k in next(csv.reader([text], strict=True))] ==
                      ["id", "date", "user", "pc", "activity"])
                continue
            item = parse(profile, text, host)
            if item is not None:
                item["id"] = str(line_no)
                item["line_hash"] = sha256(text.encode()).hexdigest()
                rows.append(item)
            if len(rows) >= bound:
                break
    check(rows)
    return rows, sha256(raw).hexdigest()


def project(rows, vocab):
    """Adjacent events in one scoped stream are comparison pairs, never evidence edges."""
    events = []
    groups = {}
    for item in rows:
        op = item["op"] if vocab is None else vocab.get((item["kind"], item["activity"]), "other")
        events.append(dict(id=item["id"], op=op, kind=item["kind"], t=item["t"]))
        if item["key"]:
            groups.setdefault(item["key"], []).append(item)
    links = []
    for group in groups.values():
        group.sort(key=lambda x: (x["lo"], x["hi"]))
        last, upper, overlap = None, None, False
        for i, row in enumerate(group):
            lo, hi = row["lo"], row["hi"]
            if upper is not None and lo <= upper:
                overlap = True
                upper = max(hi, upper)
                continue
            ambiguous = i+1 < len(group) and group[i+1]["lo"] <= hi
            if last and not overlap and not ambiguous:
                links.append((last["id"], row["id"], "peer"))
            last, upper, overlap = row, hi, False
    return Graph(events, links)


def suite(manifest):
    plan = load(manifest)
    check(set(plan) == {"version", "projection", "scenes"} and plan["version"] == 1)
    check(plan["projection"] in ("semantic", "activity"))
    scenes = plan["scenes"]
    check(isinstance(scenes, list) and 3 <= len(scenes) <= 96)
    check({row["split"] for row in scenes} == {"train", "calibration", "holdout"})
    seen, sources, assignments, files = set(), set(), set(), []
    total = 0
    labels = []
    jobs = []
    training_tags = Counter()
    for scene in scenes:
        split, profile = scene["split"], scene["profile"]
        required = {"split", "profile", "group", "file"}
        check(required <= set(scene) <= required | {"limit", "host"} |
              ({"labels"} if split == "holdout" else set()))
        group = scalar(scene["group"]).strip().casefold()
        check(group not in assignments)
        assignments.add(group)
        path = source_file(manifest.parent, scene["file"])
        rows, digest = collect(path, profile, scene.get("limit", 2000), scene.get("host"))
        total += len(rows)
        checks = {r[k] for r in rows for k in ("fingerprint", "line_hash")}
        check(total <= 20_000 and digest not in sources and seen.isdisjoint(checks))
        # Repeated identifiers in LANL can be genuine within-second repetitions.
        if profile != "lanl-auth":
            check(len({r["fingerprint"] for r in rows}) == len(rows))
        seen.update(checks)
        sources.add(digest)
        files.append(digest)
        if split == "train":
            training_tags.update((profile, r["activity"]) for r in rows)
        if split == "holdout":
            answers = load(source_file(manifest.parent, scene["labels"])) if "labels" in scene else {}
            check(isinstance(answers, dict) and set(answers) <= {r["id"] for r in rows})
            check(all(v is None or type(v) is bool for v in answers.values()))
            labels.append({r["id"]: answers.get(r["id"]) for r in rows})
        jobs.append((split, profile, rows))
    vocab = None
    if plan["projection"] == "activity":
        # A compact categorization, frozen on training observations only. The numerical
        # columns are merely indices. No public benchmark is assigned synthetic labels.
        keys = sorted(training_tags, key=lambda x: (-training_tags[x], x))
        vocab = {tag: slot for tag, slot in zip(keys, OPS)}
    train, validation, tests, stats = [], [], [], []
    for split, profile, rows in jobs:
        graph = project(rows, vocab)
        stats.append(dict(split=split, profile=profile, observations=len(rows),
                          recognized=len(graph.ids), linked=len(graph.active), pairs=len(graph.edges)))
        if split == "train":
            train.append(graph)
        elif split == "calibration":
            validation.append(graph)
        else:
            tests.append((graph, labels[len(tests)]))
    identity = token(plan, files, labels)
    return (train, validation, tests), identity, stats


def run(manifest, algorithm, output=None, guarded=False):
    if output:
        outside(output, None)
    data, identity, stats = suite(manifest)
    params = dict(algorithm=algorithm, guarded=guarded)
    if output:
        params["path"] = output
        result = lab.export(params, data=data, source=identity)
    else:
        result = lab.experiment(params, data=data, source=identity)
    return dict(result=result, groups=stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--algorithm", choices=tuple(CATALOG), default="sage4")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--guarded", action="store_true", help="derive drift and coverage policy locally")
    args = parser.parse_args()
    print(json.dumps(run(args.manifest, args.algorithm, args.output, args.guarded), allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, OSError, RuntimeError, RecursionError, EOFError, OverflowError,
            AttributeError, KeyError, IndexError, csv.Error, ZlibError):
        raise SystemExit("INVALID_DATASET") from None
