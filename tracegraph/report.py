"""Report rendering only consumes redacted records. Never pass raw event text to a renderer."""
from __future__ import annotations

import html
import io
from hashlib import sha256
from pathlib import Path
import tempfile

from . import store, graph
from .adapters import canonical
from .service import digest


def _lines(summary, index):
    query = summary["query"]
    yield 1, "TraceGraph   /   Investigation"
    yield 0, "Run  " + summary["run_id"]
    yield 0, "Snapshot  " + summary["snapshot_id"]
    yield 0, (f"View  {'strict' if query.get('strict') else 'investigative'}    |    "
              f"{query.get('direction','backward')}    |    {summary['scope']}    |    {summary['privacy']}")
    yield 0, f"Anchor  {query['seed']}     /     {summary['parser']}     /     {summary['rules']}"
    yield 2, "01   Findings and limits"
    candidates = sum(e[2] == "actor" for e in summary["links"])
    yield 0, (f"{len(index)} observations including {sum(e['context'] for e in index)} outside the window. "
              f"{len(summary['links'])} links. {candidates} actor candidates. "
              f"{len(summary['issues'])} uncertainties.")
    if summary['truncated']:
        yield 0, "TRUNCATED     " + summary["reason"] + ". Expand the budget before drawing conclusions."
    yield 0, "Shared process order is a candidate dependency. A path alone does not establish content transfer."
    yield 0, "Review timestamps and pseudonyms before sharing. Local replay uses the original snapshot and full run."
    yield 2, "02   Observations"
    for row in index:
        time = f"  |  {row['t_us']} us UTC" if 't_us' in row else ''
        yield 3, (f"{row['event']}   {row['operation']:<12}   {row['host']}{time}"
                  + ("   (context)" if row["context"] else ""))
    yield 2, "03   Relationships"
    for a, b, k in summary["links"]:
        yield 3, f"{a}   ->   {b}    {k}   /   {graph.RULES[k]}"
    if summary["issues"]:
        yield 2, "04   Uncertainties"
        for code, key in summary["issues"]:
            yield 3, f"{key}    {code}"


def _format(fmt, summary, index):
    parts = list(_lines(summary, index))
    if fmt == "html":
        tags = ('p','h1','h2','pre')
        body = ''.join(f"<{tags[k]}>{html.escape(text)}</{tags[k]}>" for k,text in parts)
        return ("""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
<title>TraceGraph | Investigation</title><style>
body{max-width:900px;margin:5vh auto;padding:0 6%;color:#112836;font:16px/1.55 system-ui}
h1{border-top:7px solid #14877e;padding-top:1em}h2{margin-top:2em;color:#056c65;break-after:avoid}
p,pre{overflow-wrap:anywhere;white-space:pre-wrap}pre{padding:7px 12px;margin:0;border-bottom:1px solid #dfe9ed}
pre:nth-of-type(odd){background:#f1f7f7}</style><body>"""+body+"</body></html>").encode()
    buf = io.BytesIO()
    if fmt == 'docx':
        from docx import Document
        from docx.shared import Pt, RGBColor
        doc = Document()
        doc.core_properties.author = "TraceGraph"
        doc.core_properties.title = "Investigation"
        for k, text in parts:
            if k in (1, 2):
                doc.add_heading(text, level=k-1)
            else:
                r = doc.add_paragraph().add_run(text)
                r.font.size = Pt(9 if k == 3 else 10)
                r.font.name = "Consolas" if k == 3 else "Calibri"
                r.font.color.rgb = RGBColor.from_string("163442")
        doc.save(buf)
    else:
        from reportlab.pdfgen.canvas import Canvas
        from reportlab.lib.pagesizes import A4
        import textwrap
        c = Canvas(buf, pagesize=A4, pageCompression=1)
        c.setAuthor("TraceGraph")
        c.setTitle("Investigation")
        def page():
            c.setFillColorRGB(.035,.45,.41)
            c.rect(46, 784, 501, 4, fill=1, stroke=0)
            c.setFont("Helvetica",8)
            c.drawString(46,36,"TRACEGRAPH   /   REDACTED     "+summary['run_id'][:12])
            c.drawRightString(545,36,str(c.getPageNumber()))
            return 755
        y = page()
        for k,text in parts:
            for line in textwrap.wrap(text, (88,42,61,91)[k]):
                if y < (102 if k in (1,2) else 63):
                    c.showPage()
                    y = page()
                if k == 2:
                    y -= 12
                c.setFillColorRGB(*((.05,.4,.38) if k == 2 else (.055,.16,.23)))
                c.setFont(("Helvetica","Helvetica-Bold","Helvetica-Bold","Courier")[k],(10,21,14,8.5)[k])
                c.drawString(46, y, line)
                y -= (16,36,24,14)[k]
            if k == 0:
                y -= 5
        c.save()
    return buf.getvalue()


def export(root, params, record, trace, *, brief=None):
    case, sid = record["case_id"], record["snapshot_id"]
    folder = Path(params['path'])
    if not folder.is_dir() or folder.is_symlink() or folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("INVALID_EXPORT_LOCATION")
    formats = params.get("formats", [])
    policy = params.get("privacy","standard")
    if (not isinstance(formats,list) or any(f not in ("html","docx","pdf") for f in formats)
            or policy not in ("standard","minimal")):
        raise ValueError("INVALID_FORMAT")
    ids = params.get('event_ids')
    entries = trace['events'] + trace['context']
    chosen = {e["id"] for e in entries}
    if ids is not None:
        if (not isinstance(ids,list) or not all(isinstance(x,str) for x in ids) or
                len(set(ids)) != len(ids) or record["query"]["seed"] not in ids or not set(ids) <= chosen):
            raise ValueError("INVALID_PATH")
        chosen = set(ids)
        adj = {key:set() for key in chosen}
        for a,b,_ in trace['links']:
            if a in chosen and b in chosen:
                adj[a].add(b)
                adj[b].add(a)
        found, queue = set(), [record["query"]["seed"]]
        while queue:
            key = queue.pop()
            if key not in found:
                found.add(key)
                queue.extend(adj[key]-found)
        if found != chosen:
            raise ValueError("INVALID_PATH")
        entries = [e for e in entries if e['id'] in chosen]
    context = {e['id'] for e in trace['context']}
    evidence = store.evidence_many(root, case, sid, sorted(chosen))
    if not all(row["verified"] for row in evidence.values()):
        raise ValueError("EVIDENCE_CHANGED")
    run_id = digest(record)

    def alias(space, value):
        return None if value is None else space + "-" + digest([sid, space, value])[:12]

    index = []
    for e in entries:
        ev = evidence[e["id"]]
        item = dict(event=alias("E", e["id"]), host=alias("H", e["host"]),
                    actor=alias("P", [e['host'], e['actor']]) if e['actor'] else None,
                    object=alias("F", [e['host'], e['object']]) if e['object'] else None,
                    operation=e["op"], bridge_count=len(ev.get("bridges", [])), context=e["id"] in context)
        if policy == 'standard':
            item.update(t_us=e["t"], source=alias("S", ev["source_id"]), line=ev["line_no"],
                        line_digest=ev["raw_digest"],coordinate=ev.get('coordinate','line'))
        index.append(item)
    links = [[alias("E", a), alias("E", b), k] for a,b,k in trace["links"] if a in chosen and b in chosen]
    exported = {**record["query"], "seed": alias("E",record["query"]["seed"])}
    if policy == 'minimal':
        for k in ('start','end'):
            exported.pop(k,None)
    summary = dict(run_id=run_id,snapshot_id=sid,parser=record["parser"],scope="selection" if ids else "full",
                   rules=graph.RULESET,rule_ids={k:graph.RULES[k] for _,_,k in links},query=exported,
                   privacy=policy,result_digest=record['result_digest'],links=links,
                   issues=[(code,alias("E",key)) for code,key in (p.split(':',1) for p in trace['issues'])
                           if key in chosen], boundary_count=len(trace["boundaries"]),
                   truncated=trace["truncated"],reason=trace["reason"])
    report = ["# TraceGraph 调查摘要","",f"本地复核编号 {run_id}","",
              "导出范围为选中路径。" if ids else "导出范围为本次查询。",
              f"包含 {len(index)} 条记录和 {len(links)} 条关系，其中 {sum(k=='actor' for _,_,k in links)} 条为进程候选。",
              f"未判定项 {len(summary['issues'])} 条。完整查询中时间边界不确定项 {len(trace['boundaries'])} 条。",
              "原查询达到预算，结果已截断。" if trace["truncated"] else "原查询在预算内结束。",
              "路径无法单独证明数据转移。分享前应复查化名和时间等残留信息。",
              "", "| 来源 | 目标 | 关系 |","| --- | --- | --- |"]
    report.extend(f"| {a} | {b} | {k} |" for a,b,k in links)
    data = {"report.md":("\n".join(report)+"\n").encode(), "evidence.json":canonical(index).encode(),
            "query.json":canonical(summary).encode()}
    if brief:
        data["brief.zh.md"] = ("# 调查摘要\n\n" + brief["zh"] + "\n").encode()
        data["brief.en.md"] = ("# Investigation brief\n\n" + brief["en"] + "\n").encode()
    for fmt in sorted(set(formats)):
        data["report."+fmt] = _format(fmt,summary,index)
    data['checksums.json'] = canonical({k:sha256(v).hexdigest() for k,v in data.items()}).encode()
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        inner = Path(tmp) / "report"
        inner.mkdir()
        for name, content in data.items():
            (inner / name).write_bytes(content)
        dest = folder / ("TraceGraph-"+run_id[:12])
        if dest.exists() and (ids or policy != 'standard' or formats or brief):
            dest = folder / (dest.name+'-'+digest([sorted(chosen),policy,sorted(formats),bool(brief)])[:8])
        if dest.exists():
            raise ValueError("EXPORT_EXISTS")
        inner.rename(dest)
    return dict(ok=True, folder=dest.name)
