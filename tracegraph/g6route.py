"""A bounded, retrospective mixture of learned edit channels for operation sequences.

Only active nodes can receive scores. Times order a context, never add an edge.
A latent swap channel is explicitly compared with the no-edit alternative.
"""
from collections import Counter, defaultdict
from functools import lru_cache
from math import exp, log, ceil
from random import Random

from . import adaptive_structure as v5, research
from .graph_models import OPS


class Exchange:
    """Likelihood of the clean chronological context under a smoothed n-gram prior."""
    def __init__(self, samples, order=3, smoothing=.02):
        self.order = order
        start, end = -1, -2
        contexts = defaultdict(Counter)
        for sample in samples:
            row = (start,)*order + tuple(sample) + (end,)
            for i in range(order, len(row)):
                contexts[row[i-order:i]][row[i]] += 1
        self.logp = {}
        self.default = {}
        for prefix, items in contexts.items():
            total = sum(items.values()) + (len(OPS)+1)*smoothing
            self.default[prefix] = log(smoothing/total)
            self.logp[prefix] = {k:log((count+smoothing)/total) for k,count in items.items()}

    def posterior(self, data, null=.4):
        n, width = len(data), self.order
        seq = [-1]*width + list(data) + [-2]

        def term(i):
            context = tuple(seq[i:i+width])
            return self.logp.get(context, {}).get(seq[i+width],self.default.get(context,-log(len(OPS)+1)))

        unchanged = [term(i) for i in range(n+1)]
        base = sum(unchanged)
        pairs = []
        spans = [set(range(i, min(n+1,i+width+1))) for i in range(n)]
        for i in range(n):
            for j in range(i):
                if data[i] == data[j]:
                    continue
                a, b = i+width, j+width
                seq[a], seq[b] = seq[b], seq[a]
                value = base + sum(term(k)-unchanged[k] for k in sorted(spans[i] | spans[j]))
                seq[a], seq[b] = seq[b], seq[a]
                pairs.append((i,j,value))
        peak = max([base]+[v for _,_,v in pairs])
        scores = [0.]*n
        denom = null*exp(base-peak)
        for i,j,v in pairs:
            mass = (1-null)*exp(v-peak)/len(pairs)
            scores[i] += mass
            scores[j] += mass
            denom += mass
        return -peak/(n+1), [score/denom for score in scores]


def mixed_pairs(seed):
    """Second independent, bounded source for learning count and residence-time priors."""
    rng = Random(seed)
    events = ["create"]
    for _ in range(rng.randint(1,6)):
        events.extend(["read"]*rng.randint(1,4))
        if rng.random() < .4:
            events.extend(("send","bro","receive"))
        events.extend(rng.choices(("partial","replace"), k=rng.randint(1,3)))
    changed = events.copy()
    for i in rng.sample(range(len(events)), rng.randint(1,min(4,len(events)))):
        changed[i] = rng.choice([op for op in ("send","partial","replace","read") if op != events[i]])
    return tuple(map(OPS.index,events)), tuple(map(OPS.index,changed))


class Contamination:
    """Forward/backward messages retain a distribution over global edit counts.

    The training prior is normalized against the binomial model *for the observed
    sequence length*. We keep a non-zero null and tail, even when no such sample
    is seen in the paired training set. A count is never supplied at inference.
    """
    def __init__(self, pairs):
        self.model = v5.DurationModel(pairs)
        counts = Counter(sum(a != b for a,b in zip(x,y,strict=True)) for x,y in pairs)
        self.limit = min(8, max(counts) + 1)
        self.frequency = [counts[k]/counts.total() for k in range(self.limit)]
        self.rate = sum(k*f for k,f in counts.items())/sum(len(x) for x,_ in pairs)

    def posterior(self, ops, clean_weight):
        from math import comb
        m, r, n = self.model, self.limit, len(ops)
        if n < m.minimum_length:
            return m.smooth(ops, True)
        prior = []
        for k, f in enumerate(self.frequency):
            marginal = comb(n,k)*self.rate**k*(1-self.rate)**(n-k)
            target = (1-clean_weight)*f + (clean_weight if k==0 else 0.)
            prior.append(.05 + .95*min(2000, target/marginal) if marginal else 1.)
        prior.append(1.)
        alpha = [[p]+[0.]*r for p in m.start]
        messages = []
        for op in ops:
            clean = []
            changed = []
            for row, like, err in zip(alpha, m.like[op], m.error[op]):
                clean.append([w*like*(1-err) for w in row])
                edits = [w*like*err for w in row]
                last = edits.pop()
                edits[-1] += last
                changed.append([0.]+edits)
            messages.append((clean, changed))
            alpha = [[0.]*(r+1) for _ in m.start]
            for a,b,links in zip(clean, changed, m.adj):
                for j,p in links:
                    for k in range(r+1):
                        alpha[j][k] += (a[k]+b[k])*p
            scale = sum(map(sum,alpha))
            alpha = [[w/scale for w in row] for row in alpha]
        beta = [[s*w for w in prior] for s in m.end]
        scores = []
        for (a,b),op in zip(reversed(messages),reversed(ops)):
            false = sum(sum(x*y for x,y in zip(f,g)) for f,g in zip(a,beta))
            true = sum(sum(x*y for x,y in zip(f,g)) for f,g in zip(b,beta))
            scores.append(true/(true+false))
            likelihoods = []
            for row, like, err in zip(beta,m.like[op],m.error[op]):
                likelihoods.append([like*((1-err)*w+err*y) for w,y in zip(row,row[1:]+row[-1:])])
            beta = [[0.]*(r+1) for _ in m.start]
            for row,links in zip(beta,m.adj):
                for j,p in links:
                    for k,entry in enumerate(likelihoods[j]):
                        row[k] += p*entry
            scale = sum(map(sum,beta))
            beta = [[w/scale for w in row] for row in beta]
        scores.reverse()
        return scores


class Candidate:
    threshold = 50.
    def __init__(self):
        self.old = v5.ready()
        self.exchange = Exchange(research._normal(i).ops for i in range(301_000,301_500))
        self.density = self._calibrate_density()
        self.count = Contamination([mixed_pairs(i) for i in range(302_000,303_500)])
        self.serial = self.count.model
        self.cut = .40

    def _calibrate_density(self):
        # Include perturbed, but unrelated, examples to estimate a support ceiling.
        dev = []
        for seed in range(304_000,304_100):
            ops = research._normal(seed).ops.copy()
            i, j = Random(seed).sample(range(len(ops)),2)
            ops[i], ops[j] = ops[j], ops[i]
            dev.append(self.exchange.posterior(ops)[0])
        return sorted(dev)[ceil(.99*len(dev))-1]

    def infer(self, g):
        if not g.active:
            return 'none', {}
        # Only use the time prior within its measured domain. No imputation of
        # unknown operation types or tie-breaking based on node identifiers.
        eligible = (g.total == len(g.ops) and g.total <= 64 and
                    all(k in self.serial.like for k in g.ops) and
                    all(a < b for a,b in zip(g.times,g.times[1:])))
        if eligible:
            density, scores = self.exchange.posterior(g.ops)
            if density <= self.density:
                return 'exchange', {g.ids[i]: self.old.center(scores[i], .43) for i in g.active}
            if all(j==i+1 for i,j in g.edges):
                scores = self.count.posterior(g.ops,.20)
                return 'duration', {g.ids[i]: self.old.center(scores[i],self.cut) for i in g.active}
        if any(len(g.parents[i])>1 or len(g.children[i])>1 for i in g.active):
            return 'relational', self.old.predict(g)
        return 'fragment', self.old.predict(g)

    def predict(self, g):
        return self.infer(g)[1]


@lru_cache(maxsize=1)
def ready():
    return Candidate()


def ranking(graph, scores, threshold):
    ordered = sorted(scores, key=lambda k: (-scores[k], k))
    return dict(scored=len(scores), abstained=graph.total-len(scores), threshold=threshold,
                flagged=sum(s > threshold for s in scores.values()),
                ranked=[dict(event_id=k, score=scores[k]) for k in ordered[:24]])


def summary(graph):
    model = ready()
    channel, values = model.infer(graph)
    scores = {key: round(value*100, 4) for key, value in values.items()}
    return dict(ranking(graph, scores, model.threshold), channel=channel,
                training="synthetic-edit-channels/6")
