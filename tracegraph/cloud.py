"""Local event projections and a separate, non-causal entity timeline."""
from __future__ import annotations

from collections import defaultdict
import json
import re

from .adapters import InvalidRow, _text, _us, _int, _network, canonical
from .formats import _clock, _dict, _first, _seconds, _string

EXTRA = {"guardduty", "aws-vpc", "entra", "defender", "gcp-vpc", "k8s-audit", "k8s-pod",
         "docker", "ad", "plugin"}
KEYS = ("principal", "resource", "request")
SID = re.compile(r"(S-1-5-21-\d+-\d+-\d+)-\d+")
VPC_FIELDS = ("version", "account-id", "interface-id", "srcaddr", "dstaddr", "srcport", "dstport",
              "protocol", "packets", "bytes", "start", "end", "action", "log-status")
AD_ACTIONS = {
    4720: "USER_CREATED", 4722: "USER_ENABLED", 4725: "USER_DISABLED", 4726: "USER_DELETED",
    4728: "GROUP_MEMBER_ADDED", 4729: "GROUP_MEMBER_REMOVED", 4732: "LOCAL_GROUP_MEMBER_ADDED",
    4733: "LOCAL_GROUP_MEMBER_REMOVED", 4738: "USER_CHANGED", 4740: "LOCKOUT",
    4756: "UNIVERSAL_GROUP_MEMBER_ADDED", 4757: "UNIVERSAL_GROUP_MEMBER_REMOVED",
    4768: "KERBEROS_TGT_REQUEST", 4769: "KERBEROS_TICKET_REQUEST", 4776: "ACCOUNT_VALIDATION",
    5136: "DIRECTORY_OBJECT_CHANGED",
}


def _usable(value):
    """Do not turn common missing-value sentinels into shared identities."""
    return bool(value and value.strip().lower() not in {"", "-", "?", "n/a", "unknown", "none", "null"}
                and not re.fullmatch(r"[{}0-]+", value.strip()))


def _namespace(provider, account):
    account = _string(account)
    return provider + ":" + account if _usable(account) else None


def windows(meta, fields):
    """Subject is the operator. On sign-in events the target is the account observed."""
    code = meta["event_id"]
    if code in AD_ACTIONS:
        meta.update(action=AD_ACTIONS[code], object_type="DIRECTORY")
    subject = _string(fields.get("SubjectUserSid"))
    target = _string(_first(fields.get("TargetUserSid"), fields.get("TargetSid")))
    user = target if code in (4624, 4625, 4634, 4768) else subject
    match = SID.fullmatch(user or "")
    if match:
        meta.update(scope=_namespace("ad", match[1]), principal=user)
        if target and SID.fullmatch(target) and target != user:
            meta["resource"] = target


def enrich(meta, row, kind):
    """Add only stable, explicitly scoped fields from existing CloudTrail, Azure and GCP adapters."""
    if kind == "cloudtrail":
        identity = _dict(row.get("userIdentity"))
        account = _string(row.get("recipientAccountId"))
        principal = _string(identity.get("principalId"))
        if identity.get("accountId") and _string(identity["accountId"]) != account:
            principal = None
        meta.update(scope=_namespace("aws", account), principal=principal, request=_string(row.get("requestID")))
    elif kind == "azure":
        claims = _dict(row.get("claims"))
        tenant = _first(row.get("tenantId"), claims.get("tid"),
                        claims.get("http://schemas.microsoft.com/identity/claims/tenantid"))
        uid = _first(claims.get("oid"), claims.get("http://schemas.microsoft.com/identity/claims/objectidentifier"))
        meta.update(scope=_namespace("azure", tenant), principal=_string(uid),
                    resource=_string(row.get("resourceId")), request=_string(row.get("correlationId")))
    elif kind == "gcp":
        project_id = _dict(_dict(row.get("resource")).get("labels")).get("project_id")
        payload = _dict(row.get("protoPayload"))
        identity = _dict(payload.get("authenticationInfo"))
        meta.update(scope=_namespace("gcp", project_id), principal=_string(identity.get("principalSubject")),
                    resource=_string(payload.get("resourceName")))


def aws_record(text):
    values = text.split()
    if len(values) != len(VPC_FIELDS) or values[0] != '2':
        raise InvalidRow("INVALID_VPC_LAYOUT")
    return dict(zip(VPC_FIELDS, values))


def _flow(row, kind):
    if kind == "aws-vpc":
        if str(row.get("version")) != "2":
            raise InvalidRow("INVALID_VPC_LAYOUT")
        account = _string(row.get("account-id"))
        host = _string(row.get("interface-id"))
        t = _us(row.get("start"), 1_000_000)
        end = _us(row.get("end"), 1_000_000) + 999_999
        state = _text(row.get("log-status"), required=True)
        action = row.get("action") if state == "OK" else state
        source = {key: row.get(field) for key, field in zip(
            ("src_ip", "dest_ip", "src_port", "dest_port", "proto"),
            ("srcaddr", "dstaddr", "srcport", "dstport", "protocol"))}
        meta = dict(scope=_namespace("aws", account), status=state, provider="aws", resource=host)
    else:
        payload = _dict(row.get("jsonPayload", row))
        labels = _dict(_dict(row.get("resource")).get("labels"))
        project_id = _first(labels.get("project_id"), row.get("project_id"))
        direction = _string(payload.get("reporter"))
        machine = _dict(payload.get("src_instance" if direction == "SRC" else "dest_instance"))
        host = _string(machine.get("vm_name")) if direction in ("SRC", "DEST") else None
        t, extra = _clock(_first(payload.get("start_time"), row.get("timestamp")))
        end, epsilon = _clock(payload["end_time"]) if payload.get("end_time") else (t, extra)
        end += epsilon
        action = "VPC_OBSERVATION"
        source = _dict(payload.get("connection"))
        meta = dict(scope=_namespace("gcp", project_id), reporter=direction, provider="gcp")
        if host and project_id and _string(machine.get("project_id")) == project_id and machine.get("zone"):
            zone = _string(machine["zone"])
            meta["resource"] = f"projects/{project_id}/zones/{zone}/instances/{host}"
    if end < t:
        raise InvalidRow("INVALID_INTERVAL")
    meta.update(_network(source, {}, kind))
    return host, action, t, end - t, meta


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("INVALID_PLUGIN")
    return dict(pairs)


def plugin_spec(value):
    """A field path table, never an executable plugin. No expressions or files."""
    try:
        if isinstance(value, str) and len(value) <= 8192:
            value = json.loads(value, object_pairs_hook=_unique)
        if not isinstance(value, dict) or set(value) - {"name", "fields", "time_format"}:
            raise ValueError
        name, fields, unit = value["name"], value["fields"], value.get("time_format", "iso")
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,47}", name) or unit not in ("iso", "s", "ms", "us"):
            raise ValueError
        required = {"time", "action", "host"}
        if (not isinstance(fields, dict) or not required <= fields.keys()
                or set(fields) - required - {"scope", "id", "principal", "resource", "request"}):
            raise ValueError
        for path in fields.values():
            if not isinstance(path, str) or len(path) > 240 or not re.fullmatch(
                    r"[A-Za-z0-9_@-]{1,60}(?:\.[A-Za-z0-9_@-]{1,60}){0,7}", path):
                raise ValueError
        return dict(name=name, fields=dict(fields), time_format=unit)
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("INVALID_PLUGIN") from None


def project_plugin(row, fallback, spec):
    values = {}
    for name, path in spec["fields"].items():
        v = row
        for key in path.split("."):
            v = _dict(v).get(key)
        values[name] = v
    unit = spec["time_format"]
    if unit == "iso":
        t, extra = _clock(values["time"])
    else:
        t, extra = _us(values["time"], {"s": 1_000_000, "ms": 1000, "us": 1}[unit]), 0
    host = _text(values["host"], required=True)
    action = _text(values["action"], required=True)
    namespace = "plugin:" + spec["name"]
    meta = dict(scope=_namespace(namespace, values.get("scope")), action=action, event_type=action,
                provider=namespace, object_type="OBSERVATION", **{k: _string(values.get(k)) for k in KEYS})
    origin = canonical([namespace, meta["scope"], _string(values.get("id")) or fallback])
    return host, origin, None, meta.get("resource"), "activity", t, None, {
        k:v for k,v in meta.items() if v is not None}, extra


def project(row, kind, fallback, source):
    host = origin = None
    op = "cloud"
    if kind in ("aws-vpc", "gcp-vpc"):
        host, action, t, extra, meta = _flow(row, kind)
        op = "flow" if meta.get("status", "OK") == "OK" else "activity"
    elif kind == "guardduty":
        finding = _dict(row.get("detail", row))
        t, extra = _clock(_first(finding.get("updatedAt"), finding.get("createdAt"), row.get("time")))
        action = finding.get("type")
        resource = _dict(finding.get("resource"))
        instance = _dict(resource.get("instanceDetails"))
        identity = _dict(resource.get("accessKeyDetails"))
        host = _string(instance.get("instanceId")) or _string(finding.get("accountId"))
        if finding.get("id"):
            origin = canonical([_string(finding["id"]), t])
        meta = dict(provider="aws", scope=_namespace("aws", finding.get("accountId")),
                    resource=_string(instance.get("instanceId")), principal=_string(identity.get("principalId")),
                    severity=_string(str(finding["severity"])) if type(finding.get("severity")) in (int, float) else None)
        op = "alert"
    elif kind == "entra":
        info = _dict(row.get("properties", row))
        t, extra = _clock(_first(info.get("createdDateTime"), row.get("time"), row.get("TimeGenerated")))
        tenant = _first(info.get("tenantId"), row.get("tenantId"), row.get("AADTenantId"))
        device = _dict(info.get("deviceDetail", row.get("DeviceDetail")))
        host = _string(device.get("deviceId")) or _string(tenant)
        origin = _string(_first(info.get("id"), row.get("Id")))
        status = _first(_dict(info.get("status")).get("errorCode"), row.get("ResultType"))
        action = "SIGN_IN" if status is None else "SIGN_IN_SUCCESS" if str(status) == "0" else "SIGN_IN_FAILED"
        meta = dict(provider="entra", scope=_namespace("azure", tenant),
                    principal=_string(_first(info.get("userId"), row.get("UserId"))),
                    request=_string(_first(info.get("correlationId"), row.get("CorrelationId"))),
                    resource=_string(_first(info.get("resourceId"), row.get("ResourceId"))),
                    src_ip=_string(_first(info.get("ipAddress"), row.get("IPAddress"))))
        op = "auth"
    elif kind == "defender":
        info = _dict(row.get("properties", row))
        t, extra = _clock(_first(info.get("alertCreationTime"), info.get("createdDateTime"),
                                  row.get("TimeGenerated"), row.get("time")))
        host = _string(_first(info.get("machineId"), info.get("deviceId"), info.get("computerDnsName")))
        action = _first(info.get("category"), info.get("alertType"), "DEFENDER_ALERT")
        origin = _string(_first(info.get("id"), info.get("alertId")))
        meta = dict(provider="defender", scope=_namespace("azure", _first(
                        info.get("aadTenantId"), info.get("tenantId"), row.get("tenantId"))),
                    severity=_string(info.get("severity")), principal=_string(info.get("accountObjectId")),
                    resource=_string(info.get("resourceId")))
        op = "alert"
    elif kind == "k8s-audit":
        stage = _string(row.get("stage"))
        t, extra = _clock(_first(row.get("stageTimestamp"), row.get("requestReceivedTimestamp")))
        ref = _dict(row.get("objectRef"))
        audit = _string(row.get("auditID"))
        if audit and stage:
            origin = canonical([audit, stage])
        host = _string(_first(row.get("nodeName"), row.get("hostname"), row.get("cluster")))
        action = row.get("verb")
        meta = dict(provider="kubernetes", scope=_namespace("k8s", row.get("cluster")), stage=stage,
                    principal=_string(_dict(row.get("user")).get("uid")), request=audit,
                    resource=_string(ref.get("uid")), namespace=_string(ref.get("namespace")),
                    category=_string(ref.get("resource")))
        op = "audit"
    elif kind == "k8s-pod":
        pod = _dict(row.get("object", row))
        if pod.get("kind") != "Pod":
            raise InvalidRow("NOT_A_POD")
        metadata, status = _dict(pod.get("metadata")), _dict(pod.get("status"))
        uid = _text(metadata.get("uid"), required=True)
        revision = _string(metadata.get("resourceVersion"))
        if revision:
            origin = canonical([uid, revision])
        observed = _first(row.get("observedAt"), row.get("timestamp"))
        stamp = _first(observed, status.get("startTime"), metadata.get("creationTimestamp"))
        t, extra = _clock(stamp)
        anchor = "observed" if observed else "started" if status.get("startTime") else "created"
        action = _first(row.get("type"), "POD_SNAPSHOT") if observed else "POD_" + anchor.upper()
        host = _string(_dict(pod.get("spec")).get("nodeName"))
        meta = dict(provider="kubernetes", scope=_namespace("k8s", _first(row.get("cluster"), pod.get("cluster"))),
                    resource=uid, namespace=_string(metadata.get("namespace")), phase=_string(status.get("phase")),
                    time_anchor=anchor)
        op = "activity"
    elif kind == "docker":
        actor = _dict(row.get("Actor"))
        attributes = _dict(actor.get("Attributes"))
        pod_uid = _string(attributes.get("io.kubernetes.pod.uid"))
        cluster = _string(row.get("cluster"))
        host = _string(_first(row.get("hostname"), row.get("nodeName"), row.get("daemonId")))
        if row.get("timeNano") is not None:
            t, rem = divmod(_int(row["timeNano"]), 1000)
            extra = int(bool(rem))
        elif isinstance(row.get("time"), str) and "T" in row["time"]:
            t, extra = _clock(row["time"])
        else:
            t, extra = _seconds(row.get("time"))
        action = _first(row.get("Action"), row.get("status"), row.get("action"))
        container = _string(_first(actor.get("ID"), row.get("id")))
        meta = dict(provider="docker", scope=_namespace("k8s", cluster) if pod_uid else _namespace("docker", host),
                    resource=pod_uid or container, container=container, category=_string(row.get("Type")))
        op = "activity"
    else:
        raise InvalidRow("UNKNOWN_SOURCE")
    action = _text(action, required=True)
    meta.update(action=action, event_type=action, object_type=op.upper())
    if origin:
        origin = canonical([meta.get("scope"), origin])
    return host or source, origin or fallback, None, meta.get("resource"), op, t, None, meta, extra


def index_entities(db):
    """Rebuild candidate lookup after unresolved event IDs have been removed."""
    db.execute("""CREATE TABLE IF NOT EXISTS entity_keys(
        scope TEXT, basis TEXT, value TEXT, event_id TEXT,
        PRIMARY KEY(scope,basis,value,event_id)) WITHOUT ROWID""")
    db.execute("DELETE FROM entity_keys")
    db.execute("CREATE INDEX IF NOT EXISTS key_by_event ON entity_keys(event_id)")
    if not db.execute("""SELECT 1 FROM sources WHERE kind NOT IN
                      ('replay','ecar','ecar-bro','bro','sysmon','zeek','suricata','pcap','auditd') LIMIT 1""").fetchone():
        return
    records = db.execute("SELECT id,meta FROM events WHERE instr(meta, '\"scope\":')>0")

    def tuples():
        for key, raw in records:
            meta = json.loads(raw)
            if meta.get('scope'):
                for basis in KEYS:
                    if _usable(meta.get(basis)):
                        yield meta['scope'], basis, meta[basis], key

    db.executemany("INSERT INTO entity_keys VALUES (?,?,?,?)", tuples())


def timeline(db, *, seed=None, start=None, end=None, limit=300, offset=0, cancelled=lambda: False):
    """Join opaque identities on a page, never add edges to the investigation graph."""
    from . import graph, store
    graph.integer(limit, 1, 1000)
    graph.integer(offset, 0, 2**31 - 1)
    lo = -(2**63) if start is None else graph.integer(start, -(2**63), 2**63 - 1)
    hi = 2**63-1 if end is None else graph.integer(end, -(2**63), 2**63 - 1)
    if lo >= hi:
        raise ValueError("INVALID_WINDOW")
    store._check_cancel(cancelled)
    db.set_progress_handler(lambda: int(cancelled()), 2000)
    filters, params = ["hi>=?", "lo<?"], [lo, hi]
    if seed is not None:
        if not isinstance(seed, str) or not db.execute("SELECT 1 FROM events WHERE id=?", (seed,)).fetchone():
            raise ValueError("NO_EVENT")
        refs = """SELECT ? UNION SELECT src FROM edges WHERE dst=? AND kind='network'
                  UNION SELECT dst FROM edges WHERE src=? AND kind='network'"""
        params.extend([seed] * 3)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='entity_keys'").fetchone():
            refs += """ UNION SELECT b.event_id FROM entity_keys a JOIN entity_keys b
                        USING(scope,basis,value) WHERE a.event_id=?"""
            params.append(seed)
        filters.append("id IN (" + refs + ")")
    sql = "SELECT " + graph.COLUMNS + ",meta FROM events WHERE " + " AND ".join(filters)
    rows = db.execute(sql + " ORDER BY t,id LIMIT ? OFFSET ?", (*params, limit+1, offset)).fetchall()
    events, by_id, grouped = [], {}, defaultdict(list)
    for row in rows[:limit]:
        event = dict(row)
        meta = json.loads(event.pop("meta"))
        event.update(scope=meta.get("scope"), action=meta.get("action", event["op"]),
                     principal=meta.get("principal"), resource=meta.get("resource"),
                     request=meta.get("request"), boundary=event["lo"] < lo or event["hi"] >= hi)
        if event['scope']:
            for basis in KEYS:
                if _usable(event[basis]):
                    grouped[(event['scope'], basis, event[basis])].append(event)
        events.append(event)
        by_id[event['id']] = event
    matches = []

    def match(a, b, basis):
        matches.append(dict(src=a["id"], dst=b["id"], basis=basis,
                            order="before" if a["hi"] < b["lo"] else "overlap", candidate=True))

    for (_, basis, _), members in grouped.items():
        # Linear display budget, adjacent observations only. In focused mode
        # show the reason each observation shares a key with the anchor.
        if seed in by_id and by_id[seed] in members:
            for row in members:
                anchor = by_id[seed]
                if row is not anchor:
                    a, b = sorted((row, anchor), key=lambda e: (e['t'], e['id']))
                    match(a, b, basis)
        else:
            for a, b in zip(members, members[1:]):
                match(a, b, basis)
    for pos in range(0, len(events), 400):
        store._check_cancel(cancelled)
        keys = [e['id'] for e in events[pos:pos+400]]
        marks = ','.join('?' for _ in keys)
        for key, source, line in db.execute("SELECT event_id,source_id,line_no FROM observations "
                                           "WHERE status='added' AND event_id IN ("+marks+")", keys):
            by_id[key].update(source_id=source, line_no=line)
        for a, b in db.execute("SELECT src,dst FROM edges WHERE kind='network' AND src IN ("+marks+")", keys):
            if b in by_id:
                match(by_id[a], by_id[b], "network")
    matches.sort(key=lambda x: (by_id[x["src"]]["t"], x["src"], x["dst"], x["basis"]))
    return dict(events=events, matches=matches, hosts=sorted({r["host"] for r in events}),
                next_offset=offset+limit if len(rows) > limit else None, truncated=len(rows)>limit,
                scope="page", snapshot_id=db.execute("SELECT value FROM metadata WHERE key='snapshot_id'").fetchone()[0])
