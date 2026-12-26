"""Read-only investigator roles. A model may prioritize one bounded line of inquiry."""
from __future__ import annotations

from collections import defaultdict, deque
import json
import re

from . import assistant, observed, store
from .adapters import canonical
from .insight_agent import _advice, _review, _verify
from .insight_cloud import PROVIDERS, _raw

NAMES = {
    "timeline": ("时间线", "Timeline"), "evidence": ("原件核对", "Evidence"),
    "graph": ("依赖图", "Graph"), "identity": ("身份范围", "Identity"),
    "cloud": ("云审计", "Cloud"), "hypothesis": ("竞争解释", "Hypotheses"),
    "critic": ("反证与引用", "Critic"), "privacy": ("隐私检查", "Privacy"),
    "report": ("调查报告", "Report"),
}
PRIVATE = re.compile(r"\b\S+@\S+\.\w+|\b(?:\d{1,3}\.){3}\d{1,3}\b|[A-Za-z]:\\|/Users/|/home/|"
                     r"\b(?:password|authorization|api_key|token)\s*[:=]", re.I)


def _reach(data, query, strict):
    seed = query["seed"]
    graph = defaultdict(set)
    keys = {e["id"] for e in data["events"]}
    if seed not in keys:
        return set()
    for a, b, kind in data["links"]:
        if a in keys and b in keys and (not strict or kind != "actor"):
            if query.get("direction") != "forward":
                a, b = b, a
            graph[a].add(b)
    queue, seen = deque([seed]), {seed}
    while queue:
        for nxt in graph[queue.popleft()] - seen:
            queue.append(nxt)
            seen.add(nxt)
    return seen


def assemble(root, case, sid, db, trace, query, params, zh, masked, cancelled):
    question = params.get("question", "证据缺口" if zh else "Evidence gaps")
    draft = params.get("draft", "")
    if (not isinstance(question, str) or not question.strip() or len(question)>2048
            or not isinstance(draft, str) or len(draft)>8192 or "\0" in question+draft):
        raise ValueError("INVALID_QUESTION")
    data, stats = assistant.retrieve(trace, dict(question=question), query, db)
    rows = sorted(data["events"], key=lambda e: (e["lo"], e["id"]))
    ids = {r["id"] for r in rows}
    positions = {e["id"]:i for i, e in enumerate(trace["events"]+trace["context"], 1)}
    agents, limited = [], bool(data["truncated"] or stats["scope"]["boundary_excluded"])
    def t(cn, en):
        return cn if zh else en

    def add(role, detail, refs, status="ok"):
        store._check_cancel(cancelled)
        if not set(refs) <= ids:
            raise ValueError("INVALID_REFERENCE")
        agents.append(dict(role=role, name=t(*NAMES[role]), detail=detail,
                           refs=list(dict.fromkeys(refs))[:6], status=status))

    # No model receives question text, evidence IDs, draft or any entity values.
    topic = assistant._intent(question)
    counters = {k:stats[k] for k in ("relationships", "candidates", "unresolved")}
    counters.update(events=len(rows), topic=topic)
    from .graph_retrieval import Memory
    metrics=[]
    checks, plan = _advice(canonical(counters), params.get("model", False) and not masked, topic, cancelled, metrics)
    priority = plan[1] if plan else "chronological"
    memory=Memory(data,cancelled)
    hits,segments=memory.lookup(question,topic,priority,cancelled)
    limited |= memory.limited
    order = [r["id"] for r in rows]
    issues = {code.split(":",1)[1] for code in data["issues"]}
    if priority == "latest":
        order.reverse()
    elif priority in ("flagged", "ambiguous"):
        order.sort(key=lambda k: k not in issues)

    # Timeline and evidence roles do not rely on ordering inside an overlap.
    high, overlaps, blocks = observed.MIN - 1, [], 0
    for event in rows:
        if event["lo"] <= high:
            overlaps.append(event["id"])
        else:
            blocks += 1
        high = max(high, event["hi"])
    count, hosting = len(rows), stats["entities"]["hosts"]
    add("timeline", t(f"{count} 条观测分成 {blocks} 个可排序时间组，涉及 {hosting} 个主机标识。组内可能同时发生。",
                      f"{count} records form {blocks} ordered groups across {hosting} host names. Within-group order is unresolved."),
        overlaps or order[:1]+order[-1:], "unknown" if not rows else "review" if overlaps else "ok")
    full = _reach(data, query, False)
    strict = _reach(data, query, True)
    affected = [k for k in order if k in full - strict]
    weak = stats["candidates"]
    add("graph", t(f"从起点可达 {len(full)} 条，移除 {weak} 条进程候选关系后仍可达 {len(strict)} 条（含起点）。",
                   f"{len(full)} reachable including the seed, {len(strict)} after removing {weak} process-order candidates."),
        affected or [k for k in order if k in full], "unknown" if not full else "review" if affected else "ok")
    accounts = [r for r in rows if r.get("account") or r["op"]=="auth"]
    n = stats["entities"]["accounts"]
    add("identity", t(f"{len(accounts)} 条身份记录，{n} 个按来源区分的账户。账户本身无法指明操作人。",
                      f"{len(accounts)} identity records and {n} scoped accounts. Accounts alone cannot identify an operator."),
        [r["id"] for r in accounts], "ok" if n else "unknown")
    cloud = [r for r in rows if r["kind"] in PROVIDERS]
    admin = [r["id"] for r in cloud if json.loads(r["meta"]).get("action","").lower().endswith(
        ("policy","policyversion","roleassignments/write","roleassignments/delete","usergroup"))]
    platforms = len({PROVIDERS[e["kind"]] for e in cloud})
    add("cloud", t(f"涉及 {platforms} 个平台，{len(cloud)} 条云端或容器观测，{len(admin)} 条策略相关线索。需另查实际权限。",
                   f"{len(cloud)} cloud or container observations across {platforms} platforms, {len(admin)} policy cues. Check effective permissions separately."),
        admin or [r["id"] for r in cloud], "unknown" if not cloud else "review" if admin else "ok")
    rivals = len(affected)
    if rivals:
        message = t(f"{rivals} 条路径终点依赖进程顺序。数据传递与同一进程独立处理两项任务都能解释该现象。可对照事务编号。",
                    f"{rivals} endpoints depend on process order. Data flow and independent tasks remain compatible. Compare transaction IDs.")
    elif issues:
        message = t("采集缺失和实际活动中断均可能解释缺口。可对照采集器运行记录。",
                    "Missing capture and interrupted activity could both explain gaps. Check collector health.")
    else:
        message = t("当前范围未发现需要进程顺序支撑的路径终点。窗口外的其他输入仍未排除。",
                    "No selected endpoint depends solely on process order. Other inputs outside the selection remain possible.")
    add("hypothesis", message, affected or sorted(issues) or order[:1], "review" if rows else "unknown")

    # Restrict all analyst-supplied citations to the selected subquery.
    restricted = dict(data, context=[], links=[link for link in data["links"] if set(link[:2]) <= ids])
    review, truncated = _review(draft, restricted, zh)
    limited |= truncated
    warnings = sum(x["code"]!="located" for x in review)
    disagreement = (any(c["status"]=="disagree" for c in checks) or
                    len({c["priority"] for c in checks if c.get("priority")})>1)
    model_note = t("模型分类不一致，沿用本地排序。", "Model disagreement. Local order retained.") if disagreement else ""
    add("critic", t(f"{len(issues)} 条记录有未解问题，{warnings} 项草稿表述待复核。可定位的引文仍需核实语义。",
                    f"{len(issues)} unresolved records and {warnings} draft checks. A located citation still requires interpretation.") + model_note,
        [k for x in review for k in x["refs"]] + sorted(issues),
        "review" if warnings or disagreement or issues or weak or limited else "ok")
    risk = len(PRIVATE.findall(question)) + len(PRIVATE.findall(draft))
    add("privacy", t(f"问题或草稿中有 {risk} 处可能敏感的格式。报告不回显这些输入。外部模型未收到原始记录。",
                     f"{risk} possible sensitive patterns in question or draft. Report omits those inputs. No original records sent to models."),
        [], "review" if risk else "ok")

    # Re-open a bounded set of actual source rows, including any referenced bridges.
    keys = {k for agent in agents for k in agent["refs"]}
    keys |= {k for item in review for k in item["refs"]}
    keys.update(item["ref"] for item in hits)
    keys.update(ref for item in segments for ref in item["refs"])
    _verify(db, keys, cancelled)
    verified, capped = _raw(root, case, sid, db, [r for r in rows if r["id"] in keys], cancelled)
    limited |= capped
    add("evidence", t(f"本次引用 {len(keys)} 条，已核对 {len(verified)} 条的原件和行摘要。未核对项需另行复查。",
                      f"Checked original and record digests for {len(verified)} of {len(keys)} cited records. Inspect unchecked items separately."),
        [k for k in order if k in verified], "unknown" if not keys else "review" if capped else "ok")
    agents.insert(1, agents.pop())
    # Summarize with local reference positions only, never arbitrary log text.
    lines = []
    for agent in agents:
        numbers = " ".join(f"[#{positions[k]}]" for k in agent["refs"])
        lines.append(f"{agent['name']} · {agent['detail']} {numbers}".rstrip())
    report = "\n".join(lines)
    summary = t("基于固定查询的九项独立核查。报告中的序号只在原查询中有效，引用不等于归因。",
                "Nine checks on one pinned query. Reference positions are local to that query. Citations do not establish attribution.")
    if limited:
        summary += t(" 数据或核验范围受限。", " Data or verification was limited.")
    add("report", summary, [k for k in order if k in verified],
        "review" if any(a["status"]=="review" for a in agents) or limited else "ok" if rows else "unknown")
    for item in hits:
        item["verified"]=item["ref"] in verified
    retrieval=dict(hits=hits,providers=metrics,segments=segments,limited=memory.limited)
    return dict(agents=agents, checks=checks, retrieval=retrieval, summary=summary, report=report, review=review, limited=bool(limited),
                verified=len(verified), priority=priority, topic=topic, masked=masked,
                audit=observed.token("panel/1",sid,params["run_id"],question,draft,checks,agents,report,review,hits,segments))
