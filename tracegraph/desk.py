"""Evidence inventory, analyst replay, scoped cross-case clusters, privacy and notebooks."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile
import time

from . import cases, graph, store
from .adapters import canonical


def sha(obj):
    return sha256(canonical(obj).encode()).hexdigest()


def read(base, name):
    path = base / name
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_size > 16*1024*1024)):
        raise ValueError("INVALID_DOCUMENT")
    records = json.loads(path.read_bytes()) if path.exists() else []
    if not isinstance(records, list) or any(not isinstance(r, dict) or
            r.get("id") != sha({k: v for k, v in r.items() if k != "id"}) for r in records):
        raise ValueError("INVALID_DOCUMENT")
    return records


def append(base, name, record, *, expected=None):
    with store._writer(base):
        rows = read(base, name)
        if expected is not None and expected != (rows[0]["id"] if rows else ""):
            raise ValueError("STALE_REVISION")
        entry = dict(record, id=sha(record))
        if any(r["id"] == entry["id"] for r in rows):
            return entry
        payload = canonical([entry, *rows]).encode()
        if len(rows) >= 200 or len(payload) > 16*1024*1024:
            raise ValueError("DOCUMENT_LIMIT")
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            path = Path(tmp) / "entry"
            with path.open("xb") as out:
                out.write(payload)
                out.flush()
                os.fsync(out.fileno())
            os.replace(path, base / name)
    return entry


def title(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= len(value) <= 120:
        raise ValueError("INVALID_TITLE")
    return value.strip()


_PATTERNS = (
    ("secret", re.compile(r"(?i)\b(?:password|passwd|secret|api[_-]?key|authorization|access[_-]?token)\b[\"']?\s*[=:]\s*[\"']?(?:bearer\s+)?[^\s,\"']{1,2048}")),
    ("email", re.compile(r"(?i)\b[\w.+-]{1,80}@[\w.-]{1,190}\.[a-z]{2,24}\b")),
    ("ipv4", re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")),
    ("ipv6", re.compile(r"(?i)(?<![\w:])(?:[0-9a-f]{0,4}:){2,7}[\da-f]{0,4}(?![:\w])")),
    ("mac", re.compile(r"(?i)\b(?:[\da-f]{2}[:-]){5}[\da-f]{2}\b")),
    ("sid", re.compile(r"(?i)\bS-1-\d+(?:-\d+){2,15}\b")),
    ("profile", re.compile(r"(?i)(?:[a-z]:[\\/]users[\\/]|/(?:home|users)/)[^/\\\s]{1,120}")),
    ("phone", re.compile(r"(?<!\w)(?:\+\d{1,3}[\s.-]?)?(?:\d[\s.-]?){9,14}\d(?!\w)")),
)


def redact(text):
    if not isinstance(text, str) or len(text) > 65536:
        raise ValueError("INVALID_TEXT")
    counts, aliases = Counter(), {}
    for kind, pattern in _PATTERNS:
        def substitute(match):
            value = match.group()
            if kind.startswith("ipv"):
                try:
                    ipaddress.ip_address(value)
                except ValueError:
                    return value
            counts[kind] += 1
            return aliases.setdefault((kind, value), f"[{kind.upper()}-{counts[kind]}]")
        text = pattern.sub(substitute, text)
    return dict(text=text, counts=dict(counts))


def operator(entry):
    try:
        actor = json.loads(entry["detail"]).get("operator")
        return actor if isinstance(actor, str) and store.CASE.fullmatch(actor) else "local"
    except (ValueError, AttributeError):
        return "local"


def center(root, case, sid, info, db, trace, cancelled):
    chain = cases.audit(root, case)
    if not chain["verified"]:
        raise ValueError("AUDIT_CHANGED")
    cases.verify(root, case, cancelled)
    source_counts = dict(db.execute("SELECT source_id,count(*) FROM observations GROUP BY source_id"))
    sources = [dict(kind=s["kind"], sha256=s["sha256"], bytes=s["bytes"], source_id=s["source_id"],
                    rows=source_counts.get(s["source_id"], 0)) for s in info["sources"]]
    sensitive = Counter()
    for row in trace["events"]:
        store._check_cancel(cancelled)
        values = db.execute("SELECT meta FROM events WHERE id=?", (row["id"],)).fetchone()
        for field in (row["object"], row["actor"], row["host"], values[0]):
            if field:
                sensitive.update(redact(field[:65536])["counts"])
    activity = [dict(seq=e["seq"], at=e["at"], action=e["action"], operator=operator(e),
                     run_id=e["run_id"], snapshot_id=e["snapshot_id"]) for e in chain["entries"][:300]]
    return dict(dna=sha(["tracegraph.evidence/1", sorted({s["sha256"] for s in sources})]),
                snapshot_id=sid, verified=True, sources=sources, events=info["counts"]["events"],
                operations=info["operations"], activity=activity, activity_limited=len(chain["entries"])>300,
                audit_head=chain["head"], sensitive=dict(sensitive), scanned=len(trace["events"]))


def playback(root, case, params, cancelled):
    from .service import _run
    chain = cases.audit(root, case)
    if not chain["verified"]:
        raise ValueError("AUDIT_CHANGED")
    index = graph.integer(params.get("seq"), 1, max(1, len(chain["entries"])))
    if not chain["entries"]:
        raise ValueError("NO_RUN")
    item = chain["entries"][-index]
    sid, run_id = item["snapshot_id"], item["run_id"]
    if not run_id:
        raise ValueError("NO_RUN")
    record = _run(root, case, sid, run_id)
    store.verify_index(root, case, sid)
    with closing(store.open_snapshot(root, case, sid)) as db:
        db.set_progress_handler(lambda: int(cancelled()), 2000)
        result = graph.trace(db, **record["query"])
    if sha(result) != record["result_digest"]:
        raise ValueError("SNAPSHOT_CHANGED")
    return dict(action=item["action"], snapshot_id=sid, run_id=run_id, verified=True,
                seq=index, events=len(result["events"]), links=len(result["links"]),
                operator=operator(item), result_digest=record["result_digest"])


def clusters(root, other, trace, cancelled):
    """Group shared host-scoped entity observations, never traversed as causal links."""
    sid = store.current(root, other)
    groups = defaultdict(list)
    for e in trace["events"]:
        for field in ("actor", "object"):
            if e[field]:
                groups[e["kind"], e["host"], field, e[field]].append(e)
    hits, limited = [], len(groups) > 512
    with closing(store.open_snapshot(root, other, sid)) as db:
        db.set_progress_handler(lambda: int(cancelled()), 2000)
        for (kind, host, field, value), current in sorted(groups.items())[:512]:
            store._check_cancel(cancelled)
            # Cloud/account identifiers also need the same namespace.
            if kind not in ("ecar", "ecar-bro", "sysmon", "auditd", "replay", "evtx"):
                continue
            matches = db.execute("SELECT id,op,t FROM events WHERE kind=? AND host=? AND "+field+
                                 "=? ORDER BY t,id LIMIT 65", (kind, host, value)).fetchall()
            if not matches:
                continue
            limited |= len(matches)>64 or len(current)>64
            matches = matches[:64]
            common = {e["op"] for e in current} & {r["op"] for r in matches}
            weight = (55 if field == "actor" else 45) + (15 if common else 0)
            if len(matches) > 1 and len(current) > 1:
                weight += 10
            hits.append(dict(kind=field, weight=weight, events=[e["id"] for e in current[:64]],
                             other_events=[r["id"] for r in matches],
                             reason="kind + host + "+field+(" + operation" if common else "")))
    hits.sort(key=lambda x: (-x["weight"], x["kind"], x["events"]))
    return dict(clusters=hits[:100], other_snapshot_id=sid, truncated=limited or len(hits)>100 or trace["truncated"])


def journal(root, case, sid, user, params, trace, query, db, cancelled):
    from . import analytics, assistant, research, scenarios
    base = store._case(root, case)
    command = params.get("command", "list")
    if command not in ("list", "save", "run"):
        raise ValueError("INVALID_COMMAND")
    steps = params.get("steps")
    allowed = ("summary", "ask", "rules", "gaps", "models", "exclude", "memo")
    if command != "list":
        if not isinstance(steps, list) or not 1 <= len(steps) <= 24:
            raise ValueError("INVALID_WORKFLOW")
        for step in steps:
            if (not isinstance(step, dict) or set(step)-{"type", "value"}
                    or step.get("type") not in allowed or not isinstance(step.get("value", ""), str)
                    or len(step.get("value", "")) > 2048):
                raise ValueError("INVALID_WORKFLOW")
        if sum(s["type"] in ("models", "exclude") for s in steps)>4:
            raise ValueError("WORKFLOW_LIMIT")
    if command == "save":
        append(base, "notebooks.json", dict(title=title(params.get("title")), by=user or "local",
                steps=steps, at=time.time_ns()//1_000_000, run_id=params["run_id"], snapshot_id=sid))
    books = read(base, "notebooks.json")
    outputs = []
    if command == "run":
        for s in steps:
            store._check_cancel(cancelled)
            kind, arg = s["type"], s.get("value", "").strip()
            refs = []
            if kind == "memo":
                text = arg
            elif kind in ("summary", "ask", "gaps"):
                question = {"summary": "timeline summary", "gaps": "missing evidence"}.get(kind, arg)
                reply = assistant.answer(trace, dict(question=question, language=params.get("language", "zh")), query, db)
                text, refs = reply["answer"], reply["citations"]
            elif kind == "rules":
                findings = analytics.analyze(db, trace, seed=query["seed"],
                                             direction=query.get("direction", "backward"))["findings"]
                refs = sorted({e["event_id"] for e in findings})
                text = f"{len(findings)} hits · {len(refs)} events"
            elif kind == "models":
                result = research.score(trace, dict(algorithm=arg or "all"), cancelled)["models"]
                refs = list(dict.fromkeys(r["event_id"] for model in result for r in model["ranked"][:3]))
                text = " · ".join(f"{m['name']} {m['flagged']}/{m['scored']}" for m in result)
            elif kind == "exclude":
                result = scenarios.evaluate(db, trace, query, dict(exclude=[arg]), cancelled)
                refs = result["removed"]
                text = f"{result['before']} → {result['after']}" + (" · truncated" if result["truncated"] else "")
            outputs.append(dict(type=kind, text=text, refs=refs[:24]))
    return dict(books=books, outputs=outputs, digest=sha([sid, params["run_id"], steps, outputs]))
