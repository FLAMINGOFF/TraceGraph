"""Finite scenario model for evidence continuity, not for attribution or attack probability."""
from __future__ import annotations

from collections import defaultdict, deque
from math import ceil
from random import Random

from . import graph, observed, store
from .insight import FLAGS

# Conditional emissions P(observation | adequate evidence), P(observation | inadequate).
# These are explicit, illustrative assumptions. Each column sums to one.
EMISSION = {"direct": (.60, .18), "candidate": (.15, .27), "conflict": (.05, .30), "gap": (.20, .25)}
PERSISTENCE = .90
NODES, EDGES, CHECKS = 512, 1200, 64


def _fraction(x, lo, hi):
    if type(x) not in (float, int) or not lo <= x <= hi:
        raise ValueError("INVALID_RANGE")
    return x


class Scenario:
    """Structural support on the traversal DAG plus a two-state Bayesian time filter."""

    def __init__(self, trace, query, prior):
        self.prior = prior
        self.seed = query["seed"]
        self.forward = query.get("direction") == "forward"
        keys = {r["id"]: r for r in trace["events"]}
        adjacent = defaultdict(list)
        for src, dst, kind in trace["links"]:
            if src in keys and dst in keys:
                a, b = (src, dst) if self.forward else (dst, src)
                adjacent[a].append((b, kind, src, dst))
        # Deterministic breadth-first selection keeps the seed even in very large runs.
        seen, queue = {self.seed}, deque([self.seed])
        self.edges = []
        while queue:
            v = queue.popleft()
            for nxt, kind, src, dst in sorted(adjacent[v], key=lambda e: (e[1] == "actor", e[0], e[1])):
                if len(self.edges) == EDGES or (nxt not in seen and len(seen) == NODES):
                    continue
                self.edges.append((v, nxt, dst, kind))
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        self.limited = len(seen) < len(keys) or len(self.edges) < sum(len(v) for v in adjacent.values())
        self.events = [r for r in trace["events"] if r["id"] in seen]
        # Each edge is evaluated at its later chronological endpoint. Coalesce
        # transitive overlaps to avoid inventing an order within uncertain clocks.
        self.ends, self.bucket = [], {}
        for row in sorted(self.events, key=lambda r: (r["lo"], r["id"])):
            if not self.ends or row["lo"] > self.ends[-1]:
                self.ends.append(row["hi"])
            else:
                self.ends[-1] = max(self.ends[-1], row["hi"])
            self.bucket[row["id"]] = len(self.ends)-1
        self.alerts = []
        for item in trace["issues"]:
            code, _, eid = item.partition(":")
            if eid in seen:
                flag = FLAGS.get(code, ("gap",))[0]
                self.alerts.append((eid, self.bucket[eid], 4 if flag == "conflict" else 3))
        self.ordered = []
        for a, b, dst, kind in self.edges:
            self.ordered.append((a, b, self.bucket[dst], 1 if kind == "actor" else 2))
        # Timing of dependencies is strict in the graph. The exact t values,
        # not the coarser overlap buckets, provide a topological ordering.
        self.ordered.sort(key=lambda e: keys[e[0]]["t"], reverse=not self.forward)

    def run(self, exclusions, *, rng=None, loss=0, record=False):
        # A node is visible iff admitted AND (it is the seed OR at least
        # one retained incoming traversal relation starts at a visible node).
        present = {self.seed} - exclusions
        observations = [0] * len(self.ends)
        for a, b, bucket, code in self.ordered:
            # Draw in fixed order even when the parent is absent.
            if rng is not None and rng.random() < loss:
                continue
            if a in present and b not in exclusions:
                present.add(b)
                observations[bucket] = max(observations[bucket], code)
        for event, bucket, level in self.alerts:
            if event in present:
                observations[bucket] = max(observations[bucket], level)
        p = self.prior
        timeline = []
        for index, symbol in enumerate(observations):
            if symbol:
                signal = ("", "candidate", "direct", "gap", "conflict")[symbol]
                if index:
                    p = PERSISTENCE*p + (1-PERSISTENCE)*self.prior
                yes, no = EMISSION[signal]
                p = p*yes/(p*yes+(1-p)*no)
                if record:
                    timeline.append(dict(t=self.ends[index], posterior=round(p, 6), signal=signal))
        if record and not timeline:
            timeline.append(dict(t=self.ends[-1], posterior=self.prior, signal="prior"))
        return p, len(present), timeline


def simulate(trace, query, params, zh, cancelled):
    prior = _fraction(params.get("prior", .5), .01, .99)
    loss = _fraction(params.get("loss", .2), 0, .9)
    samples = graph.integer(params.get("samples", 256), 64, 1024)
    exclude = params.get("exclude", [])
    if (not isinstance(exclude, list) or len(exclude)>CHECKS or
            any(not isinstance(k, str) for k in exclude) or len(set(exclude)) != len(exclude)):
        raise ValueError("INVALID_REFERENCE")
    store._check_cancel(cancelled)
    path = Scenario(trace, query, prior)
    keys = [r["id"] for r in path.events]
    removed = set(exclude)
    if not removed <= set(keys):
        raise ValueError("INVALID_REFERENCE")
    initial, total, evolution = path.run(set(), record=True)
    intervened, surviving, _ = path.run(removed)
    candidates = [eid for eid in keys if eid != path.seed]
    if len(candidates) > CHECKS:
        candidates = [candidates[i*(len(candidates)-1)//(CHECKS-1)] for i in range(CHECKS)]
    influence = []
    for eid in candidates:
        store._check_cancel(cancelled)
        p, remaining, _ = path.run({eid})
        influence.append(dict(event_id=eid, delta=round(p-initial, 6), lost=total-remaining))
    influence.sort(key=lambda x: (-abs(x["delta"]), -x["lost"], x["event_id"]))

    # Monte Carlo only perturbs the original observation graph. It measures
    # sensitivity to independent missing links, not correctness of the model.
    rng = Random(int(observed.token("scenario/1", sorted(path.edges), path.seed)[:16], 16))
    values = []
    retained = 0
    for i in range(samples):
        if i % 8 == 0:
            store._check_cancel(cancelled)
        p, count, _ = path.run(set(), rng=rng, loss=loss)
        values.append(p)
        retained += count-1
    values.sort()
    stability = retained/((total-1)*samples) if total>1 else 1
    summary = ("假设参数只衡量证据链支持度，不能作为攻击概率。区间是随机丢边实验的第 5 至 95 百分位。"
               if zh else "Illustrative evidence support only. Not an attack probability. "
                          "The interval spans the 5th to 95th percentiles under random link loss.")
    if not path.edges:
        summary += (" 当前图没有可测试的边，保留率只表示起点仍在。" if zh else
                    " No edges to perturb. Retention only means the seed remains visible.")
    limited = path.limited or total-1>CHECKS
    if limited:
        summary += (" 图或逐条排除实验已限量。" if zh else " Graph or individual withdrawals were capped.")
    return dict(summary=summary, prior=prior, loss=loss, samples=samples, persistence=PERSISTENCE,
                emissions=EMISSION, posterior=round(initial, 6), alternative=round(1-initial, 6),
                intervened=round(intervened, 6), stability=round(stability, 6),
                interval=[round(values[ceil(q*samples)-1], 6) for q in (.05, .95)],
                events=total, links=len(path.edges), retained=surviving, tested=len(candidates),
                evolution=evolution, influence=influence, limited=limited)
