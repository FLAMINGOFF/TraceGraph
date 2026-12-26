"""Time cold/warm protected searches on an isolated copy of an existing authorized plaintext case."""
from argparse import ArgumentParser
from contextlib import closing
import json
import math
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph import service, store


def benchmark(root, case, runs, parent):
    base = store._case(root, case)
    if any(p.is_symlink() for p in base.rglob("*")) or parent.resolve().is_relative_to(base.resolve()):
        raise ValueError("INVALID_CASE")
    snapshot = store.current(root, case)
    with tempfile.TemporaryDirectory(dir=parent) as folder:
        dest = Path(folder)
        shutil.copytree(base, dest / case)
        def call(method, **kw):
            return service.dispatch(dest, method, dict(case_id=case, **kw))
        def size():
            return sum(f.stat().st_size for f in dest.rglob("*") if f.is_file())
        with closing(store.open_snapshot(dest, case, snapshot)) as db:
            key = db.execute("SELECT id FROM events ORDER BY t DESC,id DESC LIMIT 1").fetchone()[0]
            other_keys = [r[0] for r in db.execute("SELECT id FROM events ORDER BY t,id LIMIT ?",(runs,))]
        count = call("manifest")["counts"]["events"]
        kinds = {"first": dict(limit=1), "page": dict(limit=100),
                 "deep": dict(limit=100, offset=count // 2), "identifier": dict(text=key, limit=10),
                 "substring":dict(text=key[-8:], limit=10)}
        expected = {k: call("search", **params) for k, params in kinds.items()}
        auth = dict(user="Bench", password=secrets.token_urlsafe(32))
        result = dict(events=count, plain_bytes=size())
        start = time.perf_counter()
        call("protect", confirm=case, **auth)
        result.update(protect_s=round(time.perf_counter()-start,3), protected_bytes=size())
        start = time.perf_counter()
        call("unlock", **auth)
        result["unlock_s"] = round(time.perf_counter()-start,3)
        for k, params in kinds.items():
            ms = []
            for i in range(runs + 1):
                start = time.perf_counter()
                response = call("search", **params)
                ms.append((time.perf_counter()-start)*1000)
                if response != expected[k]:
                    raise ValueError("SEARCH_RESULT_CHANGED")
            warm = sorted(ms[1:])
            result[k] = dict(first_ms=round(ms[0],3), warm=runs,
                             p50_ms=round(warm[math.ceil(runs*.5)-1],3),
                             p95_ms=round(warm[math.ceil(runs*.95)-1],3))
        varied = []
        for event in other_keys:
            needle = event[-8:]
            started = time.perf_counter()
            hit = call("search",text=needle,limit=100)
            varied.append((time.perf_counter()-started)*1000)
            if not any(e["id"] == event for e in hit["events"]) and hit["total"] <= 100:
                raise ValueError("SEARCH_MISSING")
        timings = sorted(varied)
        result["varied"] = dict(n=len(varied),p50_ms=round(timings[math.ceil(len(varied)*.5)-1],3),
                                p95_ms=round(timings[math.ceil(len(varied)*.95)-1],3))
        if (call("manifest")["snapshot_id"] != snapshot or not call("attest")["verified"]):
            raise ValueError("VERIFY_FAILED")
        call("lock")
        return result


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--runs", type=int, default=30)
    args = parser.parse_args()
    if not 1 <= args.runs <= 1_000:
        parser.error("1..1000 repetitions")
    print(json.dumps(benchmark(args.root, args.case, args.runs, args.scratch), indent=2))
