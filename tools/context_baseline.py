"""Independent prior-period eCAR frequency ranking. No labels or synthetic thresholds."""
import argparse
from collections import Counter
from contextlib import closing
import gzip
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tracegraph import adapters, store, cases


def reference(source, tmp, cutoff=None):
    """Bound memory with a disk sort. Retain only de-identified group counts for fitting."""
    if source.is_symlink() or not source.is_file():
        raise ValueError("INVALID_SOURCE")
    with closing(sqlite3.connect(tmp/"prior.sqlite")) as db, db:
        db.execute("PRAGMA temp_store=FILE")
        db.execute("CREATE TABLE prior(t INT,host TEXT,actor TEXT,op TEXT,obj TEXT,action TEXT,id TEXT PRIMARY KEY)")
        hosts=set()
        length=0
        excluded=0
        with gzip.open(source,"rb") as f:
            while line:=f.readline(store.LINE_LIMIT+1):
                length+=len(line)
                if len(line)>store.LINE_LIMIT or length>store.MAX_BYTES:
                    raise ValueError("SOURCE_LIMIT")
                event=adapters.normalize(json.loads(line,object_pairs_hook=store._strict_object),"ecar","")
                if cutoff is not None and event[1]>=cutoff:
                    excluded+=1
                    continue
                meta=json.loads(event[-1])
                hosts.add(event[4])
                db.execute("INSERT INTO prior VALUES(?,?,?,?,?,?,?)",
                           (event[1],event[4],event[5],event[8],meta.get("object_type"),meta.get("action"),event[0]))
        rows=db.execute("SELECT t,host,actor,op,obj,action FROM prior ORDER BY host,actor,t,id")
        counts=Counter(key for key in features(rows) if key)
        return counts,hosts,excluded,db.execute("SELECT count(*),max(t) FROM prior").fetchone()


def features(rows):
    """Ignore unknown operations. Resolve same-tick ties without ordering them."""
    prev=None
    for t,host,actor,op,obj,action in rows:
        gap="start"
        if actor and prev and prev[0]==(host,actor):
            delta=t-prev[1]
            gap="tie" if delta==0 else "burst" if delta<=1000000 else "near" if delta<=60000000 else "later"
        prev=(host,actor),t
        if op=="other" or not obj or not action:
            yield None
        else:
            yield op,obj,action,gap


def evaluate(source,root,case,scratch,trim_prior=False):
    cases.verify(root,case,lambda:False)
    sid=store.current(root,case)
    fingerprint=store._file_hash(source)
    with closing(store.open_snapshot(root,case,sid)) as db:
        cutoff=db.execute("SELECT min(t) FROM events").fetchone()[0] if trim_prior else None
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        counts,hosts,excluded,(n,end)=reference(source,Path(tmp),cutoff)
    if store._file_hash(source)!=fingerprint or n<1000 or not counts:
        raise ValueError("INVALID_REFERENCE")
    total=sum(counts.values())
    with closing(store.open_snapshot(root,case,sid)) as db:
        if db.execute("SELECT count(*) FROM events WHERE kind!='ecar'").fetchone()[0]:
            raise ValueError("EXPECTED_ECAR")
        if any(h in hosts for h, in db.execute("SELECT DISTINCT host FROM events")):
            raise ValueError("HOST_OVERLAP")
        start,size=db.execute("SELECT min(t),count(*) FROM events").fetchone()
        if not size or start<=end:
            raise ValueError("TIME_OVERLAP")
        rows=db.execute("""SELECT t,host,actor,op,json_extract(meta,'$.object_type'),
                           json_extract(meta,'$.action') FROM events ORDER BY host,actor,t,id""")
        observed=Counter(features(rows))
    unknown=observed.pop(None,0)
    prior={k:v/total for k,v in counts.items()}
    scored=sum(observed.values())
    if not scored:
        raise ValueError("NO_REFERENCE_SUPPORT")
    trial={k:v/scored for k,v in observed.items()}
    mixture={k:(prior.get(k,0)+trial.get(k,0))/2 for k in prior.keys()|trial.keys()}
    drift=sum(v*math.log2(v/mixture[k]) for dist in (trial,prior) for k,v in dist.items())/2
    unseen=sum(v for key,v in observed.items() if key not in counts)
    # A frozen additive-smoothed frequency model. Unseen contexts get one shared escape mass.
    scores=sorted((round(-math.log2((counts[k]+1)/(total+len(counts)+1)),6),v)
                  for k,v in observed.items())
    def percentile(p):
        sofar=0
        for score,freq in scores:
            sofar+=freq
            if sofar>=p*scored:
                return score
    return dict(reference_sha256=fingerprint,prior_rows=n,excluded_overlap=excluded,fit=total,test_rows=size,scored=scored,
                unknown=unknown,unseen_context=unseen,coverage=round(scored/size,6),
                js_bits=round(drift,6),median_bits=percentile(.5),p95_bits=percentile(.95),
                method="previous-day frequency, disjoint hosts, no classification",f1=None)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prior",type=Path,required=True)
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--case",required=True)
    p.add_argument("--scratch",type=Path,required=True)
    p.add_argument("--trim-prior",action="store_true",help="Discard reference rows at or after the earliest test timestamp before fitting")
    a=p.parse_args()
    print(json.dumps(evaluate(a.prior,a.root,a.case,a.scratch,a.trim_prior),indent=2))
