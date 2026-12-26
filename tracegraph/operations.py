"""Scoped, offline correlation of imported indicator and alert exports with a saved trace."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import uuid
import time
from . import soc
from . import analytics_sigma, store
from .service import digest, _atomic
from .adapters import canonical

TYPES = {"file:name": "file", "ipv4-addr:value":"ip", "ipv6-addr:value":"ip",
         "domain-name:value":"domain", "url:value":"url", "file:hashes.'SHA-256'":"sha256"}
PATTERN = re.compile(r"\[([a-zA-Z0-9:.{}'-]+)\s*=\s*'([^'\\\r\n]{1,512})'\]")
TECH = re.compile(r"(?:attack\.)?(T\d{4}(?:\.\d{3})?)", re.I)
FIELDS = {"ip-src":"ip","ip-dst":"ip","domain":"domain","hostname":"domain","url":"url",
          "filename":"file","sha256":"sha256"}
SOURCES = {"stix","opencti","misp","wazuh","sentinel","splunk","elastic","sigma","auto"}


def require(value, reason="INVALID_FEED"):
    if not value:
        raise ValueError(reason)


def stamp(value):
    if value is None:
        return None
    dt = datetime.fromisoformat(value)
    require(dt.utcoffset() is not None)
    return int(dt.timestamp()*1_000_000)


def clean(value, length=160):
    require(isinstance(value,str) and 0<len(value)<=length and value.isprintable())
    return value


def techniques(labels):
    require(isinstance(labels,list) and len(labels)<=128)
    return sorted({m[1].upper() for tag in labels if isinstance(tag,str) and (m:=TECH.fullmatch(tag))})


def parse(data, source):
    """Normalize a bounded subset. Unknown patterns never become substring matches."""
    require(source in SOURCES)
    if isinstance(data,dict):
        if "objects" in data:
            data = data["objects"]
            if source=="auto":
                source="stix"
        elif "Event" in data:
            data = data["Event"]["Attribute"]
            if source=="auto":
                source="misp"
        elif "data" in data and "indicators" in data["data"]:
            data = [e["node"] for e in data["data"]["indicators"]["edges"]]
            source="opencti"
        elif "hits" in data:
            data = [e["_source"] for e in data["hits"]["hits"]]
            source="elastic"
        elif "results" in data:
            data = data["results"]
        else:
            data=[data]
    require(isinstance(data,list) and 1<=len(data)<=2048)
    rows=[]
    for obj in data:
        require(isinstance(obj,dict))
        category = source
        if category=="auto":
            category = ("stix" if "pattern" in obj else "misp" if "value" in obj and "type" in obj
                        else "wazuh" if "agent" in obj and "rule" in obj else "sentinel" if "AlertName" in obj
                        else "elastic" if "kibana.alert.rule.name" in obj else "splunk")
        labels=obj.get("labels",[])
        active, start, end=True,None,None
        if category in ("stix","opencti"):
            if obj.get("type","indicator")!="indicator":
                continue
            m=PATTERN.fullmatch(obj["pattern"])
            require(obj.get("pattern_type","stix")=="stix" and m and m[1] in TYPES, "UNSUPPORTED_PATTERN")
            kind, value=TYPES[m[1]],m[2]
            title=obj.get("name","External indicator")
            start=stamp(obj.get("valid_from"))
            end=stamp(obj.get("valid_until"))
            active=not obj.get("revoked",False)
        elif category=="misp":
            kind, value=FIELDS[obj["type"]],obj["value"]
            active=not (obj.get("deleted") or obj.get("to_ids") is False)
            labels=[item.get("name","") for item in obj.get("Tag",[])]
            title="MISP · "+obj["type"]
        else:
            kind="host"
            if category=="wazuh":
                value=obj["agent"]["name"]
                title=obj["rule"]["description"]
                labels=obj["rule"].get("mitre",{}).get("id",[])
            elif category=="sentinel":
                value=obj["CompromisedEntity"]
                title=obj["AlertName"]
                labels=obj.get("Techniques",[])
            elif category=="elastic":
                value=obj["host"]["name"] if "host" in obj else obj["host.name"]
                title=obj["kibana.alert.rule.name"]
            else:
                value=obj["host"]
                title=obj.get("rule_name") or obj["search_name"]
            start=stamp(obj.get("StartTime") or obj.get("start"))
            end=stamp(obj.get("EndTime") or obj.get("end"))
        require(start is None or end is None or end>start)
        confidence=obj.get("confidence",50)
        require(type(confidence) is int and 0<=confidence<=100)
        rows.append(dict(kind=kind,value=clean(value,512),source=category,confidence=confidence,
                         title=clean(title),techniques=techniques(labels),start=start,end=end,active=active))
    require(rows)
    return rows


def stix(rows):
    objects=[]
    reverse={v:k for k,v in TYPES.items()}
    def iso(us):
        return datetime.fromtimestamp(us/1e6,timezone.utc).isoformat().replace("+00:00","Z")
    for row in rows:
        require(row["kind"] in reverse and not set(row["value"]) & {"'", "\\"})
        ident=str(uuid.uuid4())
        now=datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
        item=dict(type="indicator",spec_version="2.1",id="indicator--"+ident,
                  name=row["title"],created=now,modified=now,pattern_type="stix",
                  pattern=f"[{reverse[row['kind']]} = '{row['value']}']",
                  confidence=row["confidence"],revoked=not row["active"],labels=row["techniques"],
                  valid_from=iso(row["start"]) if row["start"] is not None else now)
        if row["end"] is not None:
            require(row["start"] is not None)
            item["valid_until"]=iso(row["end"])
        objects.append(item)
    return dict(type="bundle",id="bundle--"+str(uuid.uuid4()),objects=objects)


def _keys(row):
    meta=json.loads(row["meta"])
    yield "host", row["host"]
    for key in ("src_ip","dest_ip","ip"):
        if meta.get(key):
            yield "ip",meta[key]
    for key in ("domain","url","sha256"):
        if meta.get(key):
            yield key,meta[key]
    obj=row["object"]
    if obj and (meta.get("object_type")=="FILE" or row["kind"]=="replay" or row["op"]=="file"):
        yield "file", re.split(r"[\\/]",obj)[-1]
    if meta.get("target_filename"):
        yield "file",re.split(r"[\\/]",meta["target_filename"])[-1]


def review(root, case, sid, db, result, params, user, cancelled):
    source=params.get("source","auto")
    raw=params.get("feed","")
    require(isinstance(source,str) and source in SOURCES and isinstance(raw,str) and len(raw.encode())<=524288)
    action=params.get("action","review")
    require(action in ("review","assign","approve","ticket","close"))
    masked=params.get("masked",True)
    require(type(masked) is bool)
    indicators=[]
    rules=()
    if source=="sigma" or not raw.strip():
        rules=analytics_sigma.compile_rules(raw if raw.strip() else None)
    else:
        try:
            indicators=parse(json.loads(raw,object_pairs_hook=store._strict_object),source)
        except (TypeError,KeyError,ValueError,RecursionError,OverflowError,AttributeError) as exc:
            raise ValueError("INVALID_FEED") from exc
    events=result["events"]
    require(len(events)<=10000,"OPERATION_LIMIT")
    end=max((ev["t"] for ev in events),default=0)
    by_key=defaultdict(list)
    for row in indicators:
        by_key[row["kind"],row["value"]].append(row)
    conflicts=sum(len({(v["active"],v["confidence"]) for v in group})>1 for group in by_key.values())
    expired=sum(not r["active"] or (r["end"] is not None and r["end"]<=end) for r in indicators)
    alerts={}
    def add(key, info, event):
        aid=digest([sid,params["run_id"],key])[:32]
        obj=alerts.setdefault(aid,dict(id=aid,title="Review item" if masked else info["title"],
             source=info["source"],confidence=info["confidence"],techniques=info["techniques"],
             event_ids=[],status="open",assignee="",count=0))
        obj["count"]+=1
        if event not in obj["event_ids"] and len(obj["event_ids"])<64:
            obj["event_ids"].append(event)
        require(len(alerts)<=256 and obj["count"]<=100000,"OPERATION_LIMIT")
    matched=0
    for ev in events:
        store._check_cancel(cancelled)
        row=db.execute("SELECT * FROM events WHERE id=?",(ev["id"],)).fetchone()
        if rules:
            for hit in analytics_sigma.findings(row,rules):
                add(["sigma",digest(raw),hit["rule_id"]],dict(source="sigma",title=hit["title"],
                    confidence=20*(analytics_sigma.LEVELS.index(hit["level"])+1),techniques=hit["techniques"]),row["id"])
        for key in set(_keys(row)):
            for item in by_key.get(key,[]):
                if (not item["active"] or item["start"] is not None and row["lo"]<item["start"]
                        or item["end"] is not None and row["hi"]>=item["end"]):
                    continue
                matched+=1
                require(matched<=100000,"OPERATION_LIMIT")
                add(item,item,row["id"])
    base=store._case(root,case)
    path=base/"operations.json"
    ticket=None
    with store._writer(base):
        require(not path.is_symlink() and (not path.exists() or path.stat().st_size<=4*1024**2))
        states=json.loads(path.read_bytes(),object_pairs_hook=store._strict_object) if path.exists() else {}
        require(isinstance(states,dict))
        now=int(time.time())
        changed=False
        if not params.get("_readonly"):
            for aid,alert in alerts.items():
                if aid not in states:
                    states[aid]=soc.new_item(alert["confidence"],now)
                    changed=True
        if action!="review":
            aid=params.get("alert_id")
            require(isinstance(aid,str) and aid in alerts,"UNKNOWN_ALERT")
            state=states.get(aid,dict(status="open",assignee=""))
            principal=user or "local"
            initials=state["status"]
            if action=="assign" and initials=="open":
                who=params.get("assignee")
                require(isinstance(who,str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}",who))
                state.update(status="assigned",assignee=who,assigned_by=principal,assigned=now)
            elif action=="approve" and initials=="assigned":
                require(not user or user!=state["assigned_by"],"INDEPENDENT_APPROVAL_REQUIRED")
                state.update(status="approved",approved_by=principal,approved=now)
            elif action=="close" and initials=="approved":
                state.update(status="closed",closed_by=principal,closed=now)
            elif action=="ticket" and initials=="approved":
                target=params.get("target")
                require(target in ("jira","servicenow"))
                text="TraceGraph review "+aid
                ticket=({"fields":{"summary":text,"issuetype":{"name":"Task"}}} if target=="jira"
                        else {"short_description":text,"correlation_id":aid})
            else:
                raise ValueError("INVALID_TRANSITION")
            if action!="ticket":
                states[aid]=state
                changed=True
        if changed:
            payload=canonical(states)
            require(len(payload.encode())<=4*1024**2,"OPERATION_LIMIT")
            _atomic(path,payload)
        for aid,alert in alerts.items():
            if aid in states:
                alert.update(status=states[aid]["status"],assignee="" if masked else states[aid]["assignee"])
    order=sorted(alerts.values(),key=lambda a:(-a["confidence"],a["id"]))
    totals=Counter(open=0,assigned=0,approved=0,closed=0)
    totals.update(a["status"] for a in order)
    out=dict(observed=len(events),indicators=len(indicators),expired=expired,conflicts=conflicts,
             totals=dict(totals),alerts=order)
    out["soc"]=soc.summarize(order,states,now)
    if ticket is not None:
        out["independent"]=bool(user and state.get("approved_by") and state.get("assigned_by")
                                 and state["approved_by"]!=state["assigned_by"])
        out["ticket"]=ticket
    out["digest"]=digest([action,params.get("alert_id"),digest(raw),digest(states),out])
    return out
