"""As-of cloud inventory reconstructed only from scoped, authorized offline records."""
from __future__ import annotations

from collections import defaultdict
import json
import re

from . import graph, observed, store
from .cloud import _usable

PROVIDERS = {"cloudtrail":"AWS", "guardduty":"AWS", "aws-vpc":"AWS", "azure":"Azure", "entra":"Azure",
             "defender":"Azure", "gcp":"GCP", "gcp-vpc":"GCP", "k8s-pod":"Kubernetes",
             "k8s-audit":"Kubernetes", "docker":"Docker"}
MAX_EVENTS = 256
MAX_LINKS = 200
MAX_EXPANDED = 12*1024*1024
MAX_RECORD = 256*1024
MAX_ACTION = 180
HEX = re.compile("[0-9a-f]{32}")
GRANTS = {"attachrolepolicy", "attachuserpolicy", "attachgrouppolicy", "addusertogroup",
          "putuserpolicy", "putrolepolicy", "putgrouppolicy", "addroletoinstanceprofile"}
DROPS = {"detachrolepolicy", "detachuserpolicy", "detachgrouppolicy", "removeuserfromgroup",
         "deleteuserpolicy", "deleterolepolicy", "deletegrouppolicy", "removerolefrominstanceprofile"}
POD_PHASE = {"Pending", "Running", "Succeeded", "Failed", "Unknown"}
STATES = {
    "attach": ("授权请求", "Grant requested"), "detach": ("移除授权请求", "Revocation requested"),
    "policy": ("策略变更请求", "Policy change requested"), "denied": ("操作失败", "Failed operation"),
    "invoke": ("调用记录", "Invocation observed"), "observed": ("已观测", "Observed"),
    "create": ("创建", "Created"), "start": ("启动", "Started"), "stop": ("停止", "Stopped"),
    "pause": ("暂停", "Paused"), "unpause": ("继续", "Resumed"), "die": ("退出", "Exited"),
    "destroy": ("移除", "Removed"), "Pending": ("等待", "Pending"), "Running": ("运行", "Running"),
    "Succeeded": ("成功", "Succeeded"), "Failed": ("失败", "Failed"), "Unknown": ("未知", "Unknown"),
    "overlap": ("时间重叠，状态待核", "Overlapping times, state uncertain"),
    "truncated": ("历史受限", "History capped"),
    "snapshot": ("资源快照", "Resource snapshot"), "alert": ("告警", "Alert"),
    "auth": ("身份事件", "Identity event"), "audit": ("审计请求", "Audit request"),
    "cloud": ("云操作", "Cloud activity"), "activity": ("活动", "Activity"),
    "flow": ("流量观测", "Flow observed"),
}


def _obj(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _text(value):
    if isinstance(value, str) and len(value)<=4096 and value.isprintable() and _usable(value):
        return value
    return ""


def _first(*values):
    return next((s for v in values if (s:=_text(v))), "")


def _trace_id(row):
    # Only an explicit trace identifier qualifies across provider boundaries.
    parent = _text(row.get("traceparent"))
    if re.fullmatch(r"00-[a-f0-9]{32}-[a-f0-9]{16}-[a-f0-9]{2}", parent) and int(parent[36:52], 16):
        value = parent[3:35]
    else:
        value = _first(row.get("traceId"), row.get("operation_Id"), row.get("trace"))
        value = re.sub(r"^projects/[^/]+/traces/", "", value)
        if re.fullmatch(r"1-[a-f0-9]{8}-[a-f0-9]{24}", value):
            value = value[2:10]+value[11:]
    return value if HEX.fullmatch(value) and int(value, 16) else ""


def _raw(root, case, sid, db, events, cancelled):
    # Bound total expanded JSON before invoking the standard evidence verifier.
    sizes = {}
    for marks, keys in observed.batch_keys({e["id"] for e in events}):
        store._check_cancel(cancelled)
        sql = f"""SELECT a.event_id,coalesce(b.offset,s.offset)-a.offset
            FROM observations a JOIN sources s USING(source_id)
            LEFT JOIN observations b ON b.source_id=a.source_id AND b.line_no=a.line_no+1
            WHERE a.status='added' AND a.event_id IN ({marks})"""
        sizes.update(dict(db.execute(sql, keys)))
    budget, picked = MAX_EXPANDED, []
    for event in events:
        key = event["id"]
        size = sizes.get(key)
        if not size or size < 0:
            raise ValueError("SNAPSHOT_CHANGED")
        if size<=min(MAX_RECORD, budget):
            picked.append(key)
            budget -= size
    original = store.evidence_many(root, case, sid, picked) if picked else {}
    if any(not v["verified"] for v in original.values()):
        raise ValueError("SNAPSHOT_CHANGED")
    return original, len(picked)!=len(events)


def _images(pod):
    spec, status = _obj(pod.get("spec")), _obj(pod.get("status"))
    images = []
    for parent, key, field in ((spec, "initContainers", "image"), (spec, "containers", "image"),
                               (spec, "ephemeralContainers", "image"), (status, "containerStatuses", "imageID"),
                               (status, "initContainerStatuses", "imageID")):
        for entry in _list(parent.get(key)):
            image = _text(_obj(entry).get(field))
            if image and image not in images:
                images.append(image)
            if len(images) == 16:
                return images
    return images


def _record(event, row):
    meta = json.loads(event["meta"])
    kind, op, key = event["kind"], event["op"], event["id"]
    scope = _text(meta.get("scope"))
    resource = _text(meta.get("resource"))
    principal = _text(meta.get("principal"))
    action = _text(meta.get("action"))
    request = _text(meta.get("request"))
    state = "observed"
    anchor = synonym = ""
    images = []
    config = None
    # A state describes the most recent observation. No operation is interpreted
    # as proof of an effective permission or of a successful invocation.
    if kind == "cloudtrail":
        params = _obj(row.get("requestParameters"))
        target = _obj(next(iter(_list(row.get("resources"))), None))
        name = _first(params.get("roleName"), params.get("userName"), params.get("groupName"))
        policy = _first(params.get("policyArn"), params.get("policyName"), params.get("groupName"))
        service = _text(meta.get("provider"))
        lower = action.lower()
        if service.startswith("iam.") and lower in GRANTS | DROPS | {"updateassumerolepolicy", "createpolicyversion"}:
            state = "attach" if lower in GRANTS else "detach" if lower in DROPS else "policy"
            if name:
                namespace = "role" if params.get("roleName") else "user" if params.get("userName") else "group"
                resource = f"{namespace}/{name}"
                if policy:
                    resource += " · " + policy
        if service.startswith("lambda.") and lower.startswith("invoke"):
            state = "invoke"
            resource = _text(params.get("functionName"))
        resource = resource or _first(target.get("ARN"), target.get("arn"))
        if row.get("errorCode"):
            state = "denied"
        config = _obj(row.get("configuration"))
    elif kind in ("azure", "gcp"):
        lower = action.lower()
        if any(term in lower for term in ("setiampolicy", "roleassignments/write", "roleassignments/delete")):
            state = "policy"
        if any(term in lower for term in ("callfunction", "functions/invoke", "invokefunction")):
            state = "invoke"
        status = _obj(_obj(row.get("protoPayload")).get("status")).get("code")
        azure_status = _obj(row.get("status")).get("value")
        if status not in (None, 0, "0") or azure_status in ("Failed", "Canceled"):
            state = "denied"
        config = _obj(row.get("configuration"))
    elif kind == "docker":
        state = action if action in {"create", "start", "stop", "pause", "unpause", "die", "destroy"} else "observed"
        attrs = _obj(_obj(row.get("Actor")).get("Attributes"))
        image = _first(attrs.get("image"), row.get("from"))
        if image:
            images = [image]
        # Link pod UID as a separate alias, but never let a container's
        # lifecycle overwrite the state of another container or its parent.
        anchor = resource
        container = _text(meta.get("container"))
        resource = container
        if anchor == resource:
            anchor = ""
    elif kind == "k8s-pod":
        anchor = resource
        if meta.get("time_anchor") == "observed":
            pod = _obj(row.get("object", row))
            phase = meta.get("phase")
            state = "destroy" if action=="DELETED" else (phase if phase in POD_PHASE else "snapshot")
            images = _images(pod)
            spec = _obj(pod.get("spec"))
            config = spec
        elif meta.get("time_anchor") == "started":
            state = "start"
        elif meta.get("time_anchor") == "created":
            state = "create"
        # No dated snapshot means no as-of phase, image, or configuration.
    elif kind == "k8s-audit":
        if meta.get("category") == "pods":
            anchor = resource
        state = "audit"
    elif op in STATES:
        state = op
    if resource and kind not in ("k8s-audit", "docker"):
        synonym = resource
    return dict(event_id=key, t=event["t"], lo=event["lo"], hi=event["hi"], op=op,
                scope=scope, principal=principal, resource=resource, action=action,
                kind=kind, provider=PROVIDERS[kind], request=request, trace=_trace_id(row),
                state=state, images=images, revision=observed.token(config) if config else "",
                pod=anchor, shared=synonym)


class Display:
    """Keep stable labels within one response only."""
    def __init__(self, masked, zh):
        self.aliases = {}
        self.masked, self.zh = masked, zh

    def title(self, code):
        return STATES.get(code, STATES["observed"])[int(not self.zh)]

    def label(self, kind, text, prefix=""):
        if not text:
            return ""
        if not self.masked and kind != "V":
            return text[:MAX_ACTION]
        family = self.aliases.setdefault(kind, {})
        return family.setdefault((prefix, text), f"{kind}{len(family)+1:02d}")

    def describe(self, row):
        state = self.title(row["state"])
        if row["revision"]:
            state += " · "+ self.label("V", row["revision"], row["scope"])
        return state

    def present(self, row):
        scope = row["scope"] or row["event_id"]
        images = [self.label("I", i) for i in row["images"]]
        return dict(event_id=row["event_id"], t=row["t"], provider=row["provider"],
                    scope=self.label("S", row["scope"]),
                    action=self.title(row["op"]) if self.masked else row["action"][:MAX_ACTION],
                    resource=self.label("R", row["resource"], (scope, row["provider"])),
                    principal=self.label("P", row["principal"], scope), image=" · ".join(images),
                    state=self.describe(row))


def _correlate(records, zh):
    reasons = {
        "trace": ("相同的跨平台跟踪编号", "Shared cross-platform trace ID"),
        "invoke": ("同一跟踪中的函数调用线索", "Invocation in the same trace"),
        "principal": ("同一作用域和身份编号", "Same scope and principal ID"),
        "request": ("同一作用域和请求编号", "Same scope and request ID"),
        "pod": ("同一集群和 Pod UID", "Same cluster and pod UID"),
        "shared": ("同一作用域和资源编号", "Same scope and resource ID"),
        "image": ("相同镜像摘要", "Same image digest"),
    }
    latest, result = {}, []
    for r in records:
        keys = []
        if r["trace"]:
            keys.append(("trace", r["trace"]))
        if r["scope"]:
            for field in ("request", "principal", "pod", "shared"):
                if r[field]:
                    keys.append((field, r["scope"], r[field]))
        for image in r["images"]:
            ref = re.search(r"(?:^|@)(sha256:[0-9a-f]{64})$", image)
            if ref:
                keys.append(("image", ref[1]))
        for key in dict.fromkeys(keys):
            previous = latest.get(key)
            latest[key] = r
            if not previous:
                continue
            reason = key[0]
            if reason == "trace" and previous["provider"] == r["provider"]:
                if "invoke" not in (previous["state"], r["state"]):
                    continue
                reason = "invoke"
            links = [previous["event_id"], r["event_id"]]
            result.append(dict(reason=reasons[reason][int(not zh)], basis=reason, refs=links,
                               candidate=True, overlap=previous["hi"]>=r["lo"]))
    return result


def _states(records, when, display):
    buckets = defaultdict(list)
    for r in records:
        if not r["scope"] or not r["resource"] or r["kind"] == "k8s-audit" or r["lo"] > when:
            continue
        buckets[(r["provider"], r["scope"], r["resource"])].append(r)
    result = {}
    for key, observations in buckets.items():
        last = max(observations, key=lambda e: (e["hi"], e["event_id"]))
        if last["hi"]>when or any(e is not last and e["hi"]>=last["lo"] for e in observations):
            result[key] = dict(state=display.title("overlap"), event_id="", uncertain=True)
        else:
            result[key] = dict(state=display.describe(last), event_id=last["event_id"], uncertain=False)
    return result


def twin(root, case, sid, db, query, params, zh, masked, cancelled):
    start, end = query.get("start", observed.MIN), query.get("end", observed.MAX)
    at = graph.integer(params.get("at", end-1), observed.MIN, observed.MAX)
    earlier = params.get("compare_at")
    if earlier is not None:
        graph.integer(earlier, observed.MIN, at)
    at = min(at, end-1)
    available = sorted(set(PROVIDERS) & {r[0] for r in db.execute("SELECT DISTINCT kind FROM sources")})
    events = []
    limited = False
    if available and at>=start:
        marks = ",".join("?" for _ in available)
        sql = (f"SELECT id,t,lo,hi,kind,meta,op FROM events WHERE kind IN ({marks}) "
               "AND lo>=? AND hi<? AND lo<=? ORDER BY t DESC,id DESC LIMIT ?")
        remaining = observed.MAX_CHARS
        for row in db.execute(sql, (*available, start, end, at, MAX_EVENTS+1)):
            store._check_cancel(cancelled)
            remaining -= len(row["meta"])
            if remaining < 0 or len(events) == MAX_EVENTS:
                limited = True
                break
            events.append(dict(row))
    raw, partial = _raw(root, case, sid, db, events, cancelled)
    records = []
    for event in reversed(events):
        store._check_cancel(cancelled)
        item = raw.get(event["id"])
        row = {}
        if item and event["kind"] not in ("aws-vpc", "gcp-vpc"):
            try:
                row = _obj(json.loads(item["raw"].removeprefix("\ufeff"), object_pairs_hook=store._strict_object))
            except (RecursionError, TypeError, ValueError):
                raise ValueError("SNAPSHOT_CHANGED") from None
        records.append(_record(event, row))
    display = Display(masked, zh)
    selected = [r for r in records if r["hi"]<=at]
    timeline = [display.present(r) for r in selected]
    if earlier is None:
        earlier = min((r["hi"] for r in selected), default=at)
    earlier = min(earlier, at)
    before, after = _states(records, earlier, display), _states(records, at, display)
    changes = []
    for identity, saved in after.items():
        provider, scope, resource = identity
        previous = before.get(identity, {})
        was = previous.get("state", display.title("truncated") if limited else "")
        if saved["state"] != was and saved["event_id"]:
            changes.append(dict(resource=display.label("R", resource, (scope, provider)),
                                before=was, after=saved["state"], event_id=saved["event_id"]))
    links = _correlate(selected, zh)
    principals = {(r["scope"], r["principal"]) for r in selected if r["scope"] and r["principal"]}
    # No resource details for observations straddling the requested instant.
    current = [dict(resource=display.label("R", key[2], (key[1], key[0])), **state)
               for key, state in after.items() if state["event_id"]]
    uncertain = sum(r["uncertain"] for r in after.values())
    return dict(events=len(selected), resources=len(current), principals=len(principals), at=at,
                compare_at=earlier, providers=sorted({r["provider"] for r in selected}), timeline=timeline,
                changes=changes, correlations=links[:MAX_LINKS], inventory=current,
                uncertain=uncertain, boundary=len(records)-len(selected),
                limited=bool(limited or partial or len(links)>MAX_LINKS or uncertain or len(records)>len(selected)))
