"""Optional supervised-in-domain study of serial workflows. Never loaded by the desktop."""
from collections import Counter
import json
from math import comb
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph import adaptive_structure, lab
from tools.sage4_study import shift
from tools.adaptive_study import digest, paired


class Local:
    """Fit a distribution of total contamination from paired development data only.

    No true per-scene count enters inference. The last state aggregates the tail.
    A mixture with the independent likelihood keeps unseen counts possible.
    """
    def __init__(self, pairs):
        self.model = adaptive_structure.DurationModel(pairs)
        count = Counter(sum(x!=y for x,y in zip(a,b,strict=True)) for a,b in pairs)
        # Bounded state, including an overflow bin and positive prior on unseen counts.
        self.r = min(max(count)+1, 10)
        self.prior = [count[k]/count.total() for k in range(self.r)]
        self.rate = sum(k*f for k,f in count.items())/sum(len(a) for a,_ in pairs)

    def probabilities(self, seq):
        # Forward and backward pass over (duration state, number of changes).
        # Rescale the slices jointly to retain relative mass across counts.
        m, r = self.model, self.r
        if len(seq)<m.minimum_length or len(seq)>128 or any(x not in m.like for x in seq):
            raise ValueError("OUTSIDE_DOMAIN")
        n = len(seq)
        weights = [1.]*r
        for k in range(min(r, n+1)):
            iid = comb(n,k)*(1-self.rate)**(n-k)*self.rate**k
            weights[k] = min(1000, .1+.9*self.prior[k]/iid)
        weights.append(1.)
        states = range(len(m.start))
        prev = [[p]+[0.]*r for p in m.start]
        header, changed = [], []
        for x in seq:
            a = [[0.]*(r+1) for _ in states]
            b = [[0.]*(r+1) for _ in states]
            for i, row in enumerate(prev):
                p, e = m.like[x][i], m.error[x][i]
                for k, f in enumerate(row):
                    a[i][k] += p*f*(1-e)
                    b[i][min(k+1,r)] += p*f*e
            denom = sum(map(sum,a))+sum(map(sum,b))
            alpha = [[(g+h)/denom for g,h in zip(u,v)] for u,v in zip(a,b)]
            header.append(alpha)
            changed.append([[f/denom for f in row] for row in b])
            prev = [[0.]*(r+1) for _ in states]
            for i in states:
                for j, t in m.adj[i]:
                    for k, mass in enumerate(alpha[i]):
                        prev[j][k] += t*mass
        beta = [[p*w for w in weights] for p in m.end]
        result = [0.]*n
        for t in reversed(range(n)):
            x = seq[t]
            den = num = 0.
            local = [[0.]*(r+1) for _ in states]
            for i, row in enumerate(beta):
                p, e = m.like[x][i], m.error[x][i]
                for k, g in enumerate(row):
                    den += g*header[t][i][k]
                    num += g*changed[t][i][k]
                    local[i][k] = p*((1-e)*g+e*row[min(r,k+1)])
            result[t] = num/den
            if t:
                beta = [[0.]*(r+1) for _ in states]
                for i in states:
                    for j, trans in m.adj[i]:
                        for k, mass in enumerate(local[j]):
                            beta[i][k] += trans*mass
                scale = sum(map(sum,beta))
                for row in beta:
                    for k, mass in enumerate(row):
                        row[k] = mass/scale
        return result


def run():
    # No evaluation graph, label, corruption count or operator feedback is used here.
    paired_sources = []
    for i in range(100_000,101_000):
        clean = shift(i,False)[0].ops
        noisy = shift(i,True)[0].ops
        paired_sources.extend([(clean,clean),(clean,noisy)])
    model = Local(paired_sources)

    def samples(start,count,changes):
        for i in range(start,start+count):
            g, y = shift(i, changes)
            yield g,y,dict(zip(g.ids, model.probabilities(g.ops),strict=True))

    valid = list(samples(102_000,150,False))
    corrupted = list(samples(103_000,150,True))
    def stats(source,cut):
        c = Counter()
        for _,y,values in source:
            c.update(lab.tally(y, values, cut))
        return lab.metrics(c)
    grid = [dict(cut=i/100, f1=stats(corrupted,i/100)["f1"],
                 fpr=stats(valid,i/100)["false_positive_rate"]) for i in range(5, 86, 5)]
    cut = max((row for row in grid if row["fpr"]<=.03), key=lambda row:(row["f1"],-row["fpr"]))["cut"]
    results = {}
    default = adaptive_structure.ready()
    for name, start, count, change in (
            ("changed_workflow",5100,160,True),("valid_bursts",6100,160,False),
            ("fresh_changes",120_000,500,True),("fresh_valid",121_000,500,False)):
        rows, old = [], []
        for g, y, predicted in samples(start,count,change):
            rows.append(lab.tally(y,predicted,cut))
            old.append(lab.tally(y,default.predict(g),.5))
        total, previous = Counter(),Counter()
        for row, prior in zip(rows,old):
            total.update(row)
            previous.update(prior)
        results[name] = dict(graphs=len(rows), metrics=lab.metrics(total),
                             default=lab.metrics(previous), confidence=lab.confidence(rows,9216),
                             paired=paired(old,rows) if change else None)
    return dict(version="tracegraph.matched/5", calibration=grid, threshold=cut, results=results,
                digest=digest(results))


if __name__ == "__main__":
    print(json.dumps(run(),indent=2,allow_nan=False))
