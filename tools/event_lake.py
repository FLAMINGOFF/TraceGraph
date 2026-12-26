"""Immutable time index over already normalized, trusted local Parquet projections."""
from __future__ import annotations

import argparse
from bisect import bisect_left
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
COLUMNS = ["id", "t", "host", "op", "actor", "object"]


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def index(path):
    with pq.ParquetFile(path) as pf:
        schema = pf.schema_arrow
        if len(schema.names) != len(set(schema.names)):
            raise ValueError("DUPLICATE_FIELD")
        for name in COLUMNS:
            if name not in schema.names or schema.field(name).type != (pa.int64() if name == 't' else pa.string()):
                raise ValueError("INVALID_SCHEMA")
        groups = []
        first = 0
        for i in range(pf.num_row_groups):
            info = pf.metadata.row_group(i)
            if info.num_rows > 1_000_000 or info.total_byte_size > 128*1024*1024:
                raise ValueError("ROW_GROUP_TOO_LARGE")
            if not info.num_rows:
                continue
            chunk = pf.read_row_group(i, columns=["t"], use_threads=False)["t"]
            if chunk.null_count:
                raise ValueError("MISSING_TIME")
            bounds = pc.min_max(chunk).as_py()
            groups.append((bounds['min'], bounds['max'], i, first))
            first += len(chunk)
    return {"groups": groups, "rows": first}


def publish(dest, files):
    dest = Path(dest)
    if (dest.exists() or dest.is_symlink() or not dest.parent.is_dir()
            or dest.resolve().is_relative_to(ROOT)):
        raise ValueError("INVALID_DESTINATION")
    catalog = {}
    with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
        stage = Path(folder) / "index"
        stage.mkdir(mode=0o700)
        for source in files:
            path = Path(source)
            if path.is_symlink() or not path.is_file() or path.suffix != ".parquet":
                raise ValueError("INVALID_SOURCE")
            tmp = stage / "source"
            shutil.copyfile(path, tmp)
            identity = digest(tmp)
            if identity != digest(path):
                raise ValueError("SOURCE_CHANGED")
            if identity in catalog:
                tmp.unlink()
                continue
            catalog[identity] = index(tmp)
            tmp.rename(stage / (identity + ".parquet"))
        if not catalog:
            raise ValueError("EMPTY_INPUT")
        manifest = stage / "catalog.json"
        manifest.write_text(json.dumps({"version": 1, "parts": catalog},
                                       sort_keys=True, separators=(",", ":")), "utf-8")
        checksum = digest(manifest)
        if dest.exists():
            raise ValueError("INVALID_DESTINATION")
        stage.rename(dest)
    return checksum


def open_lake(home, expected):
    home = Path(home)
    manifest = home / "catalog.json"
    if home.is_symlink() or manifest.is_symlink() or not manifest.is_file() or digest(manifest) != expected:
        raise ValueError("INDEX_CHANGED")
    data = json.loads(manifest.read_bytes())
    if data["version"] != 1:
        raise ValueError("INVALID_INDEX")
    return Lake(home, data["parts"])


class Lake:
    def __init__(self, home, parts):
        self.home = home
        self.rows = sum(p['rows'] for p in parts.values())
        self.stats = {}
        groups = []
        for key, detail in parts.items():
            if not isinstance(key, str) or len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
                raise ValueError("INVALID_INDEX")
            path = home / (key+".parquet")
            if path.is_symlink() or not path.is_file() or digest(path) != key:
                raise ValueError("SOURCE_CHANGED")
            self.stats[key] = self.stat(path)
            groups.extend((lo, hi, key, idx, first) for lo, hi, idx, first in detail['groups'])
        self.groups = sorted(groups)
        self.starts = [g[0] for g in self.groups]
        self.ends = []
        for group in self.groups:
            self.ends.append(max(group[1], self.ends[-1] if self.ends else group[1]))

    @staticmethod
    def stat(path):
        info = path.stat()
        return info.st_ino, info.st_size, info.st_mtime_ns

    def query(self, start, end, *, limit=300, host=None):
        if (type(start) is not int or type(end) is not int or not -(2**63) <= start < end < 2**63
                or type(limit) is not int or not 1 <= limit <= 5000):
            raise ValueError("INVALID_QUERY")
        hits = []
        for pos in range(bisect_left(self.ends, start), bisect_left(self.starts, end)):
            lo, hi, key, idx, first = self.groups[pos]
            if hi < start:
                continue
            if len(hits) > limit and lo > hits[limit]["t"]:
                break
            path = self.home / (key+".parquet")
            if path.is_symlink() or self.stat(path) != self.stats[key]:
                raise ValueError("SOURCE_CHANGED")
            with pq.ParquetFile(path) as pf:
                table = pf.read_row_group(idx, columns=COLUMNS, use_threads=False)
            mask = pc.and_(pc.greater_equal(table["t"], start), pc.less(table["t"], end))
            if host is not None:
                mask = pc.and_(mask, pc.equal(table["host"], host))
            indices = pc.indices_nonzero(mask)
            if not len(indices):
                continue
            selected = table.take(indices).append_column("offset", indices)
            order = pc.sort_indices(selected, sort_keys=[("t", "ascending"), ("offset","ascending")])
            for row in selected.take(order[:limit+1]).to_pylist():
                row.update(source=key, row_number=first + row.pop("offset") + 1)
                hits.append(row)
            hits.sort(key=lambda r: (r["t"],r["source"],r["row_number"]))
            del hits[limit+1:]
        return {"events": hits[:limit], "truncated": len(hits)>limit}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    build = actions.add_parser("build")
    build.add_argument("destination", type=Path)
    build.add_argument("files", type=Path, nargs='+')
    query = actions.add_parser("query")
    query.add_argument("destination", type=Path)
    query.add_argument("--digest", required=True)
    query.add_argument("--start", type=int, required=True)
    query.add_argument("--end", type=int, required=True)
    query.add_argument("--limit", type=int, default=300)
    query.add_argument("--host")
    args = parser.parse_args()
    if args.action == "build":
        print(publish(args.destination, args.files))
    else:
        db = open_lake(args.destination, args.digest)
        print(json.dumps(db.query(args.start, args.end, limit=args.limit, host=args.host)))
