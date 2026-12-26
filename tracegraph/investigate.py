"""Bounded, read-only assistant retrieval. The model cannot issue a query."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import re

from .graph import COLUMNS

DATE = re.compile(r"(?<!\d)(\d{4}-\d\d-\d\d)(?!\d)")
CLOCK = re.compile(r"(?<![\d:])(\d{1,2}):(\d\d)(?::(\d\d))?(?!\d)\s*(am|pm)?", re.I)
AMPM = re.compile(r"(?<![\d:])(\d{1,2})\s*(am|pm)\b", re.I)
CHINESE = re.compile(r"(上午|下午|晚上|凌晨|早上)?([零一二两三四五六七八九十\d]{1,3})[点时](?:(\d\d?)分|半)?")
FILTER = re.compile(r'\b(host|actor|object|op|kind|account|event)\s*=\s*(?:"([^"]+)"|([^\s,，。？?"]+))', re.I)
EPOCH = date(1970, 1, 1)
DAY = 86_400_000_000
BUDGET = 1000
GAPS = {
    "partial": ("返回范围已截断。", "The result is truncated."),
    "uncertain_time": ("观测时间存在误差或边界重叠。", "Timestamps or window boundaries are uncertain."),
    "unresolved": ("部分记录有未解决的证据缺口。", "Some observations have unresolved evidence gaps."),
    "candidate": ("进程顺序只是一种候选解释。", "Process order supports only a candidate explanation."),
    "absent": ("范围内无匹配记录，无法排除其他时间或来源。", "No matches. Other time ranges or sources remain possible."),
    "no_anchor": ("原查询起点不在新范围内。", "The original seed is outside this scope."),
    "filter_limit": ("标识过滤只检查了有限的记录。", "Entity matching covered only the bounded sample."),
}


def _hour(word):
    if word.isdecimal():
        return int(word)
    digits = "零一二三四五六七八九"
    word = word.replace("两", "二")
    if "十" in word:
        a, b = word.split("十")
        return (digits.index(a) if a else 1) * 10 + (digits.index(b) if b else 0)
    if len(word) == 1:
        return digits.index(word)
    raise ValueError("INVALID_WINDOW")


def window(question, params, seed_time):
    """Absolute UTC half-open bounds take precedence over a natural language date."""
    low, high = params.get('start'), params.get('end')
    if low is not None or high is not None:
        if any(n is not None and (type(n) is not int or abs(n) >= 2**63) for n in (low, high)):
            raise ValueError("INVALID_WINDOW")
        if low is not None and high is not None and high <= low:
            raise ValueError("INVALID_WINDOW")
        return low, high
    try:
        s = FILTER.sub("", question)
        dates = [(date.fromisoformat(x) - EPOCH).days for x in DATE.findall(s)]
        today = datetime.now(timezone.utc).date()
        if re.search(r"昨天|昨日|\byesterday\b", s, re.I):
            dates.append((today - timedelta(days=1) - EPOCH).days)
        elif re.search(r"今天|今日|\btoday\b", s, re.I):
            dates.append((today - EPOCH).days)
        times = []
        s = AMPM.sub(r"\1:00\2", s)
        for hour, m, sec, suffix in CLOCK.findall(s):
            h = int(hour)
            if suffix:
                if not 1 <= h <= 12:
                    raise ValueError
                h = h % 12 + 12 * (suffix.lower() == "pm")
            times.append((h, int(m), int(sec or 0)))
        anchor = ""
        for match in CHINESE.finditer(s):
            ampm, number, minute = match.groups()
            anchor = ampm or anchor
            h = _hour(number)
            if anchor and not 1 <= h <= 12:
                raise ValueError
            if anchor in ("下午", "晚上") and h < 12:
                h += 12
            if anchor == "凌晨" and h == 12:
                h = 0
            times.append((h, 30 if "半" in match[0] else int(minute or 0), 0))
        if len(dates) > 2 or len(times) not in (0, 2):
            raise ValueError
        if not times and not dates:
            return None, None
        if times and (re.search(r"\+\d\d:\d\d|UTC[+-]|GMT[+-]|\b(?:AEST|AEDT|PST|CET|EST)\b", s, re.I)
                      or any(h >= 24 or m >= 60 or sec >= 60 for h, m, sec in times)):
            raise ValueError
        first = dates[0] if dates else seed_time // DAY
        last = dates[-1] if dates else first
        if times:
            left, right = [(h * 3600 + m * 60 + sec) * 1_000_000 for h, m, sec in times]
            low, high = first * DAY + left, last * DAY + right
        else:
            low, high = first * DAY, (last + 1) * DAY
        if high <= low or low < -(2**63) or high >= 2**63:
            raise ValueError
        return low, high
    except (ValueError, OverflowError):
        raise ValueError("INVALID_WINDOW") from None


def _metadata(events, db):
    if db is None:
        return
    ids = list(events)
    for offset in range(0, len(ids), 300):
        subset = ids[offset:offset+300]
        marks = ",".join("?" for _ in subset)
        for key, data in db.execute(f"SELECT id,meta FROM events WHERE id IN ({marks})", subset):
            events[key]["meta"] = data
            info = json.loads(data)
            if isinstance(info.get("principal"), str) and info["principal"]:
                events[key]["account"] = info["principal"]
                events[key]["namespace"] = info.get("scope") or events[key]["host"]


def retrieve(trace, params, query, db, model_filter=None):
    search = params.get("snapshot_search", False)
    if type(search) is not bool or (search and db is None):
        raise ValueError("INVALID_SCOPE")
    seed = next(row for row in trace["events"] if row["id"] == query["seed"])
    low, high = window(params["question"], params, seed["t"])
    filters = [(key.lower(), value or token) for key, value, token in FILTER.findall(params["question"])]
    if model_filter and not filters:
        filters.append(model_filter)
    if len(filters) > 12:
        raise ValueError("INVALID_FILTER")
    low_cmp = -(2**63) if low is None else low
    high_cmp = 2**63-1 if high is None else high
    if search:
        # Fixed projection and bound parameters. An assistant never receives a SQL interface.
        terms = ["t >= ?", "t < ?"]
        args = [low_cmp, high_cmp]
        for key, value in filters:
            field = {"event": "id", "host": "host", "actor": "actor", "object": "object",
                     "op": "op", "kind": "kind"}.get(key)
            if field:
                terms.append(field + " = ?")
                args.append(value)
        sql = f"SELECT {COLUMNS} FROM events WHERE " + " AND ".join(terms) + " ORDER BY t,id LIMIT ?"
        items = [dict(row) for row in db.execute(sql, (*args, BUDGET + 1))]
        limited = len(items) > BUDGET
        rows = {row["id"]: row for row in items[:BUDGET]}
    else:
        limited = trace["truncated"]
        rows = {e["id"]: dict(e) for e in trace["events"] if e["t"] >= low_cmp and e["t"] < high_cmp}
    _metadata(rows, db)
    for key, value in filters:
        field = "id" if key == "event" else key
        rows = {k: e for k, e in rows.items() if e.get(field) == value}
    # A window contains only entire closed observation intervals. An observation
    # centered in the window but straddling its boundary is counted separately.
    uncertain = [key for key, e in rows.items() if e["lo"] < low_cmp or e["hi"] >= high_cmp]
    for key in uncertain:
        del rows[key]
    if search:
        issues, links = [], []
        # Incoming edges only. Both endpoints must be in the sample.
        for key in rows:
            issues.extend(f"{code}:{key}" for code, in db.execute(
                "SELECT code FROM issues WHERE event_id=? ORDER BY code", (key,)))
            for src, kind in db.execute("SELECT src,kind FROM edges WHERE dst=? ORDER BY src,kind", (key,)):
                if src in rows and not (kind == 'actor' and query.get('strict')):
                    if len(links) >= 6000:
                        limited = True
                        break
                    links.append([src, key, kind])
        context = []
    else:
        context = trace["context"] if not filters and low is None and high is None else []
        keys = set(rows) | {e['id'] for e in context}
        links = [[a, b, k] for a, b, k in trace["links"] if a in keys and b in keys]
        issues = [x for x in trace["issues"] if x.split(":", 1)[1] in rows]
    gaps = []
    if limited:
        gaps.append("partial")
        if search and any(k == "account" for k, _ in filters):
            gaps.append("filter_limit")
    if not rows:
        gaps.append("absent")
    if issues:
        gaps.append("unresolved")
    if uncertain or any(e["lo"] != e["hi"] for e in rows.values()) or (not search and trace.get("boundaries")):
        gaps.append("uncertain_time")
    if any(kind == "actor" for _, _, kind in links):
        gaps.append("candidate")
    if seed["id"] not in rows:
        gaps.append("no_anchor")
    entities = dict(
        hosts=len({e["host"] for e in rows.values() if e["host"]}),
        actors=len({(e["kind"], e["host"], e["actor"]) for e in rows.values() if e["actor"]}),
        objects=len({(e["kind"], e["host"], e["object"]) for e in rows.values() if e["object"]}),
        accounts=len({(str(e["namespace"]), e["account"]) for e in rows.values() if e.get("account")}))
    subset = dict(events=list(rows.values()), links=links, context=context, issues=issues,
                  truncated=limited)
    stats = dict(scope=dict(total=len(rows), start=low, end=high, truncated=limited,
                            source="snapshot" if search else "query", boundary_excluded=len(uncertain),
                            filter_fields=[key for key, _ in filters]),
                 entities=entities, gaps=gaps, candidates=sum(k == "actor" for _, _, k in links),
                 relationships=len(links), unresolved=len(issues),
                 operations=dict(Counter(r["op"] for r in rows.values())))
    stats["confidence"] = dict(observed=len(rows), inferred=len(links)-stats["candidates"],
                               candidate=stats["candidates"],
                               status="no_data" if not rows else "limited" if gaps else "observed")
    return subset, stats


def review(db, subset):
    """Explain each review cue using the same bounded local rules and baseline as Analyze."""
    from . import analytics, analytics_sigma
    events = {r["id"]: r for r in subset["events"]}
    if not events or db is None:
        return []
    gaps = {p.split(":", 1)[1] for p in subset["issues"]}
    links = [link for link in subset["links"] if link[0] in events and link[1] in events]
    rules = analytics_sigma.compile_rules()
    hits = [hit for row in events.values() for hit in analytics_sigma.findings(row, rules)]
    rankings = analytics._ranking(db, events, links, gaps, hits, False)
    return [r for r in rankings if r["score"]]


def redacted_brief(result):
    """Aggregate allowlist. No generated prose, metadata, identifiers or raw timestamps."""
    def count(n):
        if type(n) is not int or not 0 <= n <= 1_000_000:
            raise ValueError("INVALID_SUMMARY")
        return n

    total = count(result["scope"]["total"])
    h, a, o, u = (count(result["entities"][k]) for k in ("hosts", "actors", "objects", "accounts"))
    c = count(result["candidates"])
    e = count(result["relationships"])
    unresolved = count(result["unresolved"])
    actions = result["operations"]
    reads = count(actions.get("read", 0))
    writes = count(actions.get("partial", 0)) + count(actions.get("replace", 0))
    alerts = count(actions.get("alert", 0))
    gaps = [v for k, v in GAPS.items() if k in result["gaps"]]
    zh = (f"已检查 {total} 条观测，涵盖 {h} 个主机标识、{a} 个执行实体、{o} 个对象及 {u} 个账户标识。"
          f"其中有 {reads} 次读取、{writes} 次写入和 {alerts} 条告警。"
          f"范围内有 {e} 条关系，其中 {c} 条仅依据进程顺序，另有 {unresolved} 条缺口提示。"
          + "".join(g[0] for g in gaps) + "应核对来源、采集覆盖和时间误差。现有记录不足以单独证明归属或内容传输。")
    en = (f"Reviewed {total} observations covering {h} host identifiers, {a} actors, {o} objects and "
          f"{u} account identifiers. Found {reads} reads, {writes} writes and {alerts} alerts. "
          f"Of {e} relationships, {c} rely on process order. There are {unresolved} unresolved flags. "
          + "".join(g[1] + " " for g in gaps)
          + "Check source coverage and clock uncertainty. These observations alone cannot prove attribution or content transfer.")
    return dict(zh=zh, en=en)
