"""Local shift metrics and manually dispatched, independently approved service tickets."""
from __future__ import annotations
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
import json
import re
import time


def summarize(alerts, states, now):
    # Grouping only changes the queue view. Independent approvals never propagate across a group.
    parent={a['id']:a['id'] for a in alerts}
    def key(k):
        while k!=parent[k]:
            parent[k]=parent[parent[k]]
            k=parent[k]
        return k
    events={}
    for a in alerts:
        for eid in a["event_ids"]:
            a1,a2=key(a['id']),key(events.setdefault(eid,a['id']))
            parent[max(a1,a2)]=min(a1,a2)
    groups=defaultdict(list)
    acknowledged=[]
    resolved=[]
    techniques=Counter()
    overdue=0
    for a in alerts:
        aid=a['id']
        state=states.get(aid,{})
        groups[key(aid)].append(aid)
        start=state.get('created')
        ack=state.get('assigned')
        close=state.get('closed')
        deadline=state.get('due')
        active=a['status']!='closed'
        if start and ack and ack>=start:
            acknowledged.append(ack-start)
        if start and close and close>=start:
            resolved.append(close-start)
        a['case_ref']=key(aid)
        a['overdue']=bool(active and deadline and now>deadline)
        a['due']=deadline
        overdue+=int(a['overdue'])
        techniques.update(a['techniques'])
    return dict(groups=len(groups),overdue=overdue,
                open=sum(a['status']!='closed' for a in alerts),
                unassigned=sum(a['status']=='open' for a in alerts),
                techniques=sorted(techniques),matrix=dict(techniques),
                mtta_s=round(mean(acknowledged),2) if acknowledged else None,
                mttr_s=round(mean(resolved),2) if resolved else None,
                acknowledged=len(acknowledged),resolved=len(resolved),
                cases=[dict(id=k,alerts=v) for k,v in sorted(groups.items())],
                limited=any(a["count"]>len(a["event_ids"]) for a in alerts),
                handover=[a['id'] for a in sorted(alerts,key=lambda x:(not x['overdue'],-x['confidence'],x['id']))
                          if a['status']!='closed'][:64])


def new_item(confidence,now):
    return dict(status="open",assignee="",created=now,due=now+(900 if confidence>=80 else 14400))


def rule_version(folder,src,rows):
    """Evaluate a candidate against a saved labeled projection first. Never run user code."""
    from . import analytics_sigma, proof, store
    rules=analytics_sigma.compile_rules(src)
    if not rows or len(rows)>10000:
        raise ValueError("INVALID_SAMPLES")
    score=Counter(tp=0,fp=0,tn=0,fn=0)
    for item in rows:
        if type(item["expected"]) is not bool:
            raise ValueError("INVALID_LABEL")
        row=dict(item["row"])
        row["meta"]=json.dumps(row.get("meta",{}))
        pred=bool(list(analytics_sigma.findings(row,rules)))
        score[("t" if pred==item["expected"] else "f")+("p" if pred else "n")]+=1
    version=store._digest(src.encode())
    output=folder/(version+".yaml")
    if folder.is_symlink() or not folder.is_dir() or output.is_symlink():
        raise ValueError("INVALID_REGISTRY")
    if output.exists():
        if proof.digest(output)!=version:
            raise ValueError("VERSION_CONFLICT")
    else:
        with output.open("xb") as writer:
            writer.write(src.encode())
    return dict(version=version,counts=dict(score),passed=not score['fp'] and not score['fn'])


def send(settings,target,aid,preview,*,client=None):
    """A separately invoked mTLS integration. Only the locally generated stub can be sent."""
    from http.client import HTTPSConnection
    import ssl
    from .operations import require
    from .adapters import canonical
    require(target in ('jira','servicenow') and re.fullmatch('[a-f0-9]{32}',aid))
    require(settings["target"]==target and re.fullmatch(r'[a-zA-Z0-9.-]{1,253}',settings['host']))
    title='TraceGraph review '+aid
    if target=='jira':
        project=settings["project"]
        require(re.fullmatch('[A-Z][A-Z0-9_]{1,31}',project))
        body=dict(fields=dict(summary=title,issuetype=dict(name='Task')))
        require(preview==body)
        body["fields"]["project"]=dict(key=project)
        path="/rest/api/3/issue"
    else:
        body=dict(short_description=title,correlation_id=aid)
        require(preview==body)
        path="/api/now/table/incident"
    if client is None:
        ctx=ssl.create_default_context(cafile=settings["ca"])
        ctx.load_cert_chain(settings["cert"],settings["key"])
        client=HTTPSConnection(settings["host"],443,context=ctx,timeout=15)
    try:
        client.request("POST",path,canonical(body).encode(),{"Content-Type":"application/json","Idempotency-Key":aid})
        res=client.getresponse()
        require(res.status in (200,201) and len(res.read(65537))<=65536,"REMOTE_UNCONFIRMED")
        return dict(status=res.status,correlation=aid)
    finally:
        client.close()


def main():
    import argparse,getpass
    from . import service,locker,store
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    r=sub.add_parser("test-rule")
    for name in ("folder","rules","tests"):
        r.add_argument(name,type=Path)
    t=sub.add_parser("dispatch")
    for name in ("root","config","ledger"):
        t.add_argument("--"+name,type=Path,required=True)
    for name in ("case","run","alert","user","confirm"):
        t.add_argument("--"+name,required=True)
    t.add_argument("--feed",type=Path)
    t.add_argument("--source",default="auto")
    args=parser.parse_args()
    def read(p,cap):
        if p.is_symlink() or not p.is_file() or p.stat().st_size>cap:
            raise ValueError("INVALID_FILE")
        return p.read_text('utf-8')
    if args.command=="test-rule":
        print(json.dumps(rule_version(args.folder,read(args.rules,524288),json.loads(read(args.tests,8388608)))))
        return
    if not (args.alert==args.confirm and re.fullmatch('[a-f0-9]{32}',args.alert)
            and locker.exists(args.root,args.case) and args.ledger.is_dir() and not args.ledger.is_symlink()):
        raise ValueError("INDEPENDENT_APPROVAL_REQUIRED")
    cfg=json.loads(read(args.config,8192),object_pairs_hook=store._strict_object)
    target=cfg["target"]
    if target not in ("jira","servicenow"):
        raise ValueError("INVALID_TARGET")
    data=dict(case_id=args.case,source=args.source,run_id=args.run,masked=True,
              action="ticket",alert_id=args.alert,target=target,
              feed=read(args.feed,524288) if args.feed else "")
    try:
        service.dispatch(args.root,"unlock",dict(case_id=args.case,user=args.user,password=getpass.getpass()))
        result=service.dispatch(args.root,"operations",data)
    finally:
        service.dispatch(args.root,"lock",dict(case_id=args.case))
    if not result.get("independent"):
        raise ValueError("INDEPENDENT_APPROVAL_REQUIRED")
    # Reserve before the call. A timeout requires manual reconciliation, never automatic replay.
    marker=args.ledger/(target+"-"+args.alert+".json")
    import os
    with marker.open("x") as out:
        json.dump(dict(alert=args.alert,reserved=int(time.time())),out)
        out.flush()
        os.fsync(out.fileno())
    reply=send(cfg,target,args.alert,result["ticket"])
    with marker.with_suffix('.confirmed').open('x') as out:
        json.dump(reply,out)
    print(json.dumps(reply))


if __name__=="__main__":
    main()
