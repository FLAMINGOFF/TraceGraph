"""Private, evidence-bound questions. Optional local inference selects facts, never writes claims."""
from __future__ import annotations

from collections import Counter, defaultdict
import http.client
import json
import os
import re
from math import log

from .investigate import FILTER, GAPS, redacted_brief, retrieve, review

# Narrow intents keep free-text model output out of evidence and reports.
PRIORITIES = ("chronological", "latest", "flagged", "ambiguous")
FIELDS = ("none", "host", "actor", "object", "account", "event", "kind", "op")
EXAMPLES = {
    "review": ("abnormal anomaly unusual anomalies alerts alerts review warnings",
               "异常 告警 风险 审查 待查 审核 可疑"),
    "identity": ("account identity identities principal login authentication",
                 "账号 账户 登录 身份 谁 认证"),
    "network": ("connect network sent received network flow traffic remote host IP address",
                "网络 网络连接 远程 发送 接收 通信 跨主机 连到哪里"),
    "file": ("read write file input output accessed modified documents overwritten file version",
             "文件 读取 写入 访问 修改 覆盖 版本 文档"),
    "process": ("which process was started created parent child process identity",
                "启动 进程 创建 父子进程 进程树"),
    "gap": ("what is unknown missing uncertain evidence gaps candidate confidence conflicts unreliable",
            "未知 缺失 缺少 证据不足 不能确定 候选 不确定 可信度 缺口 冲突"),
    "timeline": ("first last summary timeline events investigation chain when sequence happened",
                 "时间线 总结 概述 事件链 最早 最晚 顺序 经过 发生了什么"),
    "cause": ("trace source upstream origin why root cause provenance dependencies prior evidence",
              "原因 上游 溯源 来源 依赖 追溯 起因 哪里来"),
    "impact": ("impact downstream effect afterwards affected influence later changes",
               "下游 影响 之后 后续 扩散 波及"),
}


def _tokens(s):
    return (
        re.findall(r"[a-z]+", s.lower()) + re.findall(r"(?=([\u3400-\u9fff]{2}))", s))


def _intent(question):
    question = FILTER.sub(" ", question)
    if re.search(r"异常|告警|可疑|\b(?:anomal(?:y|ies)|unusual|alerts?|suspicious)\b", question, re.I):
        return "review"
    docs = {k: Counter(_tokens(' '.join(ex))) for k, ex in EXAMPLES.items()}
    words = _tokens(question)
    hits = Counter()
    for w in words:
        count = sum(w in d for d in docs.values())
        if not count:
            continue
        for label,d in docs.items():
            if w in d:
                hits[label] += log((1+len(docs)) / count) * (1+log(d[w]))
    return hits.most_common(1)[0][0] if hits else "timeline"


def _local(question, name):
    """Opt-in Ollama on a fixed loopback address, no proxy or redirects. No event or log is sent."""
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=15)
    try:
        message = dict(model=name, stream=False, options={"temperature": 0, "num_predict": 96},
                       format={"type": "object", "additionalProperties": False,
                               "properties": {"topic": {"type": "string", "enum": list(EXAMPLES)},
                                              "priority": {"type": "string", "enum": list(PRIORITIES)},
                                              "field": {"type": "string", "enum": list(FIELDS)},
                                              "literal": {"type": "string", "maxLength": 128}},
                               "required": ["topic", "priority"]},
                       system=("Plan a local evidence search. Choose a topic and how to rank citations. "
                               "Use review and flagged for anomalies, identity for accounts, ambiguous "
                               "for time conflicts, latest for recent observations. If there is exactly "
                               "one explicit identifier, optionally select a field and copy the literal "
                               "identifier verbatim. Never infer an identifier. Return JSON only."),
                       prompt=question)
        conn.request("POST","/api/generate",json.dumps(message), {"Content-Type":"application/json"})
        r = conn.getresponse()
        if r.status != 200:
            return None
        plan = json.loads(json.loads(r.read(65536))["response"])
        if not isinstance(plan, dict) or plan.keys() - {"topic", "priority", "field", "literal"}:
            return None
        topic = plan["topic"]
        priority = plan.get("priority", "chronological")
        field, literal = plan.get("field", "none"), plan.get("literal", "")
        if field not in FIELDS or not isinstance(literal, str):
            return None
        if field != "none" and (not literal.strip() or literal not in question or len(literal) > 128):
            return None
        if isinstance(topic, str) and topic in EXAMPLES and priority in PRIORITIES:
            return topic, priority, (field, literal) if field != "none" else None
        return None
    except (OSError, ValueError, TypeError, KeyError, RecursionError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def answer(trace, params, query, db=None, *, checked_plan=None):
    question = params.get("question")
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 2048:
        raise ValueError("INVALID_QUESTION")
    if type(params.get('model',False)) is not bool:
        raise ValueError("INVALID_MODEL")
    name = os.environ.get("TRACEGRAPH_MODEL", "")
    enabled = bool(re.fullmatch(r"[\w./:-]{1,128}", name))
    if name.lower().endswith(('cloud', '-cloud')):
        enabled = False
    plan = _local(question, name) if params.get('model') and enabled else checked_plan
    mode = 'local' if plan else 'offline'
    topic, priority, model_filter = plan or (_intent(question), "chronological", None)
    trace, stats = retrieve(trace, params, query, db, model_filter)
    if not plan and topic == "review":
        priority = "flagged"
    elif not plan and re.search(r"最近|最新|latest|recent", question, re.I):
        priority = "latest"
    zh = params.get('language','zh') != 'en'
    rows = trace['events']
    links = trace['links']
    anchor = query['seed']
    ask = question.casefold()
    # Match explicit identifiers locally, with word boundaries for short IDs.
    specific = [e['id'] for e in rows if any(
        value and 2 <= len(value) <= len(ask) and re.search(r'(?<!\w)'+re.escape(value.casefold())+r'(?!\w)',ask)
        for value in (e['origin_id'],e['id'],e['object'],e['actor'],e['host']))]
    if topic in ('cause','impact') and len(specific)==1:
        anchor = specific[0]
    candidates = sum(k=="actor" for a,b,k in links)
    scores = {}
    if not rows:
        refs = []
        text = GAPS["absent"][0 if zh else 1]
    elif topic == "review":
        cues = review(db, trace)
        scores = {r["event_id"]: r["score"] for r in cues}
        affected = {p.split(":", 1)[1] for p in trace["issues"]}
        refs = [e["id"] for e in rows if e["op"] == "alert" or e["id"] in affected or e["id"] in scores]
        alerts = stats["operations"].get("alert", 0)
        stats["review"] = cues[:24]
        hits = sum("rule_match" in entry["reasons"] for entry in cues)
        rare = sum("rare_operation" in entry["reasons"] or "burst" in entry["reasons"] for entry in cues)
        text = (f"范围内有 {alerts} 条告警，{hits} 条记录命中内置规则，{rare} 条存在罕见操作或突发活动。"
                f"合并图中高连接节点和证据缺口后，共 {len(refs)} 条记录需要复核。线索本身不能证明异常行为。"
                if zh else f"{alerts} alerts, {hits} records matched built-in rules, {rare} rare or burst observations. "
                f"Including graph hubs and evidence gaps, {len(refs)} records need review. "
                "These cues alone do not establish unusual behavior.")
    elif topic == "identity":
        refs = [e["id"] for e in rows if e.get("account") or e["op"] == "auth"]
        count = stats["entities"]["accounts"]
        text = (f"找到 {len(refs)} 条身份相关观测，含 {count} 个有范围标识的账户。账户不能证明个人身份。"
                if zh else f"{len(refs)} identity observations with {count} scoped accounts. "
                "An account does not establish a person's identity.")
    elif topic in ("network","file","process"):
        kinds = {'network':{'flow','send','receive','bro','alert','dns'},
                 'file':{'read','partial','replace','file'},'process':{'create'}}[topic]
        relevant = [e for e in rows if e["op"] in kinds and (not specific or e["id"] in specific)]
        refs = [e['id'] for e in relevant]
        total = len(refs)
        hosts = len({e['host'] for e in relevant})
        category = dict(network="网络观测", file="文件操作", process="进程创建")[topic]
        text = (f"本次查询包含 {total} 条匹配的{category}记录，涉及 {hosts} 个主机标识。"
                if zh else f"{total} matching {topic} records across {hosts} host identifiers in this query.")
        if topic == 'network':
            text += " 连接记录不能证明文件已传输。" if zh else " Connectivity alone cannot prove file transfer."
    elif topic == "gap":
        refs = [p.split(':',1)[1] for p in trace["issues"]]
        refs += [key for a,b,k in links if k=="actor" for key in (a,b)]
        count = len(trace['issues'])
        text = (f"有 {count} 条不确定性提示和 {candidates} 条进程候选关系。日志可能不完整，先核对时间与原始记录。"
                if zh else f"{count} uncertainty flags and {candidates} process candidates. Check clocks and source coverage.")
    elif topic in ("cause", "impact") and anchor not in {e["id"] for e in rows}:
        text = GAPS["no_anchor"][0 if zh else 1]
        refs = []
    elif topic in ('cause','impact'):
        adjacent = defaultdict(list)
        for src, dst, kind in links:
            a, b = (dst, src) if topic == "cause" else (src, dst)
            adjacent[a].append((b, kind))
        found, frontier, weak = {anchor}, [anchor], 0
        while frontier:
            cur = frontier.pop()
            for b, k in adjacent[cur]:
                weak += int(k=='actor')
                if b not in found:
                    found.add(b)
                    frontier.append(b)
        refs = [e['id'] for e in rows+trace['context'] if e['id'] in found and e['id'] != anchor]
        side = '上游' if topic=='cause' else '下游'
        text = (f"在当前图内可达 {len(refs)} 条{side}记录，涉及 {weak} 条进程候选关系。可达性无法单独证明因果。"
                if zh else f"{len(refs)} reachable {'upstream' if topic=='cause' else 'downstream'} records, "
                           f"{weak} candidate process links. Reachability alone cannot prove causation.")
        refs = [anchor]+refs
    else:
        refs = specific or [e["id"] for e in rows]
        elapsed = (rows[-1]["t"]-rows[0]["t"])/1_000_000
        text = (f"本次查询在 {elapsed:g} 秒内包含 {len(rows)} 条事件、{len(links)} 条关系，其中 {candidates} 条为进程候选。"
                if zh else f"{len(rows)} events across {elapsed:g} seconds, {len(links)} links including "
                           f"{candidates} process candidates.")
    if trace["truncated"]:
        text += " 结果已截断，请扩大预算后再判断。" if zh else " Results are truncated. Expand the budget."
    if model_filter and stats["scope"]["filter_fields"] == [model_filter[0]]:
        text += (" 已按模型识别的标识过滤。" if zh else " Filtered by an identifier selected by the model.")
    if stats["scope"]["source"] == "snapshot":
        text = ("快照检索。 " if zh else "Snapshot search. ") + text
    if "uncertain_time" in stats["gaps"]:
        text += " " + GAPS["uncertain_time"][0 if zh else 1]
    by_id = {e["id"]: e for e in rows + trace["context"]}
    issues = {p.split(":", 1)[1] for p in trace["issues"]}

    def order(key):
        row = by_id[key]
        if priority == "latest":
            return -row["t"], key
        if priority == "flagged":
            return (row["op"] != "alert", -scores.get(key, 0), key not in issues, row["t"], key)
        if priority == "ambiguous":
            return (row["lo"] == row["hi"], key not in issues, row["t"], key)
        return row["t"], key

    citations = sorted(set(refs) & by_id.keys(), key=order)[:12]
    timeline = [dict(event_id=e["id"], t=e["t"], op=e["op"], host=e["host"], actor=e["actor"],
                     object=e["object"], account=e.get("account"))
                for e in rows[:64]]
    return dict(answer=text, citations=citations, mode=mode, available=enabled, topic=topic,
                priority=priority, brief=redacted_brief(stats), timeline=timeline,
                timeline_limited=len(rows) > 64, **stats)
