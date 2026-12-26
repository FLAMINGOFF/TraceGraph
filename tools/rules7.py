"""CI regression over two offline Sigma revisions and a bounded hand-labelled projection."""
from argparse import ArgumentParser
import json
from pathlib import Path

from tracegraph import analytics_sigma, lab7, store


def read(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size>limit:
        raise ValueError("INVALID_FILE")
    return path.read_text(encoding="utf-8")


def evaluate(before, after, samples):
    if not isinstance(samples,list) or not 1<=len(samples)<=10000:
        raise ValueError("INVALID_SAMPLES")
    rows, truth = [], {}
    for item in samples:
        if (not isinstance(item,dict) or set(item)!={"row","expected"} or not isinstance(item["row"],dict)
                or item["expected"] is not None and type(item["expected"]) is not bool):
            raise ValueError("INVALID_SAMPLES")
        row = item["row"]
        if (not isinstance(row.get("meta",{}),dict) or
                not all(k in row for k in analytics_sigma.COLUMNS) or
                not isinstance(row.get("id"),str) or not row["id"] or row["id"] in truth or
                not isinstance(row["op"],str) or not isinstance(row["kind"],str)):
            raise ValueError("INVALID_SAMPLES")
        truth[row["id"]] = item["expected"]
        rows.append(dict(row, meta=json.dumps(row.get("meta",{}),allow_nan=False)))
    line = {row["id"]:i+1 for i,row in enumerate(rows)}
    result = lab7.compare(rows, truth, before, after)
    for item in result["corrections"].values():
        item["sample_numbers"]=[line[key] for key in item.pop("ids")]
    return dict(result, baseline_digest=store._digest(before.encode()),
                candidate_digest=store._digest(after.encode()))


def main():
    p = ArgumentParser(description=__doc__)
    for name in ("before","after","samples"):
        p.add_argument(name,type=Path)
    p.add_argument("--strict",action="store_true",help="also fail on inherited errors")
    args = p.parse_args()
    try:
        report = evaluate(read(args.before,262144),read(args.after,262144),
                          json.loads(read(args.samples,8*1024*1024),object_pairs_hook=store._strict_object))
    except (ValueError, OSError, TypeError, KeyError, RecursionError):
        p.error("Invalid local comparison inputs")
    print(json.dumps(report,allow_nan=False,indent=2))
    if report["state"]!="no_new_errors" or args.strict and report["errors"]:
        raise SystemExit(1)


if __name__=="__main__":
    main()
