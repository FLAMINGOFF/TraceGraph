"""Poll an explicitly selected local append log. Offsets advance only with HEAD."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import stat
import tempfile

from . import graph, store
from .adapters import KINDS, canonical
from .cloud import plugin_spec

MAX_CHUNK = 8 * 1024 * 1024


def _fingerprint(items):
    return sha256(canonical(items).encode()).hexdigest()


def _prefix(data, size, cancelled):
    digest = sha256()
    data.seek(0)
    while size:
        store._check_cancel(cancelled)
        chunk = data.read(min(size, 1024**2))
        if not chunk:
            raise ValueError("STREAM_CHANGED")
        digest.update(chunk)
        size -= len(chunk)
    return digest


def _observe(path, prior, cancelled):
    """Return complete lines, handling rename and copy-truncate at the next successful poll."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    if path.is_symlink() or not path.is_file():
        raise ValueError("INVALID_SOURCE")
    with os.fdopen(os.open(path, flags), "rb") as data:
        info = os.fstat(data.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("INVALID_SOURCE")
        identity = _fingerprint([info.st_dev, info.st_ino])
        if data.peek(16).startswith((b"ElfFile", b"\x1f\x8b", b"#separator", b"PK\x03\x04")):
            raise ValueError("STREAM_TEXT_ONLY")
        previous = prior["end"] if prior else 0
        generation = prior["generation"] if prior else 0
        rotation = prior and (prior["file_id"] != identity or info.st_size < previous)
        if prior and not rotation and info.st_size == previous and info.st_mtime_ns == prior["mtime_ns"]:
            return None, b"", previous, info.st_size
        if prior and not rotation:
            digest = _prefix(data, previous, cancelled)
            rotation = digest.hexdigest() != prior["prefix"]
        if not prior or rotation:
            generation += int(bool(rotation))
            previous = 0
            line = 0
            digest = _prefix(data, 0, cancelled)
        else:
            line = prior["lines_before"] + prior["lines"]
        data.seek(previous)
        raw = data.read(min(MAX_CHUNK, info.st_size - previous))
        cut = raw.rfind(b"\n") + 1
        if not cut:
            if len(raw) == MAX_CHUNK:
                raise ValueError("LINE_LIMIT")
            return None, b"", previous, info.st_size
        chunk = raw[:cut]
        end = previous + cut
        digest.update(chunk)
        # If a writer replaced bytes during the read, keep HEAD unchanged.
        if _prefix(data, end, cancelled).digest() != digest.digest():
            raise ValueError("STREAM_CHANGED")
        state = dict(file_id=identity, generation=generation, mtime_ns=info.st_mtime_ns,
                     start=previous, end=end, lines_before=line, lines=chunk.count(b"\n"),
                     prefix=digest.hexdigest())
        return state, chunk, end, info.st_size


def poll(root, case, params, cancelled=lambda: False):
    root = Path(root)
    kind = params.get("kind")
    if kind not in KINDS or kind in ("pcap", "evtx"):
        raise ValueError("STREAM_TEXT_ONLY")
    path = Path(params["path"])
    if path.resolve().is_relative_to(root.resolve()):
        raise ValueError("INVALID_SOURCE")
    store._check_cancel(cancelled)
    base = store._case(root, case)
    head = store.manifest(root, case) if (base/"HEAD").exists() else {}
    sid = head.get("snapshot_id")
    key = _fingerprint([kind, os.path.normcase(str(path.resolve()))])
    offset_us = params.get("offset_us", 0)
    uncertainty_us = params.get("uncertainty_us", 0)
    plugin = plugin_spec(params.get("plugin")) if kind == "plugin" else None
    if kind != "plugin" and params.get("plugin") is not None:
        raise ValueError("UNEXPECTED_PLUGIN")
    profile = _fingerprint([offset_us, uncertainty_us, plugin])
    prior = max((s["stream"] for s in head.get("sources", []) if s.get("stream", {}).get("key") == key),
                key=lambda v: (v["generation"], v["end"]), default=None)
    if prior and prior["profile"] != profile:
        raise ValueError("STREAM_PROFILE_CHANGED")
    state, chunk, offset, size = _observe(path, prior, cancelled)
    result = dict(snapshot_id=sid, case_id=case, state="partial" if size > offset else "idle",
                  offset=offset, bytes=size, backlog=size-offset, added=0, rejected=0,
                  conflicts=0, duplicates=0)
    if not chunk:
        return result
    if kind == "zeek" and any(line.lstrip().startswith(b"#") for line in chunk.splitlines()):
        raise ValueError("STREAM_JSONL_ONLY")
    state.update(key=key, profile=profile)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        staged = Path(tmp) / "range"
        staged.write_bytes(chunk)
        frozen = store.ingest(root, case, [(kind, staged)], build_graph=graph.build_graph,
                              rules=graph.RULESET, cancelled=cancelled, parquet=params.get("parquet"),
                              offset_us=offset_us, uncertainty_us=uncertainty_us, plugin=plugin,
                              _stream=state, _parent=sid)
    sid = frozen["snapshot_id"]
    src = next(s for s in frozen["sources"] if s.get("stream") == state)
    # These are counts from this range. A new conflict can also invalidate an
    # older coordinate, so differences of whole-snapshot counters are incorrect.
    from contextlib import closing
    with closing(store.open_snapshot(root, case, sid)) as db:
        rows = dict(db.execute("SELECT status,count(*) FROM observations WHERE source_id=? GROUP BY status",
                               (src["source_id"],)))
    return dict(result, snapshot_id=sid, state="rotated" if prior and state["generation"] != prior["generation"]
                else "imported", added=rows.get("added", 0), rejected=rows.get("rejected", 0),
                conflicts=rows.get("conflict", 0), duplicates=rows.get("duplicate", 0))
