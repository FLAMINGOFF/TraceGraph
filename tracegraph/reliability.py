"""Pinned evidence-availability SCM. Correlated sensors share one latent availability.
The Bernoulli parameters are sensitivity assumptions, not learned probabilities.
"""
from collections import Counter, defaultdict, deque
from math import sqrt
from random import Random
import json
from . import store, observed
from .insight_causal import _fraction


def interval(hits, n):
    z = 1.95996398454
    p = hits/n
    d = 1 + z*z/n
    centre = (p+z*z/(2*n))/d
    width = z*sqrt(p*(1-p)/n+z*z/(4*n*n))/d
    return [round(max(0., centre-width), 6), round(min(1., centre+width), 6)]


def lineage(db, keys, info, cancelled):
    # Source files are never presumed independent. Merge sensor labels found in the
    # same source; identical lines with a second transport format are one observation.
    scope = {s["source_id"]:s.get("stream",{}).get("key") for s in info["sources"]}
    parent = {}
    def find(k):
        parent.setdefault(k,k)
        while parent[k]!=k:
            parent[k]=parent[parent[k]]
            k=parent[k]
        return k
    def join(a,b):
        a,b=find(a),find(b)
        if a!=b:
            parent[max(a,b)]=min(a,b)
    sources=set()
    known=set()
    evidence=defaultdict(set)
    duplicate=0
    limited=False
    for marks,part in observed.batch_keys(sorted(keys)):
        store._check_cancel(cancelled)
        rows=db.execute(f"""SELECT o.event_id,o.source_id,o.status,e.meta
          FROM observations o JOIN events e ON e.id=o.event_id
          WHERE o.status IN ('added','duplicate') AND o.event_id IN ({marks})
          ORDER BY o.event_id,o.status,o.source_id LIMIT 4097""",part)
        for i,(eid,source,status,serialized) in enumerate(rows):
            if i==4096:
                limited=True
                break
            duplicate+=int(status=='duplicate')
            meta=json.loads(serialized)
            source_key='file/'+source
            sources.add(source_key)
            if scope.get(source):
                join(source_key,'stream/'+str(scope[source]))
            # Duplicate normalized events and aliases of the same transport are
            # conservative evidence of common origin, never independent votes.
            if evidence[eid]:
                join(source_key,min(evidence[eid]))
            evidence[eid].add(source_key)
            sensor=meta.get('sensor')
            if isinstance(sensor,str) and sensor.strip():
                known.add(eid)
                join(source_key,'sensor/'+sensor.strip().casefold())
    named={find(k) for k in parent if k.startswith('sensor/')}
    for source in sorted(sources):
        if find(source) not in named:
            join(source,'unattributed')
    aliases={v:f'S{i+1:03}' for i,v in enumerate(sorted({find(s) for s in sources}))}
    families={e:aliases[find(min(v))] for e,v in evidence.items()}
    for key in keys-families.keys():
        families[key]='U000'
    return families, len(sources), duplicate, len(keys-known), limited


def routes(trace, query, cancelled):
    seed=query['seed']
    events={e['id']:e for e in trace['events']}
    forward=query.get('direction')=='forward'
    adj=defaultdict(list)
    for a,b,kind in trace['links']:
        if a in events and b in events:
            if not forward:
                a,b=b,a
            adj[a].append((b,kind))
    if seed not in events:
        raise ValueError("UNKNOWN_SEED")
    distance={seed:0}
    todo=deque([seed])
    limited=bool(trace['truncated'] or trace['boundaries'])
    while todo:
        k=todo.popleft()
        for nxt,kind in sorted(adj[k]):
            if nxt not in distance:
                if len(distance)>=256 or distance[k]>=64:
                    limited=True
                else:
                    distance[nxt]=distance[k]+1
                    todo.append(nxt)
    target=min(distance,key=lambda x:(-distance[x],x))
    # Include alternative longer paths to the same endpoint, with a search budget.
    paths=[]
    if seed!=target:
        rev=defaultdict(list)
        for a in distance:
            for b,k in adj[a]:
                if b in distance:
                    rev[b].append((a,k))
        queue=deque([((target,),())])
        steps=0
        while queue and len(paths)<32 and steps<4096:
            store._check_cancel(cancelled)
            refs,kinds=queue.popleft()
            steps+=1
            if refs[0]==seed:
                paths.append((refs,kinds))
                continue
            if len(refs)>64:
                limited=True
                continue
            for prev,k in sorted(rev[refs[0]],key=lambda x:(distance[x[0]],x[1]=='actor',x[0])):
                if prev not in refs:
                    if len(queue)>=4096:
                        limited=True
                        break
                    queue.append(((prev,)+refs,(k,)+kinds))
        limited |= bool(queue)
    return {k:events[k] for k in distance},target,paths,limited


def assess(db,trace,query,info,params,zh,cancelled):
    events,target,paths,limited=routes(trace,query,cancelled)
    family,sources,dupes,unknown,clipped=lineage(db,set(events),info,cancelled)
    prior=_fraction(params.get('prior',.5),0,1)
    loss=_fraction(params.get('loss',.05),0,1)
    n=params.get('samples',1024)
    if type(n)!=int or not 64<=n<=4096:
        raise ValueError('INVALID_RANGE')
    # Each bit denotes one world. Reuse identical exogenous draws across paths
    # and interventions rather than multiplying marginal path probabilities.
    universe=(1<<n)-1
    def draws(key,p):
        if p in (0,1):
            return universe if p else 0
        rng=Random(observed.token("lineage/draws/1",key))
        return int.from_bytes(bytes(sum((rng.random()<p)<<bit for bit in range(8))
                                    for _ in range((n+7)//8)),"little") & universe
    families=sorted(set(family.values()))
    live={name:draws(('sensor',name),1-loss) for name in families}
    times={}
    def when(e):
        if e not in times:
            row=events[e]
            rng=Random(observed.token("lineage/clock",e))
            times[e]=[rng.randint(row['lo'],row['hi']) for _ in range(n)]
        return times[e]
    supports=[]
    gates={}
    robust=strict=0
    backward=query.get("direction")!="forward"
    for refs,kinds in paths:
        store._check_cancel(cancelled)
        required=sorted({family[r] for r in refs})
        ok=universe
        for f in required:
            ok&=live[f]
        overlap=0
        for left,right,kind in zip(refs,refs[1:],kinds):
            a,b=(right,left) if backward else (left,right)
            edge=(a,b,kind)
            uncertain=events[a]['hi']>=events[b]['lo']
            overlap+=int(uncertain)
            if edge not in gates:
                gate=draws(('candidate',edge),prior) if kind=='actor' else universe
                if uncertain:
                    gate &= sum(1<<i for i,(x,y) in enumerate(zip(when(a),when(b))) if x<y)
                gates[edge]=gate
            ok&=gates[edge]
        robust|=ok
        candidates=kinds.count("actor")
        if not candidates:
            strict|=ok
        supports.append((ok,dict(refs=list(refs),kinds=list(kinds),candidates=candidates,
                       uncertain=overlap,families=required,support=round(ok.bit_count()/n,6))))
    supports.sort(key=lambda s:(len(s[1]["families"]),s[1]["candidates"],s[1]["uncertain"],
                                -s[1]["support"],len(s[1]['refs']),s[1]['refs']))
    minimal=[]
    for ok,path in supports:
        group=set(path["families"])
        if ok and not any(set(old)<=group for old in minimal):
            minimal.append(sorted(group))
    critical=[]
    for f in families:
        survive=0
        for mask,path in supports:
            if f not in path["families"]:
                survive|=mask
        ids=sorted(e for e in family if family[e]==f)
        critical.append(dict(family=f,events=len(ids),impact=round((robust^survive).bit_count()/n,6),refs=ids[:8]))
    critical.sort(key=lambda r:(-r["impact"],r["family"]))
    reasons=[]
    def reason(cn,en):
        reasons.append(cn if zh else en)
    if dupes or sources>len(families):
        reason("来源可能共用采集器或重复导出，已合并为共同失效组。","Repeated exports or common collectors share one failure variable.")
    if unknown:
        reason("无传感器标识的来源不能提供独立性证明。","Missing collector identities cannot establish independence.")
    if any(v['candidates'] for _,v in supports):
        reason("进程内的并发任务可能产生同样的顺序。","Independent work in the same process may produce this sequence.")
    if any(v["uncertain"] for _,v in supports):
        reason("时间区间存在重叠。模拟时间从每条记录的区间均匀抽取。","Overlapping event times are sampled uniformly within their intervals.")
    if not supports:
        reason("未找到可比较的非空路径，支持度不可解释。","No nonempty path. Support is undefined.")
    if limited or clipped:
        reason("输入或路径集受到限制，仅代表当前范围。","The set of observations or routes was bounded.")
    hits=robust.bit_count()
    return dict(limited=limited or clipped,events=len(events),sources=sources,families=len(families),
                duplicates=dupes,unknown=unknown,shared=sum(i>1 for i in Counter(family.values()).values()),
                robust=round(hits/n,6),strict=round(strict.bit_count()/n,6),samples=n,
                target=target,paths=[p for _,p in supports],critical=critical,defined=bool(supports),
                minimum=minimal[0] if minimal else [],minimal_sets=minimal,confounders=reasons,
                interval=interval(hits,n) if supports else [0.,1.],
                note=("仿真估计从起点到指定终点的证据路径可用性。区间只反映抽样误差，不能判定因果或攻击概率。"
                      if zh else "Simulated path availability to one endpoint. Intervals cover sampling error only. Causation and attack probability are unknown."))
