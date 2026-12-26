"""Compare private eCAR samples for isolation and report reproducible aggregate checks only."""
from contextlib import closing
from pathlib import Path
import argparse
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph import graph, service, store
from tools.evaluate_optc import _isolation
from tools.profile_models import profile


def measure(root, case_id, snapshot_id):
    meta = store.manifest(root, case_id, snapshot_id)
    params = dict(case_id=case_id, snapshot_id=snapshot_id)
    result = dict(sources=[s["sha256"] for s in meta["sources"]], count=meta["counts"],
                  ops=meta["operations"], errors=meta["errors"])
    result["checked"] = service.dispatch(root, "attest", params)["verified"]
    result["reconciled"] = service.dispatch(root, "reconcile", params)["match"]
    with closing(store.open_snapshot(root, case_id, snapshot_id)) as db:
        result["edges"] = dict(db.execute("SELECT kind,count(*) FROM edges GROUP BY kind"))
        result["hosts"] = db.execute("SELECT count(distinct host) FROM events").fetchone()[0]
        stride = max(1, meta["counts"]["events"] // 100)
        seeds = []
        for n, event in enumerate(db.execute("SELECT id FROM events ORDER BY t,id")):
            if n % stride == 0:
                seeds.append(event[0])
                if len(seeds) == 100:
                    break
        if not seeds:
            raise ValueError("EMPTY_SAMPLE")
        evidence = store.evidence_many(root, case_id, snapshot_id, seeds)
        result["verified"] = sum(x["verified"] for x in evidence.values())
        hashes, sizes, cut = [], [], []
        for i, seed in enumerate(seeds):
            q = dict(seed=seed, direction="forward" if i % 2 else "backward")
            row = graph.trace(db, **q)
            fingerprint = service.digest(row)
            if fingerprint != service.digest(graph.trace(db, **q)):
                raise ValueError("UNSTABLE_REPLAY")
            hashes.append(fingerprint)
            sizes.append(len(row["events"]))
            cut.append(row["truncated"])
        result.update(truncated=sum(cut), queries=len(seeds), mean=sum(sizes) / len(sizes),
                      digest=service.digest(hashes))
    if not result["checked"] or not result["reconciled"] or result["verified"] != len(seeds):
        raise ValueError("CHECK_FAILED")
    result["profile"] = profile(root, case_id, snapshot_id, batches=5)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("cases", nargs="+")
    args = parser.parse_args()
    if len(args.cases) < 2 or len(set(args.cases)) != len(args.cases):
        parser.error("provide two or more distinct eCAR cases")
    samples = [dict(case_id=name, snapshot_id=store.current(args.root, name)) for name in args.cases]
    _isolation(args.root, samples)
    print(json.dumps(dict(isolated=True, samples=[measure(args.root, **s) for s in samples]), indent=2))


if __name__ == "__main__":
    main()
