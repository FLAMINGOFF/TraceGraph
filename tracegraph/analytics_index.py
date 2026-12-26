"""Typed, lossless adjacency index for temporally ordered snapshot DAGs.

The optional writer uses NumPy. The reader is standard-library only. Reader
results describe local topology, without adding or interpreting any evidence.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import struct
import tempfile

from . import graph

TYPES = ("actor", "version", "create", "network")
_HEADER = struct.Struct("<8sIIQI")       # magic, direction, nodes, edges, payload bytes
_PAIR = struct.Struct("<II")
_MAGIC = b"TGCSR001"
MAX_NODES = 2**30


def write_index(path, count, batches, *, backward=False):
    """Each batch covers n rows, then parallel source, neighbor, type vectors.

    Sources are global ordinals sorted by row, including repeated values. An
    empty row uses no edge bytes. A pair of indices retains both directions.
    """
    import numpy as np
    graph.integer(count, 0, MAX_NODES)
    offset = _HEADER.size + 4 * (count + 1)
    payload = edges = first = 0
    with Path(path).open("xb") as out:
        out.seek(_HEADER.size)
        out.write(struct.pack("<I", 0))
        for n, a, b, kind in batches:
            graph.integer(n, 1, count - first)
            src, dst, tags = (np.asarray(v, dtype=np.int64) for v in (a, b, kind))
            if (any(v.ndim != 1 for v in (src, dst, tags)) or not len(src) == len(dst) == len(tags)
                    or np.any(src[1:] < src[:-1]) or np.any(src < first) or np.any(src >= first + n)
                    or np.any(tags < 0) or np.any(tags >= len(TYPES))
                    or np.any(dst < 0) or np.any(dst >= count)):
                raise ValueError("INVALID_INDEX_BATCH")
            distances = src - dst if backward else dst - src
            if np.any(distances <= 0):
                raise ValueError("INVALID_TIME_ORDER")
            codes = ((distances - 1) << 2) | tags
            lengths = 1 + np.searchsorted([127, 16383, 2097151, 268435455], codes)
            size = int(lengths.sum())
            if size + payload >= 2**32:
                raise ValueError("INDEX_PAYLOAD_LIMIT")
            ends = np.bincount(src - first, weights=lengths, minlength=n).cumsum(dtype=np.int64)
            if len(ends) != n or int(ends[-1]) != size:
                raise ValueError("INVALID_INDEX_BATCH")
            out.seek(_HEADER.size + 4 * (first + 1))
            out.write((ends + payload).astype("<u4").tobytes())
            data = np.empty(size, dtype=np.uint8)
            starts = lengths.cumsum() - lengths
            while len(codes):
                more = codes > 127
                data[starts] = (codes & 127) | (more.astype(np.int64) << 7)
                codes, starts = codes[more] >> 7, starts[more] + 1
            out.seek(offset + payload)
            out.write(data.tobytes())
            edges += len(src)
            payload += size
            first += n
        if first != count:
            raise ValueError("INCOMPLETE_INDEX")
        out.seek(0)
        out.write(_HEADER.pack(_MAGIC, int(backward), count, edges, payload))
    return dict(nodes=count, edges=edges, payload_bytes=payload, bytes=offset+payload)


class Index:
    """One reader per thread. Reads only two offsets and the requested row."""
    def __init__(self, path, *, mapped=False):
        self.file = Path(path).open("rb")
        try:
            header = self.file.read(_HEADER.size)
            if len(header) != _HEADER.size:
                raise ValueError("INVALID_INDEX")
            magic, direction, self.count, self.edges, self.size = _HEADER.unpack(header)
            self.offset = _HEADER.size + 4 * (self.count + 1)
            if (magic != _MAGIC or direction not in (0, 1) or self.count > MAX_NODES
                    or self.file.seek(0, 2) != self.offset + self.size):
                raise ValueError("INVALID_INDEX")
            self.backward = bool(direction)
            if mapped:
                # Read-only mapping. Pages are loaded by the operating system on demand.
                import mmap
                stream = self.file
                self.file = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
                stream.close()
        except Exception:
            self.file.close()
            raise

    def close(self):
        self.file.close()

    def neighbors(self, node):
        graph.integer(node, 0, self.count-1)
        self.file.seek(_HEADER.size + 4*node)
        left, right = _PAIR.unpack(self.file.read(_PAIR.size))
        if not left <= right <= self.size:
            raise ValueError("INVALID_INDEX")
        self.file.seek(self.offset + left)
        value = shift = 0
        remaining = right - left
        while remaining:
            block = self.file.read(min(remaining, 65536))
            if not block:
                raise ValueError("INVALID_INDEX")
            remaining -= len(block)
            for byte in block:
                value |= (byte & 127) << shift
                if byte & 128:
                    shift += 7
                    if shift > 28:
                        raise ValueError("INVALID_INDEX")
                    continue
                distance = (value >> 2) + 1
                target = node - distance if self.backward else node + distance
                if not 0 <= target < self.count:
                    raise ValueError("INVALID_INDEX")
                yield target, TYPES[value & 3]
                shift = value = 0
        if shift:
            raise ValueError("INVALID_INDEX")


def walk(index, seed, *, lo=0, hi=None, strict=False, max_hops=6, max_nodes=300, max_edges=600):
    """Bounded topology preview over [lo, hi). Return examined links and visited ordinals."""
    hi = index.count if hi is None else hi
    graph.integer(lo, 0, index.count-1)
    graph.integer(hi, lo+1, index.count)
    graph.integer(seed, lo, hi-1)
    graph.integer(max_hops, 0, 100)
    graph.integer(max_nodes, 1, 2000)
    graph.integer(max_edges, 1, 6000)
    if type(strict) is not bool:
        raise ValueError("INVALID_QUERY")
    visited = {seed}
    frontier = [seed]
    links = []
    for depth in range(max_hops+1):
        following = []
        for key in frontier:
            for other, kind in index.neighbors(key):
                if (strict and kind == "actor") or not lo <= other < hi:
                    continue
                if other not in visited:
                    if depth == max_hops or len(visited) >= max_nodes or len(links) >= max_edges:
                        return sorted(visited), links, True
                    visited.add(other)
                    following.append(other)
                if len(links) >= max_edges:
                    return sorted(visited), links, True
                links.append((other, key, kind) if index.backward else (key, other, kind))
        if not following:
            break
        frontier = following
    return sorted(visited), links, False


def snapshot_index(db: sqlite3.Connection, dest: Path, batch=50_000):
    """Copy a pinned snapshot's DAG topology, preserving event-ID lookup.

    The output contains sensitive identifiers. Use private case storage.
    Original evidence, temporal intervals and uncertainty are still read from
    SQLite. Always rerun full investigations on that authoritative snapshot.
    """
    graph.integer(batch, 1, 500_000)
    dest = Path(dest)
    if dest.exists() or dest.is_symlink():
        raise ValueError("INDEX_EXISTS")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        workspace = Path(tmp)
        output = workspace / "ready"
        output.mkdir(mode=0o700)
        meta = dict(db.execute("SELECT key,value FROM metadata"))
        with closing(sqlite3.connect(output / "identities.sqlite")) as mapping:
            mapping.execute("CREATE TABLE nodes(ord INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL)")
            mapping.executemany("INSERT INTO nodes VALUES (?,?)",
                                enumerate(r[0] for r in db.execute("SELECT id FROM events ORDER BY t,id")))
            count = mapping.execute("SELECT count(*) FROM nodes").fetchone()[0]
            mapping.execute("ATTACH DATABASE ? AS scratch", (str(workspace / "links.sqlite"),))
            mapping.execute("CREATE TABLE scratch.arcs(a INTEGER NOT NULL, b INTEGER NOT NULL, kind INT NOT NULL)")
            mapping.executemany("""INSERT INTO scratch.arcs VALUES(
                (SELECT ord FROM nodes WHERE id=?),(SELECT ord FROM nodes WHERE id=?),?)""",
                ((a, b, TYPES.index(k)) for a, b, k in db.execute("SELECT src,dst,kind FROM edges")))
            mapping.execute("CREATE INDEX scratch.fwd ON arcs(a,b,kind)")
            mapping.execute("CREATE INDEX scratch.rev ON arcs(b,a,kind)")
            mapping.commit()

            def batches(src, dst):
                for start in range(0, count, batch):
                    stop = min(count, start + batch)
                    cursor = mapping.execute(f"""SELECT {src},{dst},kind FROM scratch.arcs
                        WHERE {src}>=? AND {src}<? ORDER BY {src},{dst},kind""", (start, stop))
                    a, b, tags = [], [], []
                    for x, y, tag in cursor:
                        a.append(x)
                        b.append(y)
                        tags.append(tag)
                    yield stop - start, a, b, tags

            meta["forward"] = write_index(output / "forward.csr", count, batches("a", "b"))
            meta["backward"] = write_index(output / "backward.csr", count, batches("b", "a"), backward=True)
        files = {}
        for path in sorted(output.iterdir()):
            with path.open("rb") as stream:
                files[path.name] = hashlib.file_digest(stream, "sha256").hexdigest()
        meta["sha256"] = files
        (output / "index.json").write_text(json.dumps(meta, sort_keys=True), encoding="utf-8")
        output.rename(dest)
    return meta
