"""Local-only benchmark slices. Split isolation precedes fitting the activity vocabulary."""
from collections import Counter
import csv
from datetime import datetime, timezone
import gzip
from hashlib import sha256
from io import BytesIO
from ipaddress import ip_address
import re

from tracegraph.adapters import EPOCH
from tracegraph.graph_models import OPS
from tools import dataset_benchmark as base
from tools.dataset_benchmark import check, event, scalar, source_file, token
from tools.research_lab import load

PROFILES = base.PROFILES + ("hdfs", "bgl", "cicids2017", "unsw-nb15")
SPLITS = ("train", "calibration", "select", "gate", "holdout")
NETWORK = ("cicids2017", "unsw-nb15")


def _clock(text, pattern):
    dt = datetime.strptime(text, pattern).replace(tzinfo=timezone.utc)
    delta = dt - EPOCH
    return (delta.days*86400 + delta.seconds)*1_000_000 + delta.microseconds


def _keyword(text):
    """Small structural action vocabulary, without payload strings or identifiers."""
    first = text.lstrip().split(None, 1)[0].casefold() if text.strip() else ""
    return first if first in {
        "receiving", "received", "packetresponder", "verification", "deleting", "deleted",
        "block", "adding", "removing", "transmitted", "replication", "starting", "stopping",
        "failed", "start", "end", "instruction", "data", "memory", "power", "error", "warning",
        "connection", "socket", "exception", "reset", "shutdown", "interrupt", "network",
    } else "other"


def _system(profile, text):
    if profile == "hdfs":
        match = re.fullmatch(r"(\d{6} \d{6})\s+\d+\s+(\w+)\s+([^:\s]+):\s*(.*)", text)
        check(match)
        clock, severity, component, message = match.groups()
        blocks = set(re.findall(r"\bblk_-?\d+\b", message))
        scope = blocks.pop() if len(blocks) == 1 else None
        t = _clock(clock, "%y%m%d %H%M%S")
        kind, host, identity, width = "file", "hdfs", token(text.split()), 999999
    else:
        # The first field is the benchmark annotation. Exclude it from both
        # the representation and duplicate checking, even for unlabelled runs.
        parts = text.split(None, 9)
        check(len(parts) >= 9 and parts[1].isdigit())
        _, epoch, _, host, clock, _, facility, component, severity = parts[:9]
        message = parts[9] if len(parts) > 9 else ""
        component = (facility, component)
        scope = host
        kind, identity = "alert", token(parts[1:9], message.split())
        t = int(epoch)*1_000_000
        frac = clock.rpartition(".")[2]
        if re.fullmatch(r"\d{4}-\d\d-\d\d-\d\d\.\d\d\.\d\d\.\d{1,6}", clock):
            t += int(frac.ljust(6, "0"))
            width = 10**(6-len(frac))-1
        else:
            width = 999999
    activity = token(component, severity.casefold(), _keyword(message))
    return event(profile, t, host, scope, kind, activity, identity, width)


def _network(profile, row):
    if profile == "cicids2017":
        host = str(ip_address(row["source ip"]))
        dest = str(ip_address(row["destination ip"]))
        clock = row["timestamp"]
        pattern = "%d/%m/%Y %H:%M" if clock.count(":") == 1 else "%d/%m/%Y %H:%M:%S"
        t = _clock(clock, pattern)
        width = (60 if clock.count(":") == 1 else 1)*1_000_000-1
        protocol, port = scalar(row["protocol"]), int(row["destination port"])
        check(0 <= port <= 65535)
        activity = token(protocol, "system" if port < 1024 else "user" if port < 49152 else "dynamic")
        identity = token(t, host, dest, protocol, row.get("source port"), port, row.get("flow duration"))
    else:
        host, dest = str(ip_address(row["srcip"])), str(ip_address(row["dstip"]))
        check(row["stime"].isdigit())
        t, width = int(row["stime"])*1_000_000, 999999
        protocol = scalar(row["proto"])
        activity = token(protocol, scalar(row["state"]), scalar(row["service"]))
        identity = token(t, host, dest, protocol, row.get("sport"), row.get("dsport"), row.get("ltime"))
    return event(profile, t, host, host, "flow", activity, identity, width)


def collect(path, profile, bound=2000, host=None):
    if profile in base.PROFILES:
        return base.collect(path, profile, bound, host)
    check(profile in PROFILES and host is None and type(bound) is int and 1 <= bound <= 2000)
    check(path.stat().st_size <= base.LIMIT)
    raw = path.read_bytes()
    check(0 < len(raw) <= base.LIMIT)
    source = BytesIO(raw)
    rows, headers, total = [], None, 0
    with gzip.open(source, "rb") if path.suffix == ".gz" else source as stream:
        for index in range(1, bound+2):
            line = stream.readline(65537)
            if not line:
                break
            total += len(line)
            check(len(line) <= 65536 and total <= base.LIMIT)
            text = line.decode("utf-8-sig").rstrip("\r\n")
            if profile in NETWORK:
                fields = [v.strip() for v in next(csv.reader([text], strict=True))]
                if headers is None:
                    headers = [v.casefold() for v in fields]
                    # Some exports contain duplicate unused counters. Ambiguous
                    # header maps must be normalized before analysis.
                    check(all(headers) and len(set(headers)) == len(headers))
                    continue
                item = _network(profile, dict(zip(headers, fields, strict=True)))
            else:
                item = _system(profile, text)
            rows.append(dict(item, id=str(index), line_hash=item["fingerprint"]))
            if len(rows) >= bound:
                break
    check(rows)
    return rows, sha256(raw).hexdigest()


def suite(manifest):
    plan = load(manifest)
    check(set(plan) == {"version", "projection", "scenes"} and plan["version"] == 6)
    check(plan["projection"] in ("semantic", "activity"))
    scenes = plan["scenes"]
    check(isinstance(scenes, list) and 5 <= len(scenes) <= 96)
    check({r["split"] for r in scenes} == set(SPLITS))
    groups, seen, scopes, sources = set(), set(), set(), set()
    jobs, tags, total = [], Counter(), 0
    for spec in scenes:
        split, profile = spec["split"], spec["profile"]
        required = {"split", "profile", "file", "group"}
        check(required <= set(spec) <= required | {"host", "limit"} |
              ({"labels"} if split in SPLITS[2:] else set()))
        group = scalar(spec["group"]).strip().casefold()
        check(group not in groups)
        groups.add(group)
        path = source_file(manifest.parent, spec["file"])
        rows, digest = collect(path, profile, spec.get("limit", 2000), spec.get("host"))
        total += len(rows)
        keys = {r["key"] for r in rows if r["key"]}
        ids = {r[k] for r in rows for k in ("line_hash", "fingerprint")}
        check(total <= 20_000 and digest not in sources and seen.isdisjoint(ids) and scopes.isdisjoint(keys))
        if profile in base.PROFILES and profile != "lanl-auth":
            check(len({r["fingerprint"] for r in rows}) == len(rows))
        sources.add(digest)
        scopes.update(keys)
        seen.update(ids)
        answers = load(source_file(manifest.parent, spec["labels"])) if "labels" in spec else {}
        check(isinstance(answers, dict) and set(answers) <= {r["id"] for r in rows})
        check(all(v is None or type(v) is bool for v in answers.values()))
        labels = {r["id"]: answers.get(r["id"]) for r in rows}
        if split == "train":
            tags.update((profile, r["activity"]) for r in rows)
        jobs.append((split, profile, rows, labels, digest))
    vocab = None
    if plan["projection"] == "activity":
        keys = sorted(tags, key=lambda k: (-tags[k], k))
        vocab = dict(zip(keys, OPS))
    sets = {k: {} for k in SPLITS}
    stats = []
    for split, profile, rows, labels, _ in jobs:
        g = base.project(rows, vocab)
        sets[split].setdefault(profile, []).append((g, labels))
        stats.append(dict(split=split, profile=profile, observations=g.total,
                          recognized=len(g.ids), linked=len(g.active), pairs=len(g.edges)))
    identity = token(plan, [(digest, labels) for _, _, _, labels, digest in jobs])
    return sets, identity, stats
