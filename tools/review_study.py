"""Check two partially returned pseudonymous ballots without revealing or modifying any vote."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph import labels, store
from tools.review_labels import VERSION, check, read, digest, agreement


def partial(sheet, keys):
    check(set(sheet)=={"version","reviewer","items"} and sheet["version"]==VERSION)
    who, rows = sheet["reviewer"], sheet["items"]
    check(isinstance(who,str) and (who=="" or store.CASE.fullmatch(who)))
    check(isinstance(rows,list) and len(rows)==len(keys))
    used, decisions, voted = set(), set(), {}
    for item in rows:
        check(set(item)=={"token","evidence","vote","reason"})
        key = item["token"]
        check(key in keys and key not in used)
        used.add(key)
        target = keys[key]
        check(digest(item["evidence"])==target["digest"])
        event = target["event_id"]
        check(event not in decisions)
        decisions.add(event)
        if item["vote"] is not None:
            check(who)
            labels.validate(item["vote"],item["reason"])
            voted[event] = item["vote"]
        else:
            check(isinstance(item["reason"],str) and len(item["reason"])<=300)
    return who.casefold(), decisions, voted


def progress(private, fingerprint, a, b):
    packet = read(private)
    check(digest(packet)==fingerprint and packet["version"]==VERSION)
    first, ids, x = partial(read(a),packet["keys"]["A"])
    second, other, y = partial(read(b),packet["keys"]["B"])
    check(not first or not second or first!=second)
    check(ids==other and len(ids)==packet["count"] and 1<=len(ids)<=500)
    shared = x.keys() & y.keys()
    # Do not offer incremental feedback about label agreement while either sheet
    # is unfinished. Aggregate agreement may be disclosed only after both close.
    done = len(shared)==len(ids)
    return dict(total=len(ids), received_a=len(x), received_b=len(y), both=len(shared),
                pending=len(ids)-len(shared), ready_to_merge=done,
                agreement=agreement(x,y) if done else None)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("private","a","b"):
        p.add_argument("--"+flag,type=Path,required=True)
    p.add_argument("--digest",dest="fingerprint",required=True)
    try:
        print(json.dumps(progress(**vars(p.parse_args())),allow_nan=False))
    except (ValueError, OSError, KeyError, AttributeError, TypeError, OverflowError, RecursionError):
        raise SystemExit("REVIEW_STATUS_UNAVAILABLE") from None
