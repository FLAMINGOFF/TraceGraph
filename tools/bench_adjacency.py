"""Measure complete on-disk compressed DAG topology only, excluding event ingest."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracegraph.analytics_index import Index, walk, write_index

GAPS = np.array([1, 64, 257, 2048], dtype=np.int64)


def batches(n, reverse):
    """Materialize all synthetic edges as explicit source, target and label arrays."""
    for start in range(0, n, 250_000):
        end = min(n, start + 250_000)
        x = np.arange(start, end, dtype=np.int64)
        a, b, c, d = (x - gap if reverse else x for gap in GAPS)
        active = np.column_stack([a % 64 != 63, b % 16 < 8, c % 257 == 0, d % 128 == 13])
        node, tags = np.nonzero(active)
        node += start
        dst = node - GAPS[tags] if reverse else node + GAPS[tags]
        valid = (0 <= dst) & (dst < n)
        yield end - start, node[valid], dst[valid], tags[valid]


class Reference:
    """Derive neighbors from the mathematical workload, without decoding the index."""
    def __init__(self, count, reverse):
        self.count, self.backward = count, reverse

    def neighbors(self, current):
        for distance, relation in ((1, "actor"), (64, "version"), (257, "create"), (2048, "network")):
            src = current - distance if self.backward else current
            end = src + distance
            if 0 <= src and end < self.count:
                if ((relation == "actor" and src // 64 == end // 64) or
                        (relation == "version" and (src & 8) == 0) or
                        (relation == "create" and src % 257 == 0) or
                        (relation == "network" and src % 128 == 13)):
                    yield src if self.backward else end, relation


def peak_mib():
    if os.name == "nt":
        return None
    import resource
    scale = 1024**2 if sys.platform == "darwin" else 1024
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / scale, 2)


def run(n, folder):
    if shutil.disk_usage(folder).free < n * 16:
        raise RuntimeError("Insufficient disk space")
    start = perf_counter()
    paths = [folder / "forward", folder / "backward"]
    stats = [write_index(paths[i], n, batches(n, reverse), backward=reverse)
             for i, reverse in enumerate([False, True])]
    write_seconds = perf_counter() - start
    assert stats[0]["edges"] == stats[1]["edges"]
    seeds = [((i*104729 + 65537) % n, i % 2) for i in range(100)]
    # Spread over the full file while retaining a common mixture of degree classes.
    seeds = [((seed + (i * n // 100)) % n, side) for i, (seed, side) in enumerate(seeds)]
    elapsed, digests, sizes = [], [], []
    truncations = 0
    with ExitStack() as context:
        indices = [context.enter_context(closing(Index(path))) for path in paths]
        refs = [Reference(n, side) for side in (False, True)]

        def query(readers, key, side):
            return walk(readers[side], key, lo=max(0, key-900000), hi=min(n, key+900000))

        expected = [query(refs, *pair) for pair in seeds]
        assert expected == [query(indices, *pair) for pair in seeds]
        for _ in range(3):
            for pair, truth in zip(seeds, expected):
                begin = perf_counter()
                result = query(indices, *pair)
                elapsed.append((perf_counter() - begin) * 1000)
                assert truth == result
                digests.append(sha256(json.dumps(result).encode()).hexdigest())
                sizes.append(len(result[0]))
                truncations += int(result[2])
    elapsed.sort()
    files = []
    for path in paths:
        with path.open("rb") as stream:
            files.append(sha256_file(stream))
    return dict(nodes=n, edges=stats[0]["edges"], bytes=sum(s["bytes"] for s in stats),
                workload_and_index_seconds=round(write_seconds, 3),
                mean_nodes=round(sum(sizes) / len(sizes), 2), truncated=truncations,
                p50_ms=round(elapsed[149], 4), p95_ms=round(elapsed[284], 4),
                timeout_count=sum(ms > 2000 for ms in elapsed), queries=len(elapsed),
                reader_checks=400, peak_rss_mib=peak_mib(), sha256=files,
                verification_hash=sha256("".join(digests).encode()).hexdigest(),
                os=platform.system(), architecture=platform.machine(),
                numpy=np.__version__, python=platform.python_version())


def sha256_file(stream):
    import hashlib
    return hashlib.file_digest(stream, "sha256").hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, choices=[10000, 1000000, 10000000, 100000000], default=10000)
    parser.add_argument("--tmpdir", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(dir=args.tmpdir) as d:
        print(json.dumps(run(args.size, Path(d)), sort_keys=True))
