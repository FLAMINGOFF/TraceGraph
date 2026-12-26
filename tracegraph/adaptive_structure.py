"""A structural mixture for observed chains and branching workflow graphs.

A duration-expanded hidden Markov model regularizes repeated operations. It is
fitted independently from the fixed regression, stress and public reference.
Only graph topology selects the expert. Both experts are retrospective.
"""
from collections import Counter, defaultdict
from functools import lru_cache
from math import ceil
from random import Random

from . import research
from .graph_models import OPS


def serial(seed, change):
    """Independent synthetic development source, with ordinary batches and optional noise."""
    rng = Random(seed)
    seq = ["create"]
    for _ in range(rng.randint(1, 7)):
        seq += ["read"] * rng.randint(1, 4)
        if rng.choice([False, False, True]):
            seq.extend(["send", "bro", "receive"])
        seq.extend(rng.choices(["partial", "replace"], k=rng.randint(1, 3)))
    clean = [OPS.index(k) for k in seq]
    if change:
        for i, action in enumerate(seq):
            if rng.random() < .12:
                seq[i] = rng.choice([k for k in ("send", "replace", "partial", "read") if k != action])
    return clean, [OPS.index(k) for k in seq]


def normalized(values):
    s = sum(values)
    if not s:
        raise ValueError("EMPTY_DISTRIBUTION")
    return [v/s for v in values]


class DurationModel:
    """Estimate starts, stops, residence times, transition and emission likelihoods."""
    def __init__(self, pairs):
        starts, stops, frequency, emissions = Counter(), Counter(), Counter(), Counter()
        jumps = defaultdict(Counter)
        # Treat partial/full writes as one duration regime, keeping distinct emissions.
        family = {OPS.index("partial"): OPS.index("replace")}
        self.minimum_length = None
        for clean, seen in pairs:
            self.minimum_length = min(self.minimum_length or len(clean), len(clean))
            state = None
            for op, observed in zip(clean, seen, strict=True):
                role = family.get(op, op)
                age = state[1]+1 if state is not None and state[0] == role else 1
                item = (role, min(age, 8))
                if state is None:
                    starts[item] += 1
                else:
                    jumps[state][item] += 1
                frequency[item] += 1
                emissions[item, observed, observed != op] += 1
                state = item
            stops[state] += 1
        keys = sorted(frequency)
        self.start = normalized([starts[k] for k in keys])
        self.stationary = normalized([frequency[k] for k in keys])
        self.end = [stops[k]/frequency[k] for k in keys]
        self.adj = [[(keys.index(n), f/frequency[k]) for n, f in jumps[k].items()] for k in keys]
        self.like, self.error = {}, {}
        for op in sorted({op for _, op, _ in emissions}):
            rates, errors = [], []
            for k in keys:
                positives = emissions[k, op, True]
                total = positives + emissions[k, op, False]
                rates.append((total+.01)/(frequency[k]+.01*len(OPS)))
                errors.append((positives+.005)/(total+.01))
            self.like[op], self.error[op] = rates, errors

    def smooth(self, seq, fragment):
        """Scaled forward/backward recursion. Endpoints of fragments are censored."""
        # A short result can be a complete observed chain but only a fragment
        # of a training workflow. Avoid enforcing mutually impossible endpoints.
        fragment = fragment or len(seq) < self.minimum_length
        last = self.stationary if fragment else self.start
        alpha = []
        for i, op in enumerate(seq):
            if i:
                mass = [0.]*len(last)
                for p, destinations in zip(last, self.adj):
                    for j, weight in destinations:
                        mass[j] += p*weight
                last = mass
            last = normalized([p*r for p, r in zip(last, self.like[op])])
            alpha.append(last)
        beta = [1.]*len(last) if fragment else self.end
        result = [0.]*len(seq)
        for i in reversed(range(len(seq))):
            op = seq[i]
            state = normalized([a*b for a, b in zip(alpha[i], beta)])
            result[i] = sum(e*p for e, p in zip(self.error[op], state))
            v = [a*b for a,b in zip(self.like[op], beta)]
            beta = normalized([sum(p*v[j] for j,p in row) for row in self.adj])
        return result


class Structural:
    def __init__(self):
        self.serial = DurationModel(serial(i, True) for i in range(20_000, 21_000))
        self.branch, self.branch_threshold = research.ready("sage4")
        normal = [score for seed in range(21_000, 21_200)
                  for score in self.serial.smooth(serial(seed, False)[0], False)]
        # A false-positive budget on clean calibration runs sets a floor.
        # Only independent synthetic development corruption selects the cut.
        floor = sorted(normal)[ceil(.98*len(normal))-1]
        dev = []
        for seed in range(22_000, 22_500):
            clean, seen = serial(seed, True)
            dev.extend((p, a != b) for p, a, b in zip(self.serial.smooth(seen, False), clean, seen))
        self.grid = []
        for candidate in range(10, 71, 5):
            cut = max(candidate/100, floor)
            tp = sum(p>cut and truth for p, truth in dev)
            called = sum(p>cut for p, truth in dev)
            total = sum(truth for p, truth in dev)
            self.grid.append(dict(cut=cut, f1=2*tp/(called+total), floor=floor))
        self.chain_threshold = max(self.grid, key=lambda row: (row["f1"], row["cut"]))["cut"]
        self.threshold = 50.

    @staticmethod
    def center(p, cut):
        # Each expert's own decision boundary maps to 50 for a common display.
        return .5*p/cut if p <= cut else .5+.5*(p-cut)/(1-cut)

    def predict(self, graph):
        if not graph.active:
            return {}
        if any(len(graph.parents[v]) > 1 or len(graph.children[v]) > 1 for v in graph.active):
            return {k:self.center(p,self.branch_threshold/100) for k,p in self.branch.predict(graph).items()}
        results = {}
        for i in graph.active:
            if graph.parents[i]:
                continue
            path = [i]
            while graph.children[path[-1]]:
                path.append(graph.children[path[-1]][0])
            seq = [graph.ops[v] for v in path]
            if any(op not in self.serial.like for op in seq):
                continue
            for v,p in zip(path,self.serial.smooth(seq, len(path)!=graph.total)):
                results[graph.ids[v]] = self.center(p,self.chain_threshold)
        return results


@lru_cache(maxsize=1)
def ready():
    return Structural()


def summary(graph):
    model = ready()
    scores = research.percentages(model, graph)
    ordered = sorted(scores, key=lambda k:(-scores[k], k))
    return dict(scored=len(scores), abstained=graph.total-len(scores), threshold=model.threshold,
                flagged=sum(s > model.threshold for s in scores.values()),
                ranked=[dict(event_id=k, score=scores[k]) for k in ordered[:24]])
