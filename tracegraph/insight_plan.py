"""Exact cover of missing-evidence questions, plus a shortest observable path."""
from __future__ import annotations

from collections import defaultdict, deque
from itertools import combinations
from math import log2

from . import store
from .insight_causal import Scenario, _fraction

# A positive outcome means a check corroborates continuity. These conditional
# probabilities are scenario parameters, not data-derived precision estimates.
# Columns are adequate evidence / missing observation / conflicting observations.
CHECKS = (
    ("source", "原始记录与解析", "Original records and parsing",
     "核对原件摘要、来源行及解析版本，检查被隔离的记录。", "Check source hashes, original rows, parser versions and quarantines.",
     "origin parsing", (.97, .41, .20)),
    ("clock", "时钟与同步", "Clock alignment",
     "对照同期校时日志与时间误差范围，检查时间区间重叠。", "Compare clock logs and uncertainty bounds for overlapping intervals.",
     "clock conflict", (.90, .61, .14)),
    ("process", "进程实例与文件操作", "Process instances and file operations",
     "查找进程创建、退出与对象审计。相同进程先后操作仍不能证明内容转移。",
     "Review creation, exit and object audit records. Process order alone cannot establish content transfer.",
     "process dependency object", (.94, .23, .45)),
    ("version", "文件版本记录", "File versions",
     "对照写入前后的版本清单与内容摘要，区分完整替换及局部写入。",
     "Compare version inventories and digests across writes. Distinguish replacement from partial writes.",
     "object version conflict", (.91, .32, .13)),
    ("mapping", "端点与传感器映射", "Endpoint and sensor mapping",
     "检查同一范围的双端观测、传感器代号和映射的唯一性。",
     "Check both endpoint records, sensor identity and uniqueness of mapping within the same scope.",
     "mapping flow", (.88, .17, .40)),
    ("capture", "传感器与采集状态", "Sensor and collector status",
     "核对采集器心跳、流量方向与中断记录。业务空闲也会产生静默。",
     "Review collector health, flow direction and interruptions. Idle periods can also produce silence.",
     "flow silence", (.95, .10, .63)),
    ("archive", "历史留存范围", "Archived coverage",
     "检查授权归档是否包含所需日期、主机与更早的版本记录。",
     "Check authorized archives for date and host coverage and earlier versions.",
     "silence scope version", (.92, .19, .75)),
    ("lineage", "应用级数据血缘", "Application lineage",
     "在应用审计中复核输入输出标识、事务编号与版本摘要，排除并发任务的独立写入。",
     "Review input/output IDs, transaction IDs and version digests for unrelated concurrent writes.",
     "dependency version", (.93, .38, .06)),
)
NEEDS = {
    "ambiguous_actor": "process clock", "ambiguous_version": "version conflict clock",
    "ambiguous_creation": "process clock", "duplicate_instance": "process conflict",
    "ambiguous_bridge": "mapping conflict", "ambiguous_flow": "flow conflict",
    "clock_conflict": "flow clock", "missing_version": "version", "partial_version": "version object",
    "missing_bridge": "mapping", "incomplete_flow": "flow", "unmatched_flow": "flow mapping",
    "direction_unknown": "flow", "missing_actor": "process", "missing_object": "object",
    "unknown_action": "parsing", "id_conflict": "parsing conflict", "rejected": "parsing",
    "interval": "silence", "bounded": "scope",
}


def _entropy(weights):
    return -sum(w*log2(w) for w in weights if w)


def gain(weights, checks):
    """Mutual information with all binary outcomes, conditioned on one latent state."""
    def expected(p, remaining):
        if not remaining:
            return _entropy(p)
        nxt, *tail = remaining
        value = 0.
        for positive in (False, True):
            joint = [w*(v if positive else 1-v) for w, v in zip(p, nxt)]
            mass = sum(joint)
            if mass:
                value += mass*expected([w/mass for w in joint], tail)
        return value
    return max(0., _entropy(weights) - expected(weights, list(checks)))


def minimum(needs, options, weights, cancelled):
    """First minimize check count, then maximize joint information, then sort by ID."""
    candidates = sorted(options)
    for n in range(len(candidates)+1):
        best = None
        for names in combinations(candidates, n):
            store._check_cancel(cancelled)
            if set().union(*(options[k][0] for k in names)) >= needs:
                score = gain(weights, [options[k][1] for k in names])
                if best is None or score > best[0]:
                    best = score, names
        if best is not None:
            return best
    raise ValueError("INCOMPLETE_CHECKS")


def witness(trace, query):
    """Shortest hop count to a most distant reachable event inside the selected subgraph."""
    seed = query["seed"]
    scope = {r["id"] for r in trace["events"]}
    adj = defaultdict(list)
    for a, b, kind in trace["links"]:
        if a in scope and b in scope:
            if query.get("direction") != "forward":
                a, b = b, a
            adj[a].append((kind == "actor", b))
    queue, prev = deque([seed]), {seed: (None, False)}
    while queue:
        current = queue.popleft()
        for weak, other in sorted(adj[current]):
            if other not in prev:
                prev[other] = (current, weak)
                queue.append(other)
    route, candidates = [], 0
    while current is not None:
        route.append(current)
        current, weak = prev[current]
        candidates += weak
    return route[::-1], candidates


def recommend(trace, query, params, coverage, zh, cancelled):
    prior = _fraction(params.get("prior", .5), .01, .99)
    path = Scenario(trace, query, prior)
    support = path.run(set())[0]
    evidence = {r["id"]: r for r in trace["events"]}
    concerns = defaultdict(set)
    # Track questions rather than independent copies of the same flag.
    concerns["origin"].add(query["seed"])
    for finding in coverage["findings"]:
        for category in NEEDS.get(finding["code"], "parsing").split():
            concerns[category].update(k for k in finding["refs"] if k in evidence)
    for src, dst, kind in trace["links"]:
        if kind == "actor":
            concerns["dependency"].update({src, dst} & evidence.keys())
    if trace["truncated"] or trace["boundaries"] or coverage["limited"]:
        concerns["scope"].add(query["seed"])
    # Conditional on weak support, split remaining mass with Laplace smoothing.
    conflict = (coverage["conflicts"] + 1)/(coverage["conflicts"] + coverage["gaps"] + 2)
    weights = (support, (1-support)*(1-conflict), (1-support)*conflict)
    hypotheses = [dict(name=name[int(not zh)], weight=round(w, 6)) for name, w in zip((
        ("证据支持连续性", "Consistent evidence"), ("观测缺失", "Missing observation"),
        ("观测相互冲突", "Conflicting evidence")), weights)]
    choices, rows = {}, []
    for code, cn, en, detail, note, tags, likelihood in CHECKS:
        relevant = set(tags.split()) & concerns.keys()
        if not relevant:
            continue
        choices[code] = relevant, likelihood
        keys = set().union(*(concerns[t] for t in relevant))
        events = sorted((evidence[k] for k in keys), key=lambda e: (e["lo"], e["id"]))
        # Times describe where to start reviewing existing evidence. No artificial
        # extension of a recorded interval is inserted into the timeline.
        start = min(e["lo"] for e in events or evidence.values())
        end = max(e["hi"] for e in events or evidence.values())
        values = [gain(weights, [likelihood])]
        for offset in (-.10, 0., .10):
            p = max(.01, min(.99, support+offset))
            values.append(gain((p, (1-p)*(1-conflict), (1-p)*conflict), [likelihood]))
        rows.append(dict(id=code, name=cn if zh else en, detail=detail if zh else note,
                         covers=sorted(relevant), gain=round(gain(weights, [likelihood]), 6),
                         conditions=likelihood, sensitivity=[round(min(values), 6), round(max(values), 6)],
                         refs=[e["id"] for e in events[:8]], start=start, end=end))
    rows.sort(key=lambda r: (-r["gain"], r["id"]))
    score, chosen = minimum(set(concerns), choices, weights, cancelled)
    route, candidates = witness(trace, query)
    summary = (f"最少 {len(chosen)} 类核查覆盖当前 {len(concerns)} 个问题类别。"
               f"图内最远端点的最短路径含 {candidates} 条进程候选边。信息增益取决于假设，不保证核查结果。" if zh else
               f"{len(chosen)} check types cover {len(concerns)} question types. The shortest path to a farthest "
               f"endpoint contains {candidates} process-order candidates. Gains depend on assumed likelihoods.")
    return dict(summary=summary, limited=bool(coverage["limited"] or path.limited or trace["truncated"]),
                needs=len(concerns), optimal=True, selected=list(chosen), checks=rows, hypotheses=hypotheses,
                joint_gain=round(score, 6), entropy=round(_entropy(weights), 6), witness=route, candidates=candidates)
