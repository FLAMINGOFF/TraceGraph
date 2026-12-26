"""Measure local durable enqueue and one complete publication, using only synthetic replay events."""
from contextlib import closing
import argparse
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph import store, stream


def observe(location, count, batch, spacing):
    def message(i):
        row = dict(id=f"E{i}", t=spacing*(i+1), host=f"H{i%16}", actor=f"A{i%256}",
                   pid=1000+i%256, object=f"F{i//2}", op="read" if i%2 else "replace")
        return i%4, i//4, json.dumps(row, separators=(",", ":")).encode()

    rows = [message(i) for i in range(count)]
    with tempfile.TemporaryDirectory(dir=location) as home:
        root = Path(home)/"cases"
        root.mkdir(mode=0o700)
        with closing(stream.Window(Path(home)/"queue", "fixture", "Trial", "replay")) as q:
            start = perf_counter()
            for i in range(0, count, batch):
                part = rows[i:i+batch]
                if q.push(part)["added"] != len(part):
                    raise RuntimeError("INCOMPLETE_BATCH")
            queued = perf_counter()
            result = q.publish(root, drain=True)
            end = perf_counter()
        with closing(store.open_snapshot(root, "Trial", result["snapshot_id"])) as db:
            if result["published"] != count or db.execute("SELECT count(*) FROM events").fetchone()[0] != count:
                raise RuntimeError("INCOMPLETE_PUBLISH")
        with closing(stream.Window(Path(home)/"queue", "fixture", "Trial", "replay")) as q:
            if q.push(rows[:batch])["duplicates"] != min(count, batch) or q.status()["pending"]:
                raise RuntimeError("DUPLICATE_ON_RESTART")
        return dict(enqueue_s=round(queued-start, 6), publish_s=round(end-queued, 6),
                    enqueue_eps=round(count/(queued-start)), end_to_end_eps=round(count/(end-start)))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--count", type=int, default=10000)
    p.add_argument("--batch", type=int, default=2500)
    p.add_argument("--spacing", type=int, choices=[1, 1000], default=1, help="Synthetic seconds between observations")
    p.add_argument("--runs", type=int, default=5)
    p.add_argument("--scratch", type=Path, default=None)
    args = p.parse_args()
    if not (1 <= args.count <= 20000 and 1 <= args.batch <= 5000 and 1 <= args.runs <= 20):
        p.error("count 1..20000, batch 1..5000, runs 1..20")
    runs = [observe(args.scratch, args.count, args.batch, args.spacing) for _ in range(args.runs)]
    print(json.dumps(dict(source="synthetic replay", broker=False, count=args.count, batch=args.batch, spacing_s=args.spacing,
                          runs=runs, medians={k: median(r[k] for r in runs) for k in runs[0]}), indent=2))


if __name__ == "__main__":
    main()
