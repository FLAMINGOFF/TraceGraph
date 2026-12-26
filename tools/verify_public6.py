"""Pinned public system log slices, independent anomaly baseline. Never stores record identifiers."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
import re

SOURCES = [
  {
    "repo": "logpai/loghub",
    "revision": "dd61d0952749ee7963bde24220d1be5ede023033",
    "path": "BGL/BGL_2k.log_structured.csv",
    "size": 425129,
    "sha": "8ed3a917564276091890ba6f323e5284b09f0227"
  },
  {
    "repo": "logpai/loglizer",
    "revision": "ac67f9727acb660687a77b9c8042553aaa185cd3",
    "path": "data/HDFS/HDFS_100k.log_structured.csv",
    "size": 20787271,
    "sha": "d5e3ca135bdbd48dd45338ceaeee22e64dced2ef"
  },
  {
    "repo": "logpai/loglizer",
    "revision": "ac67f9727acb660687a77b9c8042553aaa185cd3",
    "path": "data/HDFS/anomaly_label.csv",
    "size": 18062492,
    "sha": "9a2f9e8241854967659381b3d78545b6aaab4fd4"
  }
]


def read(root, spec):
    file = root/Path(spec["path"]).name
    if file.is_symlink() or file.stat().st_size != spec["size"]:
        raise ValueError("invalid source size")
    data = file.read_bytes()
    if hashlib.sha1(f"blob {len(data)}\0".encode()+data).hexdigest()!=spec["sha"]:
        raise ValueError("source differs from pinned Git blob")
    import io
    yield from csv.DictReader(io.StringIO(data.decode("utf-8-sig")))


def load(root):
    bgl = [(row["Node"],row["Label"]!="-",[row["EventId"]]) for row in read(root,SOURCES[0])]
    grouped = defaultdict(list)
    dropped = 0
    for row in read(root,SOURCES[1]):
        ids = set(re.findall(r"blk_-?\d+",row["Content"]))
        if len(ids)==1:
            grouped[ids.pop()].append(row["EventId"])
        else:
            dropped += 1
    labels = {}
    for row in read(root,SOURCES[2]):
        key = row["BlockId"]
        if key in grouped:
            if key in labels or row["Label"] not in ("Anomaly","Normal"):
                raise ValueError("bad label")
            labels[key]=row["Label"]=="Anomaly"
    hdfs = [(k,labels[k],v) for k,v in grouped.items() if k in labels]
    return dict(bgl=bgl,hdfs=hdfs),dict(excluded_hdfs_rows=dropped,unlabelled_hdfs_blocks=len(grouped)-len(hdfs))


def features(seq):
    return Counter(["n"+str(len(seq).bit_length())]+["e"+x for x in seq]+
                   ["b"+x+":"+y for x,y in zip(seq,seq[1:])])


def rates(predictions,threshold):
    tp=fp=fn=tn=0
    for expected,score in predictions:
        if score>=threshold:
            tp+=expected
            fp+=not expected
        else:
            fn+=expected
            tn+=not expected
    def ratio(x,y):
        return round(x/y,6) if y else None
    return dict(tp=tp,tn=tn,fp=fp,fn=fn,precision=ratio(tp,tp+fp),recall=ratio(tp,tp+fn),
                f1=ratio(2*tp,2*tp+fp+fn),fpr=ratio(fp,tn+fp),
                mcc=ratio(tp*tn-fp*fn,math.sqrt((tp+fp)*(tp+fn)*(tn+fp)*(tn+fn))))


def study(rows,seed):
    groups=[set(),set(),set()]
    splits=[[],[],[]]
    for group,label,seq in rows:
        bucket=int(hashlib.sha256(f"{seed}/{group}".encode()).hexdigest(),16)%10
        i=0 if bucket<6 else 1 if bucket<8 else 2
        groups[i].add(group)
        splits[i].append((label,features(seq)))
    if len(set.union(*groups))!=sum(map(len,groups)):
        raise ValueError("group leak")
    train,calibration,holdout=splits
    classes=Counter(y for y,_ in train)
    if len(classes)<2 or len({y for y,_ in calibration})<2:
        return dict(seed=seed,reason="insufficient classes")
    counts=[Counter(),Counter()]
    for label,bag in train:
        counts[label].update(bag)
    vocab=counts[0].keys()|counts[1].keys()
    den=[sum(c.values())+len(vocab)+1 for c in counts]
    def score(bag):
        return math.log(classes[True]/classes[False])+sum(
            n*math.log((counts[1][k]+1)*den[0]/((counts[0][k]+1)*den[1])) for k,n in bag.items())
    dev=[(y,score(bag)) for y,bag in calibration]
    threshold=max(set(s for _,s in dev),key=lambda s:(rates(dev,s)["f1"] or 0,s))
    test=[(y,score(bag)) for y,bag in holdout]
    return dict(seed=seed,units=list(map(len,splits)),groups=list(map(len,groups)),
                positive=[sum(y for y,_ in part) for part in splits],
                holdout=rates(test,threshold),threshold=round(threshold,6),unseen=sum(
                    any(k not in vocab for k in bag) for _,bag in holdout))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    datasets,excluded=load(parser.parse_args().folder)
    print(json.dumps(dict(excluded=excluded,results={
        name:[study(rows,s) for s in (613,614,615,616,617)] for name,rows in datasets.items()}),indent=2))


if __name__=="__main__":
    main()
