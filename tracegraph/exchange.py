"""Optional local export converters and a bounded TAXII 2.1 read-only mirror."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import ssl
import time
import urllib.request
from urllib.parse import urlsplit, urlencode
import tempfile
import os
from . import operations, service, store
from .adapters import canonical

ACCEPT="application/taxii+json;version=2.1"


class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def mirror(url, archive, ca=None, cert=None, key=None, *, transport=None):
    """Use only a locally configured collection objects endpoint. No case data is sent."""
    parsed=urlsplit(url)
    operations.require(parsed.scheme=="https" and parsed.hostname and parsed.username is None
        and not parsed.query and not parsed.fragment and parsed.path.endswith("/objects/"))
    if transport is None:
        ctx=ssl.create_default_context(cafile=ca)
        if cert:
            ctx.load_cert_chain(cert,key)
        transport=urllib.request.build_opener(urllib.request.ProxyHandler({}),Direct(),
                         urllib.request.HTTPSHandler(context=ctx)).open
    output=Path(archive)
    operations.require(output.is_dir() and not output.is_symlink())
    items=[]
    seen=set()
    cursor=None
    for _ in range(8):
        uri=url+"?"+urlencode({"limit":200,**({"next":cursor} if cursor else {})})
        request=urllib.request.Request(uri,headers={"Accept":ACCEPT},method="GET")
        with transport(request,timeout=10) as response:
            operations.require(response.status==200)
            raw=response.read(524289)
        operations.require(len(raw)<=524288)
        page=json.loads(raw,object_pairs_hook=store._strict_object)
        operations.require(isinstance(page["objects"],list))
        items.extend(page["objects"])
        operations.require(len(items)<=1600)
        if not page.get("more"):
            break
        cursor=operations.clean(page.get("next"),512)
        operations.require(cursor not in seen)
        seen.add(cursor)
    else:
        raise ValueError("FEED_LIMIT")
    body=dict(objects=items)
    operations.parse(body,"stix")
    content=canonical(body)
    operations.require(len(content.encode())<=524288)
    receipt=service.digest(body)
    path=output/(receipt+".json")
    if path.exists():
        operations.require(not path.is_symlink() and store._file_hash(path)==receipt)
    else:
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            p=Path(tmp)/"page"
            p.write_bytes(content.encode())
            os.link(p,path)
    return dict(objects=len(items),receipt=receipt)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    taxii=sub.add_parser("taxii")
    taxii.add_argument("endpoint")
    taxii.add_argument("folder",type=Path)
    for field in ("ca","cert","key"):
        taxii.add_argument("--"+field)
    taxii.add_argument("--interval",type=int,default=3600)
    taxii.add_argument("--polls",type=int,default=1)
    convert=sub.add_parser("stix")
    convert.add_argument("src",type=Path)
    convert.add_argument("dest",type=Path)
    bulk=sub.add_parser("rematch")
    bulk.add_argument("root",type=Path)
    bulk.add_argument("case")
    bulk.add_argument("feed",type=Path)
    bulk.add_argument("--source",default="auto")
    args=p.parse_args()
    if args.command=="taxii":
        operations.require(60<=args.interval<=86400 and 1<=args.polls<=10000)
        for n in range(args.polls):
            if n:
                time.sleep(args.interval)
            print(json.dumps(mirror(args.endpoint,args.folder,args.ca,args.cert,args.key)),flush=True)
        return
    path=args.src if args.command=="stix" else args.feed
    operations.require(path.is_file() and not path.is_symlink() and path.stat().st_size<=524288)
    raw=path.read_text("utf-8")
    if args.command=="stix":
        out=operations.stix(operations.parse(json.loads(raw,object_pairs_hook=store._strict_object),"auto"))
        with args.dest.open("x",encoding="utf-8") as f:
            f.write(canonical(out))
        return
    history=service.dispatch(args.root,"snapshots",dict(case_id=args.case))
    operations.require(len(history["runs"])<=1024)
    for run in history["runs"]:
        result=service.dispatch(args.root,"operations",dict(case_id=args.case,snapshot_id=run["snapshot_id"],
                                run_id=run["run_id"],feed=raw,masked=True,source=args.source))
        print(canonical(dict(run_id=run["run_id"],alerts=len(result["alerts"]),totals=result["totals"])))


if __name__=="__main__":
    main()
