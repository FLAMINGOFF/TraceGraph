"""Single-writer, copy-on-publish case storage with resumable JSONL ingestion."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import zlib
from collections import Counter
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path

from .adapters import EPOCH, KINDS, PARSER, InvalidRow, canonical, normalize
from .formats import audit_record, evtx_records, pcap_records, zeek_header
from .cloud import aws_record, index_entities, plugin_spec

LINE_LIMIT = 8 * 1024 * 1024
BATCH = 10_000
MAX_BYTES = 4 * 1024**3
ID = re.compile(r"[0-9a-f]{64}")
CASE = re.compile(r"[A-Za-z0-9_-]{1,64}")
RESERVED = re.compile(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", re.IGNORECASE)
SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
 source_id TEXT PRIMARY KEY, kind TEXT, sha256 TEXT, bytes INTEGER, gzip INTEGER,
 next_line INTEGER DEFAULT 1, offset INTEGER DEFAULT 0, done INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events (
 id TEXT PRIMARY KEY, t INTEGER NOT NULL, lo INTEGER NOT NULL, hi INTEGER NOT NULL,
 host TEXT NOT NULL, actor TEXT, pid INTEGER, object TEXT, op TEXT NOT NULL,
 origin_id TEXT, kind TEXT, meta TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conflicted_writes (
 id TEXT, kind TEXT, host TEXT, object TEXT, lo INTEGER, hi INTEGER,
 PRIMARY KEY(id,kind,host,object,lo,hi)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS observations (
 source_id TEXT, line_no INTEGER, offset INTEGER, raw_digest TEXT, event_id TEXT,
 status TEXT, error TEXT, PRIMARY KEY(source_id, line_no)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS fingerprints (id TEXT PRIMARY KEY, sig TEXT);
CREATE TABLE IF NOT EXISTS bridges (
 event_id TEXT, bro_id TEXT, sensor TEXT,
 PRIMARY KEY(event_id,bro_id,sensor)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT);
"""
INDEXES = """
CREATE INDEX IF NOT EXISTS obs_event ON observations(event_id);
CREATE INDEX IF NOT EXISTS event_time ON events(t,id);
CREATE INDEX IF NOT EXISTS event_file ON events(host,object,t,id);
CREATE INDEX IF NOT EXISTS event_actor ON events(host,actor,t,id);
CREATE INDEX IF NOT EXISTS event_kind ON events(kind,origin_id);
"""
_COPY_TABLES = ("sources", "events", "observations", "fingerprints", "bridges", "conflicted_writes")


def _case(root, case_id):
    if not isinstance(case_id, str) or not CASE.fullmatch(case_id) or RESERVED.fullmatch(case_id):
        raise ValueError("INVALID_CASE")
    base = Path(root) / case_id
    if base.is_symlink() or any((base / k).is_symlink() for k in ("sources", "snapshots", "HEAD", "stage")):
        raise ValueError("INVALID_CASE")
    return base


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _token(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("INVALID_SNAPSHOT")
    return value


def current(root, case_id):
    try:
        return _token((_case(root, case_id) / "HEAD").read_text("ascii").strip())
    except (OSError, UnicodeError):
        raise ValueError("NO_SNAPSHOT") from None


def _snapshot(root, case_id, sid):
    if sid is None:
        sid = current(root, case_id)
    path = _case(root, case_id) / "snapshots" / _token(sid)
    if not path.is_dir() or path.is_symlink():
        raise ValueError("NO_SNAPSHOT")
    return path


def manifest(root, case_id, snapshot_id=None):
    folder = _snapshot(root, case_id, snapshot_id)
    try:
        path = folder / "manifest.json"
        if path.is_symlink():
            raise ValueError("CORRUPT_MANIFEST")
        info = json.loads(path.read_text("utf-8"))
        if info["case_id"] != case_id or info["snapshot_id"] != folder.name:
            raise ValueError("SNAPSHOT_CHANGED")
        return info
    except (KeyError, OSError, UnicodeError, json.JSONDecodeError, TypeError):
        raise ValueError("CORRUPT_MANIFEST") from None


def verify_index(root, case_id, snapshot_id):
    """Recheck on explicit verification and export, outside the hot graph query path."""
    folder = _snapshot(root, case_id, snapshot_id)
    info = manifest(root, case_id, snapshot_id)
    index = folder / "index.sqlite"
    if index.is_symlink() or not index.is_file() or _file_hash(index) != info.get("index_sha256"):
        raise ValueError("SNAPSHOT_CHANGED")


def open_snapshot(root, case_id, snapshot_id=None):
    """Return a pinned, read-only connection. The caller owns and closes it."""
    folder = _snapshot(root, case_id, snapshot_id)
    db = folder / "index.sqlite"
    if db.is_symlink() or not db.is_file():
        raise ValueError("NO_SNAPSHOT")
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        metadata = dict(conn.execute("SELECT key,value FROM metadata"))
        if metadata.get("case_id") != case_id or metadata.get("snapshot_id") != folder.name:
            raise ValueError("SNAPSHOT_CHANGED")
        return conn
    except (sqlite3.Error, ValueError):
        conn.close()
        raise ValueError("SNAPSHOT_CHANGED") from None


def _check_cancel(cancelled):
    if cancelled is not None and cancelled():
        raise ValueError("CANCELLED")


def _stage_source(base, kind, path, max_bytes, cancelled, offset_us, uncertainty_us):
    """Copy bytes into a content-addressed vault. Never unpack archives to disk."""
    path = Path(path)
    if kind not in KINDS or path.is_symlink() or not path.is_file():
        raise ValueError("INVALID_SOURCE")
    if path.stat().st_size > max_bytes:
        raise ValueError("SOURCE_BUDGET")
    size = 0
    digest = hashlib.sha256()
    vault = base / "sources"
    with tempfile.TemporaryDirectory(dir=base / "stage") as tmp:
        temp = Path(tmp) / "source"
        with path.open("rb") as stream, temp.open("wb") as dest:
            magic = stream.peek(4)[:4]
            if magic.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", b"BZh", b"\xfd7zX")):
                raise ValueError("UNSUPPORTED_ARCHIVE")
            for block in iter(lambda: stream.read(1024**2), b""):
                _check_cancel(cancelled)
                size += len(block)
                if size > max_bytes:
                    raise ValueError("SOURCE_BUDGET")
                digest.update(block)
                dest.write(block)
            dest.flush()
            os.fsync(dest.fileno())
        sha = digest.hexdigest()
        file = vault / sha
        if file.is_symlink() or file.exists() and _file_hash(file) != sha:
            raise ValueError("EVIDENCE_CHANGED")
        if not file.exists():
            os.replace(temp, file)
    compressed = magic[:2] == b"\x1f\x8b"
    coordinate = "packet" if kind == "pcap" else "record" if kind in ("evtx", "ad") and magic == b"ElfF" else "line"
    if compressed and coordinate != "line":
        raise ValueError("UNSUPPORTED_BINARY_COMPRESSION")
    profile = f":{offset_us}:{uncertainty_us}" if offset_us or uncertainty_us else ""
    return {"source_id": _digest((kind + ":" + sha + profile).encode()), "kind": kind,
            "sha256": sha, "bytes": size, "gzip": compressed, "coordinate": coordinate,
            "offset_us": offset_us, "uncertainty_us": uncertainty_us}


def _source_path(base, sha):
    path = base / "sources" / _token(sha)
    if path.is_symlink() or not path.is_file():
        raise ValueError("EVIDENCE_CHANGED")
    return path


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidRow("DUPLICATE_KEY")
        result[key] = value
    return result


def _parse(line, kind, fallback, *, payload=None, fields=None, adjustment=(0, 0), plugin=None):
    try:
        text = line.decode("utf-8") if payload is None else payload
        text = text.removeprefix("\ufeff")
        if kind == "aws-vpc" and not text.lstrip().startswith("{"):
            row = aws_record(text)
        elif kind == "auditd" and not text.lstrip().startswith("{"):
            row = audit_record(text)
        elif kind == "zeek" and fields is not None:
            values = text.rstrip("\r\n").split("\t")
            if len(values) != len(fields):
                raise InvalidRow("INVALID_ZEEK_ROW")
            row = dict(zip(fields, values))
        else:
            row = json.loads(text, object_pairs_hook=_strict_object)
        payload_key = [row, adjustment] if any(adjustment) else row
        if plugin is not None:
            payload_key = [payload_key, plugin]
        signature = _digest(canonical(payload_key).encode())
        return normalize(row, kind, fallback, offset_us=adjustment[0], uncertainty_us=adjustment[1], plugin=plugin), signature
    except InvalidRow:
        raise
    except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError, AttributeError, KeyError):
        raise InvalidRow("INVALID_RECORD") from None


def _insert(conn, source_id, kind, n, offset, line, *, identity, payload=None, fields=None,
            adjustment=(0, 0), plugin=None, lines_before=0):
    error = event = None
    if len(line) > LINE_LIMIT:
        raise ValueError("LINE_LIMIT")
    try:
        values, sig = _parse(line, kind, f"@{identity}:{lines_before+n}", payload=payload, fields=fields, adjustment=adjustment, plugin=plugin)
        event = values[0]
        if kind == "ecar-bro":
            conn.execute("INSERT OR IGNORE INTO bridges VALUES (?,?,?)", values)
            status = "bridge"
        elif conn.execute("INSERT OR IGNORE INTO fingerprints VALUES (?,?)", (event, sig)).rowcount:
            conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", values)
            status = "added"
        elif conn.execute("SELECT sig FROM fingerprints WHERE id=?", (event,)).fetchone()[0] == sig:
            status = "duplicate"
        else:
            # NULL is sticky; a third copy cannot make a disputed event unambiguous.
            conn.execute("UPDATE fingerprints SET sig=NULL WHERE id=?", (event,))
            # Retain only blocking coordinates. A later read must not silently
            # reconnect to an older file version across a disputed write.
            if values[8] in ("partial", "replace") and values[7] is not None:
                conn.execute("INSERT OR IGNORE INTO conflicted_writes VALUES (?,?,?,?,?,?)",
                             (event, kind, values[4], values[7], values[2], values[3]))
            status, error = "conflict", "ID_CONFLICT"
    except InvalidRow as exc:
        status, error = "rejected", str(exc)
    conn.execute("INSERT INTO observations VALUES (?,?,?,?,?,?,?)",
                 (source_id, n, offset, _digest(line), event, status, error))


def _append(conn, base, src, max_bytes, cancelled):
    key, kind = src["source_id"], src["kind"]
    conn.execute("INSERT OR IGNORE INTO sources(source_id,kind,sha256,bytes,gzip) VALUES (?,?,?,?,?)",
                 (key, kind, src["sha256"], src["bytes"], src["gzip"]))
    n, offset, done = conn.execute("SELECT next_line,offset,done FROM sources WHERE source_id=?", (key,)).fetchone()
    if done:
        return
    path = _source_path(base, src["sha256"])
    other = conn.execute("SELECT coalesce(sum(offset),0) FROM sources WHERE source_id<>?", (key,)).fetchone()[0]
    adjustment = (src.get("offset_us", 0), src.get("uncertainty_us", 0))
    # The evidence identity remains stable across clock corrections.
    identity = _digest((kind + ":" + src["sha256"]).encode())
    plugin = plugin_spec(src.get("plugin")) if kind == "plugin" else None
    lines_before = 0
    if "stream" in src:
        stream_id = src["stream"]
        # A stream identifies the file generation. Grouping lines into batches
        # must not change synthetic host identities or events lacking a native ID.
        identity = _digest(canonical([kind, stream_id["key"], stream_id["generation"]]).encode())
        lines_before = stream_id["lines_before"]

    def checkpoint(complete):
        conn.execute("UPDATE sources SET next_line=?,offset=?,done=? WHERE source_id=?",
                     (n, offset, int(complete), key))
        conn.commit()

    coordinate = src.get("coordinate", "line")
    if coordinate in ("packet", "record"):
        if other + src["bytes"] > max_bytes:
            raise ValueError("SOURCE_BUDGET")
        reader = evtx_records if coordinate == "record" else pcap_records
        for seq, (pos, raw, projection) in enumerate(reader(path), 1):
            if seq % 256 == 1:
                _check_cancel(cancelled)
            if seq < n:
                continue
            _insert(conn, key, kind, n, pos, raw, identity=identity, payload=projection, adjustment=adjustment)
            n += 1
            if seq % BATCH == 0:
                checkpoint(False)
        offset = src["bytes"]
        checkpoint(True)
        return

    with (gzip.open(path, "rb") if src["gzip"] else path.open("rb")) as stream:
        fields = None
        if kind == "zeek" and offset:
            # TSV fields can change in concatenated Zeek logs. Restore the last
            # header before the checkpoint without re-indexing any rows.
            while stream.tell() < offset:
                _check_cancel(cancelled)
                raw = stream.readline(LINE_LIMIT + 1)
                if not raw or len(raw) > LINE_LIMIT:
                    raise ValueError("INVALID_ZEEK_HEADER")
                if raw.startswith(b"#"):
                    fields = zeek_header(raw, fields)
        else:
            stream.seek(offset)
        while True:
            _check_cancel(cancelled)
            for _ in range(BATCH):
                line = stream.readline(LINE_LIMIT + 1)
                if not line:
                    checkpoint(True)
                    return
                if other + offset + len(line) > max_bytes:
                    raise ValueError("SOURCE_BUDGET")
                if len(line) > LINE_LIMIT:
                    raise ValueError("LINE_LIMIT")
                if kind == "zeek" and line.startswith(b"#"):
                    fields = zeek_header(line, fields)
                    conn.execute("INSERT INTO observations VALUES (?,?,?,?,NULL,'header',NULL)",
                                 (key, n, offset, _digest(line)))
                else:
                    _insert(conn, key, kind, n, offset, line, identity=identity, fields=fields,
                            adjustment=adjustment, plugin=plugin, lines_before=lines_before)
                n += 1
                offset += len(line)
            checkpoint(False)


def _freeze(conn):
    conn.executescript(INDEXES)
    conn.execute("""INSERT OR IGNORE INTO conflicted_writes
                    SELECT id,kind,host,object,lo,hi FROM events
                    WHERE id IN (SELECT id FROM fingerprints WHERE sig IS NULL)
                    AND op IN ('partial','replace') AND object IS NOT NULL""")
    conn.execute("DELETE FROM events WHERE id IN (SELECT id FROM fingerprints WHERE sig IS NULL)")
    conn.execute("""UPDATE observations SET status='conflict',error='ID_CONFLICT'
                    WHERE status IN ('added','duplicate')
                      AND event_id IN (SELECT id FROM fingerprints WHERE sig IS NULL)""")
    index_entities(conn)
    counts = Counter(dict(conn.execute("SELECT status,count(*) FROM observations GROUP BY status")))
    rows = sum(counts.values())
    events = conn.execute("SELECT count(*) FROM events").fetchone()[0]
    total = conn.execute("SELECT sum(next_line-1) FROM sources").fetchone()[0]
    if rows != total or events != counts["added"]:
        raise ValueError("COUNT_MISMATCH")
    return {"rows": rows, **({"headers": counts["header"]} if counts["header"] else {}), "added": counts["added"], "duplicates": counts["duplicate"],
            "conflicts": counts["conflict"], "rejected": counts["rejected"],
            "bridges": counts["bridge"], "events": events}


def _parquet(conn, folder):
    """Stream a bounded batch, partitioned by UTC day and stable host bucket."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    cursor = conn.execute("SELECT * FROM events ORDER BY t,id")
    headers = [column[0] for column in cursor.description]
    schema = pa.schema([(k, pa.int64() if k in ("t", "lo", "hi", "pid") else pa.string())
                        for k in headers] + [("day", pa.string()), ("bucket", pa.string())])
    def flush(rows, batch):
        table = pa.Table.from_pylist(rows, schema=schema)
        pq.write_to_dataset(table, root_path=str(folder / "events"), partition_cols=["day", "bucket"],
                            compression="zstd", basename_template=f"part-{batch}-{{i}}.parquet")

    # A single sparse input chunk can exceed Arrow's 1,024 partition limit.
    # Bound writers per call and keep basenames unique across repeated buckets.
    batch = 0
    while chunk := cursor.fetchmany(BATCH):
        rows, partitions = [], set()
        for r in chunk:
            row = dict(zip(headers, r))
            row["day"] = (EPOCH + timedelta(microseconds=row["t"])).date().isoformat()
            row["bucket"] = _digest(row["host"].encode())[:1]
            key = row["day"], row["bucket"]
            if len(partitions) >= 128 and key not in partitions:
                flush(rows, batch)
                batch += 1
                rows, partitions = [], set()
            partitions.add(key)
            rows.append(row)
        flush(rows, batch)
        batch += 1


def scan_parquet(root, case_id, snapshot_id=None):
    """Return operation counts from DuckDB for independent reconciliation."""
    import duckdb
    folder = _snapshot(root, case_id, snapshot_id)
    info = manifest(root, case_id, folder.name)
    parts = sorted((folder / "events").glob("day=*/bucket=*/*.parquet"))
    if any(p.is_symlink() or not p.resolve().is_relative_to(folder.resolve()) for p in parts):
        raise ValueError("ARTIFACT_CHANGED")
    actual = {p.relative_to(folder).as_posix(): _file_hash(p) for p in parts}
    if actual != info["artifacts"]:
        raise ValueError("ARTIFACT_CHANGED")
    paths = [str(f) for f in parts]
    if not paths:
        return {}
    with duckdb.connect(":memory:") as con:
        return dict(con.read_parquet(paths, hive_partitioning=False).aggregate("op,count(*)", "op").fetchall())


def _initialise(conn, parent):
    conn.executescript(SCHEMA)
    if parent is not None and not conn.execute("SELECT 1 FROM sources LIMIT 1").fetchone():
        conn.execute("ATTACH DATABASE ? AS previous", (parent.resolve().as_uri() + "?mode=ro&immutable=1",))
        with conn:
            for table in _COPY_TABLES:  # fixed internal allowlist
                conn.execute(f"INSERT INTO {table} SELECT * FROM previous.{table}")
        conn.execute("DETACH DATABASE previous")


@contextmanager
def _writer(base):
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    for sub in ("sources", "stage", "snapshots"):
        (base / sub).mkdir(mode=0o700, exist_ok=True)
    lock = base / "writer.sqlite"
    if lock.is_symlink():
        raise ValueError("INVALID_CASE")
    with closing(sqlite3.connect(lock, timeout=1)) as owner:
        owner.execute("BEGIN IMMEDIATE")
        yield


def _build(root, base, info, parent, callback, max_bytes, cancelled):
    sid = info["snapshot_id"]
    checkpoint = base / "stage" / (sid + ".sqlite")
    if checkpoint.is_symlink():
        raise ValueError("INVALID_CASE")
    with closing(sqlite3.connect(checkpoint, uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        _initialise(conn, parent)
        for src in info["sources"]:
            _append(conn, base, src, max_bytes, cancelled)
        if conn.execute("SELECT sum(offset) FROM sources").fetchone()[0] > max_bytes:
            raise ValueError("SOURCE_BUDGET")
        info["counts"] = _freeze(conn)
        conn.commit()
    # Graph failures never damage the source checkpoint or an older snapshot.
    with tempfile.TemporaryDirectory(dir=base / "stage") as tmp:
        folder = Path(tmp) / "snapshot"
        folder.mkdir()
        index = folder / "index.sqlite"
        shutil.copyfile(checkpoint, index)
        with closing(sqlite3.connect(index)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.executemany("INSERT INTO metadata VALUES (?,?)", [(k, info[k]) for k in
                             ("case_id", "snapshot_id", "parser", "rules")])
            conn.commit()
            _check_cancel(cancelled)
            callback(conn)
            conn.commit()
            _check_cancel(cancelled)
            info["time_range_us"] = list(conn.execute("SELECT min(lo),max(hi) FROM events").fetchone())
            info["operations"] = dict(conn.execute("SELECT op,count(*) FROM events GROUP BY op"))
            info["errors"] = dict(conn.execute("""SELECT error,count(*) FROM observations
                                                  WHERE error IS NOT NULL GROUP BY error"""))
            if info["parquet"]:
                _parquet(conn, folder)
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("CORRUPT_SNAPSHOT")
        info["index_sha256"] = _file_hash(index)
        info["artifacts"] = {p.relative_to(folder).as_posix(): _file_hash(p)
                             for p in sorted(folder.rglob("*.parquet"))}
        with (folder / "manifest.json").open("w", encoding="utf-8") as stream:
            stream.write(canonical(info))
            stream.flush()
            os.fsync(stream.fileno())
        _check_cancel(cancelled)
        os.replace(folder, base / "snapshots" / sid)
    checkpoint.unlink(missing_ok=True)


def ingest(root, case_id, sources, *, build_graph, rules="v1", parquet=None,
           max_bytes=MAX_BYTES, cancelled=None, offset_us=0, uncertainty_us=0,
           plugin=None, _stream=None, _parent=None):
    """Append source files to a case. Only a completed snapshot advances HEAD."""
    if (type(offset_us) is not int or not -(2**63) <= offset_us < 2**63
            or type(uncertainty_us) is not int or not 0 <= uncertainty_us < 2**63):
        raise ValueError("INVALID_CLOCK")
    sources = list(sources or ())
    if not sources or type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("INVALID_SOURCE")
    using_plugin = any(kind == "plugin" for kind, _ in sources)
    if using_plugin:
        plugin = plugin_spec(plugin)
    elif plugin is not None:
        raise ValueError("UNEXPECTED_PLUGIN")
    if parquet is None:
        try:
            import pyarrow.parquet  # noqa: F401
            parquet = True
        except ImportError:
            parquet = False
    base = _case(root, case_id)
    try:
        with _writer(base):
            previous = manifest(root, case_id) if (base / "HEAD").exists() else {}
            # A recalibrated copy supersedes the old projection of the same
            # evidence in the next snapshot. Never mix clock profiles.
            if _stream is not None and previous.get("snapshot_id") != _parent:
                raise ValueError("STREAM_ADVANCED")

            def identity(metadata):
                # Different byte ranges can have identical bytes. Track each range.
                return metadata["kind"], metadata["sha256"], canonical(metadata.get("stream"))

            known = {identity(s): s for s in previous.get("sources", [])}
            for kind, path in sources:
                src = _stage_source(base, kind, path, max_bytes, cancelled, offset_us, uncertainty_us)
                if kind == "plugin":
                    src["plugin"] = plugin
                if _stream is not None:
                    src["stream"] = _stream
                if kind == "plugin" or _stream is not None:
                    src["source_id"] = _digest(canonical(src).encode())
                known[identity(src)] = src
            if sum(s["bytes"] for s in known.values()) > max_bytes:
                raise ValueError("SOURCE_BUDGET")
            ordered = sorted(known.values(), key=lambda item: item["source_id"])
            info = {"case_id": case_id, "sources": ordered,
                    "parser": PARSER, "rules": rules, "parquet": bool(parquet)}
            sid = info["snapshot_id"] = _digest(canonical(info).encode())
            parent = None
            if previous:
                verify_index(root, case_id, previous["snapshot_id"])
                old_sources = {s["source_id"] for s in previous["sources"]}
                if previous["parser"] == PARSER and old_sources.issubset(s["source_id"] for s in ordered):
                    parent = _snapshot(root, case_id, previous["snapshot_id"]) / "index.sqlite"
                for s in previous["sources"]:
                    if _file_hash(_source_path(base, s["sha256"])) != s["sha256"]:
                        raise ValueError("EVIDENCE_CHANGED")
            if not (base / "snapshots" / sid).exists():
                _build(root, base, info, parent, build_graph, max_bytes, cancelled)
            else:
                info = manifest(root, case_id, sid)
                if _file_hash(_snapshot(root, case_id, sid) / "index.sqlite") != info["index_sha256"]:
                    raise ValueError("SNAPSHOT_CHANGED")
            _check_cancel(cancelled)
            with tempfile.TemporaryDirectory(dir=base / "stage") as tmp:
                pointer = Path(tmp) / "HEAD"
                with pointer.open("w", encoding="ascii") as f:
                    f.write(sid)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(pointer, base / "HEAD")
            return info
    except (OSError, EOFError, zlib.error, sqlite3.Error, ImportError):
        raise ValueError("INGEST_FAILED") from None


def evidence_many(root, case_id, snapshot_id, event_ids):
    """Check source and original line digests. Never return changed input bytes."""
    base = _case(root, case_id)
    ids = sorted(set(event_ids))
    records = {}
    by_file = {}
    profiles = {s["source_id"]: s for s in manifest(root, case_id, snapshot_id)["sources"]}
    bridges = {}
    with closing(open_snapshot(root, case_id, snapshot_id)) as conn:
        for start in range(0, len(ids), 400):
            batch = ids[start:start+400]
            marks = ",".join("?" for _ in batch)
            for row in conn.execute(f"""
                SELECT o.event_id,o.source_id,o.line_no,o.offset,o.raw_digest,s.sha256,s.gzip,o.status
                FROM observations o JOIN sources s USING(source_id)
                WHERE o.event_id IN ({marks}) AND o.status IN ('added','bridge')
                ORDER BY o.source_id,o.line_no
            """, batch):
                item = {"source_id": row["source_id"], "line_no": row["line_no"],
                        "sha256": row["sha256"], "raw_digest": row["raw_digest"], "verified": False}
                profile = profiles.get(row["source_id"])
                if not profile or profile["sha256"] != row["sha256"]:
                    raise ValueError("SNAPSHOT_CHANGED")
                item.update(kind=profile["kind"], offset=row["offset"],
                            coordinate=profile.get("coordinate", "line"),
                            offset_us=profile.get("offset_us", 0), uncertainty_us=profile.get("uncertainty_us", 0))
                if "stream" in profile:
                    mark = profile["stream"]
                    item.update(stream_generation=mark["generation"], stream_offset=mark["start"]+row["offset"],
                                stream_line_no=mark["lines_before"]+row["line_no"])
                if row["status"] == "added":
                    item["raw"] = None
                    records[row["event_id"]] = item
                else:
                    bridges.setdefault(row["event_id"], []).append(item)
                by_file.setdefault((row["sha256"], item["coordinate"]), []).append((row, item))
    if len(records) != len(ids):
        raise ValueError("NO_EVIDENCE")
    for (digest, coordinate), pairs in by_file.items():
        try:
            path = _source_path(base, digest)
            if _file_hash(path) != digest:
                continue
            if coordinate in ("packet", "record"):
                reader = evtx_records if coordinate == "record" else pcap_records
                wanted = {item["line_no"]: item for _, item in pairs}
                for seq, (pos, raw, projection) in enumerate(reader(path), 1):
                    item = wanted.pop(seq, None)
                    if item and pos == item["offset"] and _digest(raw) == item["raw_digest"]:
                        item.update(verified=True, raw=projection)
                    if not wanted:
                        break
                continue
            with (gzip.open(path, "rb") if pairs[0][0]["gzip"] else path.open("rb")) as stream:
                for row, item in sorted(pairs, key=lambda pair: pair[0]["offset"]):
                    stream.seek(row["offset"])
                    line = stream.readline(LINE_LIMIT + 1)
                    if _digest(line) == row["raw_digest"]:
                        if row["status"] == "added":
                            item["raw"] = line.decode().rstrip("\r\n")
                        item["verified"] = True
        except (OSError, ValueError, EOFError, zlib.error):
            continue
    for key, result in records.items():
        result["bridges"] = bridges.get(key, [])
        if not all(b["verified"] for b in result["bridges"]):
            result.update(verified=False, raw=None)
    return records


def evidence(root, case_id, snapshot_id, event_id):
    return evidence_many(root, case_id, snapshot_id, [event_id])[event_id]
