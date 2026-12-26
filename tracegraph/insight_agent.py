"""Local investigative plans, graph retrieval and independent citation checks."""
from __future__ import annotations

from collections import deque, defaultdict
import time
import http.client
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re

from . import assistant, consult, observed, store
from .adapters import canonical

# Accept an explicit quoted path query. Ambiguous names never select an endpoint.
PATH = re.compile(r'(?:from|从)\s*["“]([^"”]{1,256})["”]\s*(?:to|到|至)\s*["“]([^"”]{1,256})["”]', re.I)
CITE = re.compile(r"\[([^\[\]\r\n]{1,512})\]")
ORDER = re.compile(r"(?=\[([^\[\]\r\n]{1,512})\]\s*(?:→|->)\s*\[([^\[\]\r\n]{1,512})\])")
CERTAIN = re.compile(r"证实|必然|证明|确实|确定是|毫无疑问|\b(?:definitely|certainly|proves?|confirmed)\b", re.I)
TOPICS = {
    "identity": ("身份", "Identity"), "network": ("网络", "Network"), "file": ("文件", "Files"),
    "process": ("进程", "Process"), "gap": ("缺口", "Gaps"), "timeline": ("时间线", "Timeline"),
    "impact": ("下游", "Downstream"), "cause": ("上游", "Upstream"), "review": ("异常复核", "Review"),
    "path": ("路径查询", "Path query"), "inventory": ("主机与进程", "Hosts and processes"),
}


def _compatible(question, name, backend):
    """Fixed numeric loopback only. Models may suggest a topic and ordering, no tool or evidence access."""
    port = os.getenv("TRACEGRAPH_" + backend.upper() + "_PORT", "8080")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1024 <= int(port) <= 65535:
        return None
    request = dict(model=name, stream=False, max_tokens=96, temperature=0,
                   messages=[{"role":"system", "content":(
                       'Choose the investigation question category. Return only a JSON object with keys '
                       '"topic" and "priority". topic must be one of '+", ".join(assistant.EXAMPLES)+
                       ". priority must be one of "+", ".join(assistant.PRIORITIES)+".")},
                       {"role":"user", "content":question}])
    limit = os.getenv("TRACEGRAPH_AGENT_TIMEOUT", "8")
    if not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 180:
        return None
    connection = http.client.HTTPConnection("127.0.0.1", int(port), timeout=int(limit))
    try:
        connection.request("POST", "/v1/chat/completions", canonical(request).encode(),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            return None
        raw = response.read(65_537)
        if len(raw)>65_536:
            return None
        response_data=json.loads(raw)
        answer = response_data["choices"][0]["message"]["content"]
        usage=response_data.get("usage")
        tokens=usage.get("completion_tokens") if isinstance(usage,dict) else None
        plan = json.loads(answer, object_pairs_hook=store._strict_object)
        if (isinstance(plan, dict) and set(plan)=={"topic", "priority"} and
                plan["topic"] in assistant.EXAMPLES and plan["priority"] in assistant.PRIORITIES):
            return plan["topic"], plan["priority"], tokens if type(tokens)==int and 0<=tokens<=4096 else None
    except (ValueError, TypeError, KeyError, IndexError, OSError, http.client.HTTPException, RecursionError):
        return None
    finally:
        connection.close()
    return None


def _plan(question):
    """Bounded bilingual graph grammar. Explicit filters apply to every sub-question."""
    content = assistant.FILTER.sub("", question)
    wanted = []
    if (re.search(r"主机|\bhosts?\b", content, re.I) and
            re.search(r"进程|\bprocess(?:es)?\b", content, re.I)):
        wanted.append("inventory")
    for topic, pattern in (
            ("cause", r"上游|溯源|\bupstream\b"),
            ("impact", r"下游|后续影响|\bdownstream\b"),
            ("network", r"网络|联网|\bnetwork\b"),
            ("gap", r"缺少|缺失|缺口|证据冲突|\bgaps?\b|missing evidence"),
            ("timeline", r"时间线|时间顺序|\btimeline\b")):
        if re.search(pattern, content, re.I):
            wanted.append(topic)
    return wanted or [assistant._intent(question)]


def _advice(question, enabled, local, cancelled, metrics=None):
    checks = [dict(model="TraceGraph", status="offline", topic=local)]
    if not enabled or local in ("path", "inventory"):
        return checks, None
    budget = os.getenv("TRACEGRAPH_AGENT_BYTES", "8192")
    if not re.fullmatch("[0-9]{1,5}",budget) or not len(question.encode()) <= int(budget) <= 8192:
        checks.append(dict(model="Local", status="unavailable"))
        return checks, None
    config = os.getenv("TRACEGRAPH_AGENT_MODELS", os.getenv("TRACEGRAPH_MODELS", os.getenv("TRACEGRAPH_MODEL", "")))
    engines = list(dict.fromkeys(x.strip() for x in config.split(",") if x.strip()))[:3]
    if not engines:
        checks.append(dict(model="Local", status="unavailable"))
    plans = []
    def ask(item):
        i,spec=item
        start=time.perf_counter()
        engine, name = "ollama", spec
        if spec.startswith(("mlx:", "openai:", "ollama:", "deepseek:", "glm:")):
            engine, name = spec.split(":", 1)
        tag = dict(mlx="MLX", openai="OpenAI compatible", ollama="Ollama", deepseek="DeepSeek", glm="GLM")[engine] + f" {i}"
        plan = None
        if (re.fullmatch(r"[\w./:-]{1,128}", name) and not name.lower().endswith("cloud")
                and "://" not in name and not name.startswith(("/", ".", "-"))):
            plan = assistant._local(question, name) if engine == "ollama" else _compatible(question, name, engine)
        return tag,plan,round((time.perf_counter()-start)*1000,3)
    store._check_cancel(cancelled)
    # Preserve the legacy agent's ordered protocol. Only the aggregate-only
    # panel dispatches concurrent provider requests.
    if metrics is None:
        answers=list(map(ask,enumerate(engines,1)))
    else:
        with ThreadPoolExecutor(max_workers=3) as pool:
            answers=list(pool.map(ask,enumerate(engines,1)))
    for tag,plan,elapsed in answers:
        store._check_cancel(cancelled)
        if plan is not None:
            plans.append(plan)
        if metrics is not None:
            metrics.append(dict(name=tag,elapsed_ms=elapsed,accepted=bool(plan and plan[0]==local),
                                output_tokens=plan[2] if plan and type(plan[2])==int else None))
        status = "unavailable" if plan is None else ("agree" if plan[0] == local else "disagree")
        checks.append(dict(model=tag, status=status, topic=plan[0] if plan else None,
                           priority=plan[1] if plan else None))
    # Even unanimous suggestions cannot change the user's filters or query scope.
    if plans and len(plans)==len(engines) and all(p[0]==local and p[1]==plans[0][1] for p in plans):
        return checks, (local, plans[0][1], None)
    return checks, None


def _path(match, trace, zh):
    def lookup(label):
        keys = [e["id"] for e in trace["events"] if e["id"] == label]
        return keys or [e["id"] for e in trace["events"]
                        if label in (e["origin_id"], e["object"], e["actor"])]
    a, b = map(lookup, match.groups())
    if len(a) != 1 or len(b) != 1:
        return ("端点不存在或不唯一，请用双引号括起当前图内的完整事件编号。" if zh else
                "Missing or ambiguous endpoint. Use double-quoted event IDs in the current graph."), []
    start, goal = a[0], b[0]
    adj = defaultdict(list)
    for left, right, kind in trace["links"]:
        adj[left].append((right, kind))
    queue, parent = deque([start]), {start: (None, None)}
    while queue and goal not in parent:
        cur = queue.popleft()
        for other, rel in sorted(adj[cur], key=lambda v: (v[1]=="actor", v)):
            if other not in parent:
                parent[other] = (cur, rel)
                queue.append(other)
    if goal not in parent:
        return ("当前图内未找到该方向的路径。" if zh else "No directed path in this selection."), []
    route, current, weak = [], goal, 0
    while current is not None:
        route.append(current)
        current, rel = parent[current]
        weak += int(rel == "actor")
    hops = len(route)-1
    return ((f"最短有向路径 {hops} 跳，其中 {weak} 条关系仅依赖进程顺序。" if zh else
             f"Shortest directed path has {hops} hops including {weak} process-order candidates."),
            list(reversed(route)))


def _review(draft, trace, zh):
    """Check document structure and graph claims independently of any model."""
    keys = {e["id"] for e in trace["events"]+trace["context"]}
    edges = {(a,b) for a,b,_ in trace["links"]}
    messages = {
        "uncited": ("本句缺少事件引用。", "No event citation on this line."),
        "unknown": ("存在当前查询外或格式错误的引用。", "Missing, out-of-scope or malformed citation."),
        "edge": ("图中没有该方向的直接关系。", "No direct relation in that direction."),
        "certainty": ("请核实确定性表述。事件先后无法证明内容转移或归因。",
                      "Review any certainty claim. Sequence cannot prove content transfer or attribution."),
        "candidate": ("引用的关系仅有进程顺序支持。", "This relation is supported by process order alone."),
        "located": ("所列引用在图内可定位，仍须人工核实语义。",
                    "Citations located. Their interpretation still needs review."),
    }
    stronger = {(a,b) for a,b,k in trace["links"] if k != "actor"}
    output = []
    for i, line in enumerate(draft.splitlines(), 1):
        if not line.strip():
            continue
        refs = list(dict.fromkeys(CITE.findall(line)))
        codes = []
        if not refs:
            codes.append("uncited")
        if (not set(refs)<=keys or len(CITE.findall(line))!=line.count("[")
                or line.count("[")!=line.count("]")):
            codes.append("unknown")
        for pair in ORDER.findall(line):
            if pair not in edges:
                codes.append("edge")
            elif pair not in stronger:
                codes.append("candidate")
        if CERTAIN.search(line):
            codes.append("certainty")
        for code in dict.fromkeys(codes or ["located"]):
            msg = messages[code][int(not zh)]
            detail = f"第 {i} 行 · {msg}" if zh else f"Line {i} · {msg}"
            output.append(dict(code=code, detail=detail, refs=[r for r in refs if r in keys][:8]))
            if len(output)>64:
                return output[:64], True
    return output, False


def _verify(db, keys, cancelled):
    """Bind every citation to a concrete source row in the current snapshot."""
    verified = set()
    for marks, ids in observed.batch_keys(keys):
        store._check_cancel(cancelled)
        for key, in db.execute(f"""SELECT e.id FROM events e JOIN observations o ON o.event_id=e.id
                        JOIN sources s ON s.source_id=o.source_id
                        WHERE e.id IN ({marks}) AND o.status='added' AND length(o.raw_digest)=64""", ids):
            verified.add(key)
    if verified != keys:
        raise ValueError("SNAPSHOT_CHANGED")


def investigate(root, case, sid, db, trace, query, params, zh, masked, cancelled):
    default = "检查证据缺口和候选关系" if zh else "Review evidence gaps and candidate dependencies"
    question = params.get("question", default)
    draft = params.get("draft", "")
    if (not isinstance(question, str) or not 1 <= len(question.strip()) <= len(question) <= 2048
            or not isinstance(draft, str) or len(draft)>8192 or "\0" in draft or "\0" in question):
        raise ValueError("INVALID_QUESTION")
    steps = []
    def step(zh_name, en_name, text, refs=()):
        steps.append(dict(name=zh_name if zh else en_name, detail=text, refs=list(refs[:12])))

    path = PATH.search(question)
    tasks = ["path"] if path else _plan(question)
    local = tasks[0]
    checks, ranking = _advice(question, params.get("model", False) and not masked, local, cancelled)
    topic = " / ".join(TOPICS[name][int(not zh)] for name in tasks[:3])
    step("拆分问题", "Plan", (f"任务为{topic}。在固定查询内检索，核对关联和证据来源。" if zh else
                             f"Task is {topic}. Search the pinned selection, check relations and sources."))
    store._check_cancel(cancelled)
    if path:
        text, citations = _path(path, trace, zh)
        narrowed = trace
        step("图检索", "Graph lookup", text, citations)
    else:
        filters = dict(question=question, language="zh" if zh else "en")
        narrowed, stats = assistant.retrieve(trace, filters, query, db)
        answers, cited = [], []
        for index, task in enumerate(tasks[:3]):
            store._check_cancel(cancelled)
            if task == "inventory":
                h = stats["entities"]["hosts"]
                a = stats["entities"]["actors"]
                message = (f"匹配 {h} 个主机标识和 {a} 个按主机与来源区分的进程实例。" if zh else
                           f"{h} host identifiers and {a} source- and host-scoped process instances.")
                refs = [e["id"] for e in narrowed["events"][:12]]
            else:
                priority = "flagged" if task == "review" else "chronological"
                if re.search(r"最近|最新|latest|recent",question,re.I):
                    priority = "latest"
                plan = ranking if not index and ranking else (task, priority, None)
                answer = assistant.answer(trace, filters, query, db, checked_plan=plan)
                message, refs = answer["answer"], answer["citations"]
            step(*TOPICS[task], message, refs)
            answers.append(message)
            cited.extend(refs)
        text, citations = " ".join(answers), list(dict.fromkeys(cited))
    unresolved = list(dict.fromkeys(x.split(":", 1)[1] for x in narrowed["issues"]))
    candidates = [b for _,b,k in narrowed["links"] if k=="actor"]
    detail = (f"有 {len(unresolved)} 条记录存在未解问题，另有 {len(candidates)} 条进程候选边。" if zh else
              f"{len(unresolved)} observations have open issues. {len(candidates)} process-order candidates.")
    step("交叉检查", "Cross-check", detail, unresolved+candidates)
    sources = [] if masked else consult.retrieve(store._case(root, case), question, cancelled)
    n = len(sources)
    if masked:
        detail = "已遮盖原值，跳过本地资料检索。" if zh else "Values masked. Local documents skipped."
    else:
        detail = (f"找到 {n} 份相关资料。资料内容不会单独成为事件证据。" if zh else
                  f"Found {n} related documents. Documents cannot independently establish observed events.")
    step("本地资料", "Local references", detail)
    review, limited = _review(draft, trace, zh)
    limited |= len(tasks)>3
    if draft.strip():
        flags = sum(item["code"] != "located" for item in review)
        step("草稿复核", "Draft review", (f"发现 {flags} 项需复查的表述。" if zh else
                                        f"{flags} findings require review."))
    if len(citations)>64:
        citations = citations[:32]+citations[-32:]
        limited = True
    referenced = {r for row in steps+review for r in row["refs"]} | set(citations)
    allowed = {r["id"] for r in trace["events"]+trace["context"]}
    if not referenced <= allowed:
        raise ValueError("INVALID_REFERENCE")
    _verify(db, referenced, cancelled)
    n = len(referenced)
    step("引用核验", "Check citations",
         (f"{n} 个引用可定位至本快照的来源行。原件摘要需另行核验。" if zh else
          f"{n} references locate source rows in this snapshot. Verify original digests separately."), citations)
    if any(item["status"] == "disagree" for item in checks):
        text += " 模型分类有分歧，已采用本地规则。" if zh else " Model disagreement. Local rules retained."
    if path:
        text += " 可达性不能单独证明因果。" if zh else " Reachability alone cannot establish causation."
    return dict(steps=steps, answer=text, citations=citations, checks=checks, review=review,
                documents=sources, limited=limited,
                audit=observed.token(sid, params["run_id"], question, draft, steps, checks, citations))
