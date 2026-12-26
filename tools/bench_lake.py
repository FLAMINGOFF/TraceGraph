"""Measure persisted columnar event lookup. This is not a causal graph benchmark."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
from statistics import median
import sys
import tempfile
from time import perf_counter

START = 1_735_000_000_000_000
INTERVAL_US = 1_000


def generate(root, count):
    """Create real compressed source files with six named fields in timestamp order."""
    import duckdb
    generated = []
    with duckdb.connect() as con:
        con.execute("SET threads = 2")
        con.execute("SET memory_limit = '256MB'")
        for low in range(0, count, 1_000_000):
            target = root / f"block-{low:09}.parquet"
            high = min(count, low + 1_000_000)
            con.execute(f"""
                COPY (SELECT {START}+i*{INTERVAL_US} AS t, 'e'||i AS id,
                         'h'||(i%128) AS host, CASE WHEN i%100<10 THEN 'replace' ELSE 'read' END AS op,
                         'p'||(i%1024) AS actor, 'o'||(i%10000) AS "object"
                      FROM range({low}, {high}) AS events(i))
                TO ? (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 32768)
                """, [str(target)])
            generated.append(target)
    return generated


def expected(point):
    return [[f"e{i}", START + i * INTERVAL_US, f"h{i%128}", "replace" if i%100 < 10 else "read",
             f"p{i%1024}", f"o{i%10000}"] for i in range(point, point + 64)]


def bench(home, count):
    import duckdb
    import pyarrow
    start = perf_counter()
    files = generate(home, count)
    generated = perf_counter() - start
    from event_lake import publish, open_lake
    dest = home/"index"
    start = perf_counter()
    digest = publish(dest, files)
    built = perf_counter() - start
    start = perf_counter()
    db = open_lake(dest, digest)
    opened = perf_counter() - start
    assert db.rows == count
    points = [i * (count - 64) // 99 for i in range(100)]
    checks = hashlib.sha256()
    timings = []
    for rep in range(4):
        for point in points:
            lo = START + point * INTERVAL_US
            start = perf_counter()
            reply = db.query(lo, lo + INTERVAL_US * 64, limit=64)
            elapsed = (perf_counter() - start)*1000
            if rep:
                timings.append(elapsed)
            assert not reply["truncated"]
            actual = [[event[k] for k in ("id", "t", "host", "op", "actor", "object")]
                      for event in reply["events"]]
            assert expected(point) == actual
            checks.update(json.dumps(actual).encode())
    try:
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak = round(rss / (1048576 if sys.platform == "darwin" else 1024), 1)
    except ImportError:
        peak = None
    return dict(os=platform.system(), machine=platform.machine(), python=platform.python_version(),
                arrow=pyarrow.__version__, duckdb=duckdb.__version__, events=count, files=len(files),
                generation_s=round(generated, 3), publish_s=round(built, 3), checked_open_s=round(opened, 3),
                storage_bytes=sum(p.stat().st_size for p in dest.iterdir()), index_digest=digest,
                peak_rss_mib=peak, queries=len(timings), truncated=0,
                median_ms=round(median(timings), 3), p95_ms=round(sorted(timings)[284], 3),
                max_ms=round(max(timings), 3), over_2s=sum(x>2000 for x in timings),
                checks=400, output_digest=checks.hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=100_000)
    n = parser.parse_args().size
    if not __debug__ or not 128 <= n <= 100_000_000:
        parser.error("Use Python without -O and a size from 128 to 100000000.")
    with tempfile.TemporaryDirectory() as tmp:
        if shutil.disk_usage(tmp).free < n*12 + 100_000_000:
            raise SystemExit("Not enough free space in the temporary directory.")
        print(json.dumps(bench(Path(tmp), n), indent=2))
