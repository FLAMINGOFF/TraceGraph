"""Case-local rule revision experiments and evidence-constrained temporal analysis."""
from collections import Counter, defaultdict
from contextlib import closing
import json
import time
from random import Random

from . import analytics_sigma as sigma, desk, graph, labels, lab, store

RULES = "rules7.json"


def _votes(base, sid, ids, user):
    """Only accept independent, agreed votes bound to the same immutable snapshot."""
    path = base / "labels.json"
    if not user or not path.exists():
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16*1024*1024:
        raise ValueError("INVALID_REVIEW")
    ledger = json.loads(path.read_bytes(), object_pairs_hook=store._strict_object)
    if not isinstance(ledger, dict):
        raise ValueError("INVALID_REVIEW")
    truth = {}
    for key in ids:
        votes = ledger.get(desk.sha([sid,key]), {})
        if not isinstance(votes,dict) or len(votes)>2:
            raise ValueError("INVALID_REVIEW")
        if len({name.casefold() for name in votes}) == 2:
            if any(not isinstance(v,dict) or not isinstance(v.get("vote"),str) or
                   v["vote"] not in labels.VOTES for v in votes.values()):
                raise ValueError("INVALID_REVIEW")
            truth[key] = labels.reconcile(*(v["vote"] for v in votes.values()))
    return truth


def compare(rows, truth, baseline, candidate, *, masked=True, cancelled=lambda: False):
    """Stream a fixed projection once. No retrospective inference of negative labels."""
    engines = [sigma.compile_rules(src) for src in (baseline,candidate)]
    counters = [Counter(), Counter()]
    by_rule = [Counter(),Counter()]
    changes = defaultdict(list)
    by_op = defaultdict(Counter)
    used = set()
    for row in rows:
        store._check_cancel(cancelled)
        key = row["id"]
        label = truth.get(key)
        if key in used or (label is not None and type(label) is not bool) or len(used)>=10000:
            raise ValueError("INVALID_RULE_SAMPLE")
        used.add(key)
        hits = []
        for j,rules in enumerate(engines):
            found = sigma.findings(row, rules)
            by_rule[j].update(f["rule_id"] for f in found)
            hit = bool(found)
            hits.append(hit)
            counters[j]["hits"] += hit
            counters[j]["unknown" if label is None else
                        ("t" if hit==label else "f")+("p" if hit else "n")] += 1
        if hits[0] != hits[1]:
            changes["added" if hits[1] else "removed"].append(key)
        if label is not None:
            if hits[1] != label:
                reason = "fp" if hits[1] else "fn"
                by_op[row["op"]][reason] += 1
                changes[reason].append(key)
            if hits[0] != hits[1]:
                changes["fixed" if hits[1]==label else "regression"].append(key)
    if not used:
        raise ValueError("NO_RULE_SAMPLES")

    def report(j):
        per_rule = [dict(id=f"R{i+1}" if masked else r.id,hits=by_rule[j][r.id])
                    for i,r in enumerate(engines[j])]
        return dict(lab.metrics(counters[j]), hits=counters[j]["hits"], rules=per_rule,
                    exercised=sum(item["hits"]>0 for item in per_rule))
    count = len(used)-counters[1]["unknown"]
    return dict(total=len(used), known=count, baseline=report(0), candidate=report(1),
                state="regression" if changes["regression"] else
                "insufficient" if count<len(used) or not all(
                    counters[1][a]+counters[1][b] for a,b in (("tp","fn"),("tn","fp"))) else
                "no_new_errors",
                corrections={k:dict(count=len(v),ids=v[:24]) for k,v in changes.items() if v},
                errors={k:dict(v) for k,v in sorted(by_op.items())})


def _contrast(events, links, before, kind, after):
    """Compare matched predecessor groups without reifying a new edge.

    A source counts once no matter how many target edges were observed.
    Only strata with both source operations are informative. The randomization
    assumes exchangeability within strata and cannot identify a causal effect.
    """
    parents = defaultdict(set)
    for a,b,k in links:
        if k == kind:
            parents[a].add(events[b]["op"])
    groups = defaultdict(list)
    for key, children in parents.items():
        row = events[key]
        groups[row["kind"], row["host"]].append((row["op"] == before, after in children))
    trials, information = [], 0.
    for group in groups.values():
        n = len(group)
        m = sum(a for a,_ in group)
        if not 0 < m < n:
            continue
        positive = sum(y for _,y in group)
        overlap = sum(a and y for a,y in group)
        trials.append((n,m,positive,overlap))
        information += m*(n-m)/n
    if not trials:
        return None
    expected = sum(m*y/n for n,m,y,_ in trials)
    observed = sum(v for *_,v in trials)-expected
    # Small, fixed Monte Carlo budget. Sampling source indices is equivalent
    # to permuting the binary exposure at its observed count in each stratum.
    rng = Random(9216)
    extreme = 0
    random_groups = [(n,m,y) for n,m,y,_ in trials if 0<y<n]
    deterministic = sum(m for n,m,y,_ in trials if y==n)
    for _ in range(199):
        value = deterministic - expected
        for n,m,y in random_groups:
            value += sum(i<y for i in rng.sample(range(n),m))
        extreme += abs(value) >= abs(observed)-1e-12
    return dict(sources=sum(n for n,*_ in trials), strata=len(trials),
                difference=round(observed/information,6), p=(1+extreme)/200)


def _study(trace, cancelled):
    from . import g6dynamic, lab7_model, research
    from .graph_models import Graph, OPS
    events = trace["events"]
    selected = {row["id"] for row in events}
    edges = [e for e in trace["links"] if e[0] in selected and e[1] in selected]
    g = Graph(events, edges)
    store._check_cancel(cancelled)
    with research._LOCK:
        temporal, cut = g6dynamic.ready()
        model = lab7_model.Challenger()
        channel, scores = model.infer(g)
    predictions = research.percentages(temporal,g)
    ranking = sorted(predictions,key=lambda x:(-predictions[x],x))[:6]
    # For each high-ranked event, delete each incoming relation family in
    # isolation and ask whether its ancestor-conditioned surprise changes.
    tests = []
    for key in ranking:
        store._check_cancel(cancelled)
        for kind in sorted({k for a,b,k in edges if b==key}):
            removed = [a for a,b,k in edges if b==key and k==kind]
            reduced = Graph(events,[e for e in edges if not (e[1]==key and e[2]==kind)])
            i = reduced.ids.index(key)
            context = g6dynamic.context(reduced, i)
            alt = None if context is None else 100*(1-temporal.distribution(context)[reduced.ops[i]])
            tests.append(dict(target=key, kind=kind, supporting=removed[:8], count=len(removed),
                              score=predictions[key], delta=None if alt is None else round(predictions[key]-alt,4)))

    # Discover recurring, time-respecting lag-one dependency hypotheses. Keep
    # candidate and direct edges separate and report the support denominator.
    pairs = defaultdict(list)
    totals = Counter()
    rows = {row["id"]: row for row in events if row["op"] in OPS}
    observed = [e for e in edges if e[0] in rows and e[1] in rows]
    for a,b,k in observed:
        op, outcome = rows[a]["op"], rows[b]["op"]
        pairs[op,k,outcome].append([a,b])
        totals[op,k]+=1
    motifs = []
    for (op,k,other),ids in sorted(pairs.items(),key=lambda e:(-len(e[1]),e[0]))[:12]:
        store._check_cancel(cancelled)
        contrast = _contrast(rows, observed, op, k, other)
        motifs.append(dict(before=op,kind=k,after=other,n=len(ids),denominator=totals[op,k],
                           pair=ids[0],contrast=contrast))

    # A cut crossing overlapping timestamps would invent an ordering.
    ordered = sorted(events, key=lambda r:r["lo"])
    end, cuts = ordered[0]["hi"], []
    for i,row in enumerate(ordered[1:],1):
        if row["lo"]>end:
            cuts.append(i)
        end = max(end,row["hi"])
    drift = None
    if cuts:
        mid = min(cuts,key=lambda v:abs(2*v-len(events)))
        drift = lab.drift([Graph(ordered[:mid],[])], [(Graph(ordered[mid:],[]),{})])
    return dict(temporal_cut=cut, temporal_scored=len(predictions), explanations=tests, motifs=motifs,
                channel=channel, retrospective_scored=len(scores), retrospective_alerts=sum(x>.5 for x in scores.values()),
                drift=drift, truncated=trace["truncated"])


def handle(root, case, sid, query, params, user, cancelled):
    action = params.get("action","compare")
    if action not in ("history", "compare", "save_rules", "study", "copy_rules"):
        raise ValueError("INVALID_LAB_ACTION")
    base = store._case(root, case)
    revisions = desk.read(base,RULES)
    previous, seen = "", set()
    for record in reversed(revisions):
        src = record.get("source")
        if (record.get("previous") != previous or not isinstance(src,str)
                or record.get("ruleset") != store._digest(src.encode())
                or not isinstance(record.get("baseline"),str)
                or record["baseline"] and record["baseline"] not in seen):
            raise ValueError("INVALID_RULE_HISTORY")
        previous = record["id"]
        seen.add(previous)
    masked = params.get("masked") is not False
    def history():
        return [dict(id=r["id"], baseline=r["baseline"], timestamp=r["timestamp"],
                     ruleset=r["ruleset"], state=r["state"]) for r in revisions]
    if action=="history":
        return dict(revisions=history())
    if action=="copy_rules":
        if masked:
            raise ValueError("PERMISSION_DENIED")
        for r in revisions:
            if r["id"] == params.get("candidate"):
                return dict(yaml=r["source"])
        raise ValueError("UNKNOWN_REVISION")
    with closing(store.open_snapshot(root, case, sid)) as db:
        db.set_progress_handler(lambda: int(cancelled()),2000)
        trace = graph.trace(db, **query)
        if action=="study":
            return _study(trace,cancelled)
        index = {r["id"]:r for r in revisions}
        def load(key):
            if key == "":
                return None
            if not isinstance(key,str) or key not in index:
                raise ValueError("UNKNOWN_REVISION")
            return index[key]["source"]
        old, new = params.get("baseline",""), params.get("candidate","")
        source = params.get("yaml")
        if new and source is not None:
            raise ValueError("AMBIGUOUS_CANDIDATE")
        prior = load(old)
        if source is None:
            source = load(new)
        if not isinstance(source,str) or not 0<len(source)<=65536:
            raise ValueError("RULE_SIZE")
        ids = [e["id"] for e in trace["events"]]
        truth = _votes(base,sid,ids,user)
        rows = (db.execute("SELECT * FROM events WHERE id=?", (k,)).fetchone() for k in ids)
        comparison = compare(rows,truth,prior,source,masked=masked,cancelled=cancelled)
    ruleset = store._digest(source.encode())
    saved = None
    if action == "save_rules":
        store._check_cancel(cancelled)
        expected = params.get("expected")
        if not isinstance(expected,str):
            raise ValueError("STALE_REVISION")
        record = dict(baseline=old, previous=expected, timestamp=int(time.time()), source=source,
                      ruleset=ruleset,snapshot=sid,query=desk.sha(query), operator=user or "local",
                      state=comparison["state"],evaluation=desk.sha(comparison))
        result = desk.append(base,RULES,record,expected=expected)
        revisions.insert(0,result)
        saved = result["id"]
    return dict(comparison, ruleset=ruleset,revisions=history(),saved=saved,truncated=trace["truncated"])
