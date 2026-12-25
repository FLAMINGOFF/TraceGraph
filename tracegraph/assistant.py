"""Private, evidence-bound questions. Optional local inference selects facts, never writes claims."""
from __future__ import annotations

from collections import Counter
import http.client
import json
import os
import re
from math import log

# Narrow intents keep free-text model output out of evidence and reports.
EXAMPLES = {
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
        message = dict(model=name, stream=False, options={"temperature":0, "num_predict":40},
                       format={"type":"object","properties":{"topic":{"type":"string","enum":list(EXAMPLES)}},
                               "required":["topic"]},
                       system="Choose the closest investigation topic for the question. Output JSON only.",
                       prompt=question)
        conn.request("POST","/api/generate",json.dumps(message), {"Content-Type":"application/json"})
        r = conn.getresponse()
        if r.status != 200:
            return None
        topic = json.loads(json.loads(r.read(65536))["response"])["topic"]
        return topic if isinstance(topic,str) and topic in EXAMPLES else None
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def answer(trace, params, query):
    question = params.get("question")
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 2048:
        raise ValueError("INVALID_QUESTION")
    if type(params.get('model',False)) is not bool:
        raise ValueError("INVALID_MODEL")
    name = os.environ.get("TRACEGRAPH_MODEL", "")
    enabled = bool(re.fullmatch(r"[\w./:-]{1,128}", name))
    if name.lower().endswith(('cloud', '-cloud')):
        enabled = False
    topic = _local(question, name) if params.get('model') and enabled else None
    mode = 'local' if topic else 'offline'
    topic = topic or _intent(question)
    zh = params.get('language','zh') != 'en'
    rows = trace['events']
    links = trace['links']
    anchor = query['seed']
    ask = question.casefold()
    # Match explicit identifiers locally, with word boundaries for short IDs.
    specific = [e['id'] for e in rows if any(
        value and len(value) >= 2 and re.search(r'(?<!\w)'+re.escape(value.casefold())+r'(?!\w)',ask)
        for value in (e['origin_id'],e['id'],e['object'],e['actor'],e['host']))]
    if topic in ('cause','impact') and len(specific)==1:
        anchor = specific[0]
    candidates = sum(k=="actor" for a,b,k in links)
    if topic in ("network","file","process"):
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
    elif topic in ('cause','impact'):
        pairs = [(b,a,k) if topic=='cause' else (a,b,k) for a,b,k in links]
        found, frontier, weak = {anchor}, [anchor], 0
        while frontier:
            cur = frontier.pop()
            for a,b,k in pairs:
                if a != cur:
                    continue
                weak += int(k=='actor')
                if b not in found:
                    found.add(b)
                    frontier.append(b)
        refs = [e['id'] for e in rows+trace['context'] if e['id'] in found and e['id'] != anchor]
        if topic == 'impact':
            refs.reverse()
        side = '上游' if topic=='cause' else '下游'
        text = (f"在当前图内可达 {len(refs)} 条{side}记录，涉及 {weak} 条进程候选关系。可达性无法单独证明因果。"
                if zh else f"{len(refs)} reachable {'upstream' if topic=='cause' else 'downstream'} records, "
                           f"{weak} candidate process links. Reachability alone cannot prove causation.")
        refs = [anchor]+refs
    else:
        refs = specific or [rows[0]['id'],anchor,rows[-1]['id']]
        elapsed = (rows[-1]["t"]-rows[0]["t"])/1_000_000
        text = (f"本次查询在 {elapsed:g} 秒内包含 {len(rows)} 条事件、{len(links)} 条关系，其中 {candidates} 条为进程候选。"
                if zh else f"{len(rows)} events across {elapsed:g} seconds, {len(links)} links including "
                           f"{candidates} process candidates.")
    if trace["truncated"]:
        text += " 结果已截断，请扩大预算后再判断。" if zh else " Results are truncated. Expand the budget."
    return dict(answer=text,citations=list(dict.fromkeys(refs or [anchor]))[:12],
                mode=mode,available=enabled,topic=topic)
