"""Incremental pinned materialized views, tier migration and CPU / accelerator comparison."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tracegraph import tiers7
from tools.gpu import frontier


def main():
    p=argparse.ArgumentParser(description=__doc__)
    actions=p.add_subparsers(dest="action", required=True)
    build=actions.add_parser("build")
    build.add_argument("folder",type=Path)
    build.add_argument("--root",type=Path,required=True)
    build.add_argument("--case",required=True)
    build.add_argument("--sid")
    build.add_argument("--parent")
    build.add_argument("--width",type=int,default=3600_000_000)
    for name in ("summary","tier","frontier"):
        task=actions.add_parser(name)
        task.add_argument("folder",type=Path)
        task.add_argument("--pin",required=True)
        if name=="tier":
            task.add_argument("--cutoff",type=int,required=True)
            continue
        for option in ("--start","--end"):
            task.add_argument(option,type=int,required=name=="frontier")
        if name=="summary":
            task.add_argument("--verify",action="store_true")
        else:
            task.add_argument("--seed",type=int,required=True,help="Ordinal in selected window ordered by t,id")
            task.add_argument("--hops",type=int,default=6)
            task.add_argument("--backend",choices=["cpu","cuda","metal"],default="cpu")
            task.add_argument("--backward",action="store_true")
            task.add_argument("--include-candidates",action="store_true")
    args=vars(p.parse_args())
    name=args.pop("action")
    if name=="frontier":
        seed,hops,backend=args.pop("seed"),args.pop("hops"),args.pop("backend")
        args["strict"]=not args.pop("include_candidates")
        off,targets=tiers7.topology(**args)
        out=frontier.compare(backend,off,targets,seed,hops)
        out.update(strict=args["strict"],backward=args["backward"],pin=args["pin"])
    else:
        out={"build":tiers7.build,"summary":tiers7.summary,"tier":tiers7.tier}[name](**args)
    print(json.dumps(out,sort_keys=True))


if __name__=="__main__":
    main()
