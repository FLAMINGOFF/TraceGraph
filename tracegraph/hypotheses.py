"""Review competing interpretations on a bounded set of original observations."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import json

from . import graph, observed, store
from .history import AUTH
from .cloud import _usable

TITLES = {
    "account": ("Sign-in after failures", "失败后成功登录"),
    "transfer": ("Read followed by send", "读取后发送"),
    "maintenance": ("Routine maintenance", "日常维护"),
    "automation": ("Periodic activity", "周期性活动"),
}
GAPS = {
    "account": ("Verify the account owner and sign-in context independently.",
                "需要独立核对账户所有者和登录背景。"),
    "transfer": ("No content equivalence follows from event order. Review independent content evidence.",
                 "事件先后无法确认传输内容。还需独立的内容证据。"),
    "maintenance": ("Check the change approval and scheduled maintenance window.",
                    "需核对审批记录与维护时间窗口。"),
    "automation": ("Check scheduler records. Regular timing alone cannot identify a job.",
                   "需核对任务计划记录。周期规律无法单独确认任务身份。"),
    "scope": ("No scoped account ID on at least one sign-in.", "部分登录缺少带作用域的账户标识。"),
    "actor": ("At least one read or send lacks a process instance.", "部分读取或发送缺少进程实例。"),
    "missing": ("No matching positive indicator in this selection.", "所选记录没有匹配的支持证据。"),
    "overlap": ("Overlapping time intervals prevent ordering.", "时间区间重叠，无法确定顺序。"),
    "limit": ("Observation selection was capped.", "观测数量已达上限。"),
    "both": ("Some records match indicators on both sides. They are listed separately.",
             "部分记录同时符合两类指标，已单列。"),
}
HORIZON = 30 * 60 * 1_000_000
IMPACT_LIMIT = 48


@dataclass
class Review:
    positive: set = field(default_factory=set)
    negative: set = field(default_factory=set)
    missing: set = field(default_factory=set)
    reasons: dict = field(default_factory=lambda: defaultdict(set))

    def add(self, side, code, *events):
        target = self.positive if side else self.negative
        for event in events:
            target.add(event["id"])
            self.reasons[event["id"]].add(code)

    @property
    def balance(self):
        return len(self.positive) - len(self.negative)


def _sources(db, representatives, sources):
    if not sources:
        return set()
    for source in sources:
        if not store.ID.fullmatch(source) or not db.execute(
                "SELECT 1 FROM sources WHERE source_id=?", (source,)).fetchone():
            raise ValueError("INVALID_SOURCE")
    removed = set()
    for marks, chunk in observed.batch_keys(representatives):
        owners = defaultdict(set)
        for event_id, source in db.execute(
                f"SELECT event_id,source_id FROM observations WHERE event_id IN ({marks}) "
                "AND status IN ('added','duplicate')", chunk):
            owners[event_id].add(source)
        removed.update(event for event, ids in owners.items() if ids <= sources)
    return removed


def _strings(values, limit, length=4096):
    if (not isinstance(values, list) or len(values) > limit
            or any(not isinstance(v, str) or not v.strip() or len(v) > length or "\0" in v for v in values)
            or len(set(values)) != len(values)):
        raise ValueError("INVALID_HYPOTHESIS")
    return values


def _custom(items):
    if not isinstance(items, list) or len(items) > 12:
        raise ValueError("INVALID_HYPOTHESIS")
    mapped = {}
    for n, item in enumerate(items):
        if not isinstance(item, dict) or set(item) - {"title", "support", "against", "gaps"}:
            raise ValueError("INVALID_HYPOTHESIS")
        title, = _strings([item.get("title")], 1, 180)
        positive = set(_strings(item.get("support", []), 128))
        negative = set(_strings(item.get("against", []), 128))
        gaps = _strings(item.get("gaps", []), 20, 400)
        if positive & negative:
            raise ValueError("INVALID_REFERENCE")
        mapped[f"custom-{n+1}"] = (title, positive, negative, gaps)
    return mapped


def _pin(db, rows, params, custom):
    """Pin older explicit references without silently expanding the host/time filter."""
    keys = {e["id"] for e in rows}
    requested = set().union(*(support | against for _, support, against, _ in custom.values()))
    missing = requested - keys
    if not missing:
        return 0
    if len(missing) > 256 or len(rows) + len(missing) > 2000:
        raise ValueError("REFERENCE_LIMIT")
    start, end = params.get("start", observed.MIN), params.get("end", observed.MAX)
    suffix, args = observed.host_filter(params.get("host"))
    added, size = [], 0
    for marks, chunk in observed.batch_keys(missing):
        query = (f"SELECT {graph.COLUMNS},meta FROM events WHERE id IN ({marks}) "
                 f"AND lo>=? AND hi<?{suffix}")
        for row in db.execute(query, (*chunk, start, end, *args)):
            size += sum(len(value) for value in row if isinstance(value, str))
            if size > 500_000:
                raise ValueError("REFERENCE_LIMIT")
            event = dict(row)
            event["meta"] = json.loads(event["meta"])
            added.append(event)
    if len(added) != len(missing):
        raise ValueError("INVALID_REFERENCE")
    rows.extend(added)
    rows.sort(key=lambda e: (e["t"], e["id"]))
    return len(added)


def _ordered(left, right, evidence, predicate):
    if right["lo"] <= left["hi"]:
        evidence.missing.add("overlap")
    elif right["hi"] - left["lo"] <= HORIZON:
        evidence.add(True, predicate, left, right)


def _cadence(entries, evidence):
    for a, b, c in zip(entries, entries[1:], entries[2:]):
        shortest = min(b["lo"] - a["hi"], c["lo"] - b["hi"])
        longest = max(b["hi"] - a["lo"], c["hi"] - b["lo"])
        if shortest <= 0:
            evidence.missing.add("overlap")
        elif longest * 100 <= shortest * 105:
            evidence.add(True, "similar_intervals", a, b, c)
        else:
            # A ratio above two must hold even for the closest possible times.
            if (b["lo"] - a["hi"] > 2 * (c["hi"] - b["lo"])
                    or c["lo"] - b["hi"] > 2 * (b["hi"] - a["lo"])):
                evidence.add(False, "irregular_intervals", a, b, c)


def _review(rows, links, custom, removed):
    current = {r["id"]: r for r in rows if r["id"] not in removed}
    result = {name: Review() for name in TITLES}
    accounts, reads, pending_sends, series = {}, {}, {}, defaultdict(list)
    account, transfer = result["account"], result["transfer"]
    routine = result["maintenance"]
    for e in current.values():
        action, op = e["meta"].get("action"), e["op"]
        actor = observed.actor_key(e)
        if op == "auth":
            principal = observed.principal_key(e)
            if not principal:
                account.missing.add("scope")
            elif AUTH.get(action) == "failed":
                accounts[principal] = e
            elif AUTH.get(action) == "sign_in" and principal in accounts:
                _ordered(accounts.pop(principal), e, account, "failed_then_success")
        elif action == "LOCKOUT" and e["kind"] in ("ad", "evtx"):
            # The target, not the subject that recorded the action, was locked.
            scope = e["meta"].get("scope")
            target = e["meta"].get("resource")
            key = scope, target
            if scope and target and key in accounts:
                failed = accounts[key]
                if failed["hi"] < e["lo"] and e["hi"] - failed["lo"] <= HORIZON:
                    account.add(False, "lockout_after_failure", e)
                    accounts.pop(key)
        if op in ("read", "send"):
            if not actor:
                transfer.missing.add("actor")
            elif op == "read" and _usable(e["object"]):
                if actor in pending_sends:
                    prior = pending_sends.pop(actor)
                    if prior["hi"] < e["lo"] and e["hi"] - prior["lo"] <= HORIZON:
                        transfer.add(False, "send_precedes_first_read", prior, e)
                reads[actor] = e
            elif op == "send" and actor in reads:
                _ordered(reads[actor], e, transfer, "read_then_send")
            elif op == "send":
                pending_sends[actor] = e
        if op == "send" and actor:
            series[("send", actor)].append(e)
        if actor and op in ("replace", "partial", "read") and _usable(e["object"]):
            series[(op, actor, e["object"])].append(e)
        if op == "alert":
            routine.add(False, "alert_requires_review", e)
        if e["kind"] in ("ad", "evtx") and action == "LOCKOUT":
            routine.add(False, "lockout_requires_review", e)
    for src, dst, basis in links:
        if basis == "version" and src in current and dst in current:
            routine.add(True, "known_file_version_read", current[src], current[dst])
    for values in series.values():
        _cadence(values, result["automation"])
    for key, (_, positive, negative, _) in custom.items():
        note = result[key] = Review()
        for event_id in (positive | negative) - removed:
            note.add(event_id in positive, "analyst_reference", current[event_id])
    return result


def evaluate(db, params, cancelled=lambda: False):
    rows, truncated = observed.events(db, params, cancelled)
    language = params.get("language", "en")
    if language not in ("en", "zh"):
        raise ValueError("INVALID_LANGUAGE")
    loc = int(language == "zh")
    custom = _custom(params.get("custom", []))
    pinned = _pin(db, rows, params, custom)
    keys = {e["id"] for e in rows}
    removed = set(_strings(params.get("exclude", []), 256))
    if not removed <= keys:
        raise ValueError("INVALID_REFERENCE")
    sources = set(_strings(params.get("exclude_sources", []), 128, 64))
    removed.update(_sources(db, keys, sources))
    links, _ = observed.projection(db, keys, cancelled)
    initial = _review(rows, links, custom, set())
    after = _review(rows, links, custom, removed) if removed else initial
    # Evaluate individual withdrawals against the selected scenario, rebuilding
    # ordered pairs and periodicity every time. Selection is deterministic.
    matched = set().union(*(v.positive | v.negative for v in after.values()))
    candidates = sorted(matched) + sorted(keys - removed - matched)
    impacts = defaultdict(list)
    for eid in candidates[:IMPACT_LIMIT]:
        store._check_cancel(cancelled)
        projected = _review(rows, links, custom, removed | {eid})
        for name, outcome in projected.items():
            delta = outcome.balance - after[name].balance
            if delta:
                impacts[name].append(dict(event_id=eid, delta=delta))
    cards = []
    for name, review in after.items():
        both = review.positive & review.negative
        pending = set(review.missing)
        if truncated:
            pending.add("limit")
        if not review.positive - both:
            pending.add("missing")
        if both:
            pending.add("both")
        if name in custom:
            title, _, _, gaps = custom[name]
        else:
            title = TITLES[name][loc]
            gaps = [GAPS[name][loc]]
        gaps = gaps + [GAPS[q][loc] for q in sorted(pending)]
        changes = sorted(impacts[name], key=lambda item: (-abs(item["delta"]), item["event_id"]))
        cards.append(dict(id=name, title=title, support=sorted(review.positive - both),
                          against=sorted(review.negative - both), mixed=sorted(both), gaps=gaps,
                          reasons={eid: sorted(why) for eid, why in sorted(review.reasons.items())},
                          balance=review.balance, initial=initial[name].balance, impact=changes))
    return dict(hypotheses=cards, observed=len(rows), pinned=pinned, retained=len(keys - removed), removed=sorted(removed),
                truncated=truncated, impact_truncated=len(candidates) > IMPACT_LIMIT,
                tested=min(len(candidates), IMPACT_LIMIT), interpretation="review_indicators_only")
