"""Sparse vector search with scoped graph diffusion. No source strings leave this module."""
from __future__ import annotations
from collections import Counter, defaultdict
from math import sqrt, log1p
from . import consult, store, observed

ALIASES = {
    'read': 'read file input 文件 读取', 'replace':'write version file 替换 写入 文件',
    'partial':'partial write 文件 更新', 'send':'sent connect network 发送 网络',
    'receive':'receive network flow 接收 网络', 'auth':'user account login 登录 身份 认证',
    'create':'process start 进程 启动', 'flow':'network connection 网络 连接',
}
LIMIT=4096


def _unit(vec):
    size=sqrt(sum(v*v for v in vec.values())) or 1.
    return {k:v/size for k,v in vec.items()}


class Memory:
    """In-memory sparse postings, restricted to this query and its selected filters."""
    def __init__(self, data, cancelled):
        events=sorted(data["events"], key=lambda r:(r["lo"],r["id"]))
        self.limited=len(events)>LIMIT
        self.events=events[:LIMIT]
        self.ids={e["id"] for e in self.events}
        counts={}
        df=Counter()
        self.edges=defaultdict(Counter)
        self.uncertain={i.split(':',1)[1] for i in data["issues"] if ':' in i}
        for row in self.events:
            store._check_cancel(cancelled)
            eid=row["id"]
            text=" ".join(str(row.get(k) or "")[:256] for k in ("actor","object","op","kind","host"))
            text+=' '+ALIASES.get(row["op"],'')
            if eid in self.uncertain:
                text+=' missing gap conflict unknown 缺失 冲突 证据缺口'
            counts[eid]=Counter(consult.tokens(text)[:128])
            df.update(counts[eid].keys())
        self.weights={k:1.+log1p(len(events)/(1+n)) for k,n in df.items()}
        self.postings=defaultdict(dict)
        for eid,terms in counts.items():
            for term,weight in self.vector(terms).items():
                self.postings[term][eid]=weight
        for a,b,kind in data["links"]:
            if a in self.ids and b in self.ids:
                w=0.25 if kind=="actor" else 1.
                self.edges[a][b]+=w
                self.edges[b][a]+=w

    def vector(self,counts):
        return _unit({k:log1p(n)*self.weights[k] for k,n in counts.items() if k in self.weights})

    def lookup(self,question,topic,priority,cancelled):
        q=Counter(consult.tokens(question)[:128])
        if topic=="network":
            q.update(['network'])
        if topic=="gap":
            q.update(['missing'])
        base=Counter()
        for term,weight in self.vector(q).items():
            for key,v in self.postings[term].items():
                base[key]+=weight*v
        if not base and topic in ('timeline','cause','impact','review'):
            for i,ev in enumerate(self.events):
                base[ev["id"]]=1/(1+i) if priority!='latest' else 1/(len(self.events)-i)
        if not base:
            return [],[]
        if priority in ('flagged','ambiguous'):
            for eid in self.uncertain & base.keys():
                base[eid]*=1.5
        denom=sum(base.values())
        base=Counter({k:v/denom for k,v in sorted(base.items())})
        rank=base
        for _ in range(4):
            store._check_cancel(cancelled)
            updated=Counter({k:.7*v for k,v in base.items()})
            for eid,s in rank.items():
                adj=self.edges[eid]
                total=sum(adj.values())
                if total:
                    for neigh,weight in adj.items():
                        updated[neigh]+=.3*s*weight/total
                else:
                    updated[eid]+=.3*s
            rank=updated
        ordered=sorted(rank,key=lambda x:(-rank[x],x))
        hits=[dict(ref=k,rank=round(rank[k],8),direct=k in base) for k in ordered[:12]]
        segments=[]
        for i in range(0,len(self.events),64):
            part=self.events[i:i+64]
            member={e["id"] for e in part}
            anchors=[r for r in ordered if r in member][:3]
            if anchors:
                segments.append(dict(start=part[0]['lo'],end=max(v["hi"] for v in part),
                                     size=len(part),refs=anchors,checkpoint=observed.token("segment/1",part)))
        return hits,segments
