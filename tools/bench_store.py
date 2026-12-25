"""End-to-end storage benchmark on generated traces only. No network traffic."""
import argparse
import hashlib
import json
import math
import platform
import sys
import subprocess
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph import graph, store  # noqa: E402


def peak_mib():
    try:
        from resource import getrusage, RUSAGE_SELF
    except ImportError:
        return None
    rss = getrusage(RUSAGE_SELF).ru_maxrss
    return round(rss / (2**20 if sys.platform == "darwin" else 1024), 1)


def synthetic(n):
    tick, host = divmod(n, 128)
    sparse = host in (0, 64)
    return dict(id=f"r{n:08}", t=1_700_000_000 + tick, host=f"rare{n}" if sparse else f"h{host}",
                actor=f"p{tick % 3}", pid=100 + tick % 3, object="shared",
                op="replace" if sparse or not tick % 10 else "read")


def roundtrip(folder, seeds, expected, binary=None):
    """Same data, including database open, run persistence, audit and pipe framing."""
    command = [str(binary)] if binary else [sys.executable, "-m", "tracegraph"]
    times = []
    with subprocess.Popen([*command,"ipc","--root",str(folder)], cwd=Path(__file__).resolve().parents[1],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as engine:
        try:
            for rep in range(4):
                for i,seed in enumerate(seeds):
                    t = seed["t"]*1_000_000
                    before = perf_counter()
                    params = dict(case_id="Benchmark", seed=seed["id"], start=t-900_000_000,
                                  end=t+900_000_000, direction="forward" if i%2 else "backward",
                                  max_hops=6,max_events=300,max_edges=600)
                    frame = dict(protocol=1,request_id=rep*100+i,method="trace",params=params)
                    engine.stdin.write(json.dumps(frame).encode()+b"\n")
                    engine.stdin.flush()
                    reply = json.loads(engine.stdout.readline())
                    elapsed = (perf_counter()-before)*1000
                    if rep:
                        times.append(elapsed)
                    assert reply["request_id"]==frame["request_id"] and "result" in reply
                    response = reply["result"]
                    for key in ("snapshot_id","run_id","continuation"):
                        response.pop(key)
                    if hashlib.sha256(store.canonical(response).encode()).digest() != expected[i]:
                        raise ValueError("IPC_DIVERGENCE")
        finally:
            engine.stdin.close()
            engine.wait(timeout=30)
    return dict(samples=len(times),p95_ms=round(sorted(times)[284],3),
                median_ms=round(median(times),3),over_2s=sum(t>2000 for t in times),
                engine="frozen" if binary else "python")


def benchmark(folder, size, parquet, ipc=False, engine=None):
    path = folder / "synthetic.jsonl"
    with path.open("w", encoding="utf-8", newline="\n") as out:
        for n in range(size):
            out.write(json.dumps(synthetic(n), separators=(",", ":")) + "\n")
    before = perf_counter()
    m = store.ingest(folder, "Benchmark", [("replay", path)], build_graph=graph.build_graph,
                     rules=graph.RULESET, parquet=parquet)
    build_s = perf_counter() - before
    counts = m["counts"]
    if counts["events"] != size or counts["rows"] != size:
        raise RuntimeError("unexpected ingest count")
    index = folder / "Benchmark" / "snapshots" / m["snapshot_id"] / "index.sqlite"
    # Fixed strata: 2 sparse hosts, 98 regular hosts, times spanning the full input.
    seeds = [synthetic((i * (size // 128) // 100) * 128 + i) for i in range(100)]
    timing, returned, limits = [], [], Counter()
    with closing(store.open_snapshot(folder, "Benchmark", m["snapshot_id"])) as db:
        def run(index):
            seed = seeds[index]
            t = seed["t"] * 1_000_000
            return graph.trace(db, seed["id"], "forward" if index % 2 else "backward",
                               start=t-900_000_000, end=t+900_000_000,
                               max_hops=6, max_events=300, max_edges=600)

        first = perf_counter()
        run(0)
        first_ms = (perf_counter()-first) * 1000
        reference = []
        for i in range(100):
            projection = run(i)
            reference.append(hashlib.sha256(store.canonical(projection).encode()).digest())
        for _ in range(3):
            for i in range(100):
                before = perf_counter()
                result = run(i)
                timing.append((perf_counter()-before) * 1000)
                if hashlib.sha256(store.canonical(result).encode()).digest() != reference[i]:
                    raise RuntimeError("unstable replay")
                if result["truncated"]:
                    limits[result["reason"]] += 1
                returned.append(len(result["events"]))
        edges = dict(db.execute("SELECT kind,count(*) FROM edges GROUP BY kind"))
    before = perf_counter()
    audit = store.evidence_many(folder, "Benchmark", m["snapshot_id"], [s["id"] for s in seeds[:50]])
    for seed in seeds[:50]:
        e = audit[seed["id"]]
        if not e["verified"] or json.loads(e["raw"]) != seed or e["line_no"] != int(seed["id"][1:])+1:
            raise RuntimeError("evidence mismatch")
    audit_s = perf_counter() - before
    confirmed = None
    if parquet:
        confirmed = store.scan_parquet(folder, "Benchmark") == m["operations"]
        if not confirmed:
            raise RuntimeError("columnar reconciliation mismatch")
    wire = roundtrip(folder, seeds, reference, engine) if ipc else None
    return dict(ipc=wire, python=platform.python_version(), system=platform.system(), machine=platform.machine(),
                input_bytes=path.stat().st_size, sha256=m["sources"][0]["sha256"],
                parser=m["parser"], rules=m["rules"], events=size, edges=edges,
                build_s=round(build_s, 3), index_bytes=index.stat().st_size,
                parquet_bytes=sum(p.stat().st_size for p in index.parent.rglob("*.parquet")),
                duckdb_checked=confirmed, first_query_ms=round(first_ms, 3),
                warm_queries=len(timing), median_ms=round(median(timing), 3),
                p95_ms=round(sorted(timing)[math.ceil(.95*len(timing))-1], 3),
                max_ms=round(max(timing), 3), over_2s=sum(t > 2000 for t in timing),
                truncated=dict(limits), mean_returned=round(sum(returned)/len(returned), 1),
                verified=len(audit), audit_s=round(audit_s, 3), peak_mib=peak_mib())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--size", type=int, default=100_000)
    p.add_argument("--parquet", action="store_true", help="Requires PyArrow and DuckDB")
    p.add_argument("--ipc", action="store_true", help="also verify 300 warm IPC queries")
    p.add_argument("--engine", type=Path, help="packaged engine for --ipc")
    args = p.parse_args()
    if not 128 <= args.size <= 1_000_000:
        p.error("Choose 128 to 1000000 events")
    with tempfile.TemporaryDirectory(prefix="tracegraph-bench-") as tmp:
        print(json.dumps(benchmark(Path(tmp), args.size, args.parquet, args.ipc, args.engine), indent=2))
