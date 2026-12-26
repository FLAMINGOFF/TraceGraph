"""Retrospective candidate for the burst family. No label or event ID is an input feature."""
from collections import Counter, defaultdict
from functools import lru_cache

from . import g6route
from .graph_models import OPS


class Pooled(g6route.Contamination):
    """Partially pool edit likelihoods over duration states of the same role.

    Late positions within a burst are rare. Learn their emission distribution
    with an empirical prior from the entire role, preserving residence hazards
    and the scene-level count distribution. Correct for state-specific edit
    prevalence before count inference, which assumes a global edit rate.
    """
    def __init__(self, pairs, strength=150):
        super().__init__(pairs)
        states, roles = defaultdict(Counter), defaultdict(Counter)
        for clean, observed in pairs:
            prev = None
            for a,b in zip(clean, observed, strict=True):
                role = OPS.index("replace") if a == OPS.index("partial") else a
                age = min(8, prev[1]+1) if prev and prev[0]==role else 1
                prev = role, age
                states[prev][a != b, b] += 1
                roles[role][a != b, b] += 1
        for j, key in enumerate(sorted(states)):
            pool, local = roles[key[0]], states[key]
            levels = []
            for edited, weight in ((False, 1-self.rate), (True, self.rate)):
                total = sum(pool[edited, op] for op in self.model.like)
                n = sum(local[edited, op] for op in self.model.like)
                levels.append({
                    op: weight*(local[edited, op]+strength*(pool[edited,op]+.01) /
                                (total+.01*len(self.model.like))) / (n+strength)
                    for op in self.model.like})
            for op in self.model.like:
                mass = levels[0][op]+levels[1][op]
                self.model.like[op][j] = mass
                self.model.error[op][j] = levels[1][op]/mass


@lru_cache(maxsize=1)
def pooled():
    return Pooled([g6route.mixed_pairs(i) for i in range(710000, 716000)])


class Challenger:
    # Auto selection and deployment are deliberately not part of this interface.
    threshold = 50.

    def __init__(self, cut=.425, clean=.05):
        self.v6, self.cut, self.clean = g6route.ready(), cut, clean

    def infer(self, graph):
        channel, values = self.v6.infer(graph)
        if channel != "duration":
            return channel, values
        scores = pooled().posterior(graph.ops, self.clean)
        return "pooled", {graph.ids[i]: self.v6.old.center(scores[i], self.cut) for i in graph.active}

    def predict(self, graph):
        return self.infer(graph)[1]
