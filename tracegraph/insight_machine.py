"""Bounded multi-host playback with closed intervals and scoped version histories."""
from __future__ import annotations

from collections import defaultdict
from itertools import groupby
import json

from . import graph, history, observed, store
from .cloud import _usable

TRACKS, CHANGES, FRAMES = 128, 64, 180
LABELS = {
    "group_add": ("加入组记录", "Group addition logged"), "group_remove": ("移出组记录", "Group removal logged"),
    "account_enabled": ("账户启用记录", "Account enablement logged"),
    "account_disabled": ("账户停用记录", "Account disablement logged"),
    "account_created": ("账户创建记录", "Account creation logged"),
    "account_deleted": ("账户删除记录", "Account deletion logged"),
    "absent": ("未观测", "Not observed"), "uncertain": ("时序或版本待核", "Unresolved time or version"),
    "created": ("创建", "Created"), "terminated": ("退出", "Exited"),
    "observed": ("活动", "Activity"), "read_only": ("读取", "Read"),
    "replaced": ("完整写入", "Replacement"), "deleted": ("删除记录", "Deletion observed"),
    "partial": ("局部写入", "Partial write"), "path_observed": ("路径记录", "Path observation"),
    "change_request": ("权限变更请求", "Permission request"), "changed": ("目录变更记录", "Directory change"),
    "sign_in": ("登录", "Sign-in"), "sign_out": ("登出", "Sign-out"), "failed": ("失败", "Failed"),
    "unknown": ("未知", "Unknown"), "registry": ("注册表操作", "Registry observation"),
    "registry_write": ("注册表写入", "Registry write"), "registry_delete": ("注册表删除", "Registry deletion"),
    "added": ("新增记录", "Added"), "not_in_later_export": ("后续副本未列出", "Absent from later copy"),
    "metadata_changed": ("元数据有变", "Metadata changed"), "block_changed": ("区块有变", "Block changed"),
    "inventory": ("清单快照", "Inventory snapshot"), "partial_inventory": ("清单截断", "Capped inventory"),
    "sent": ("发送", "Sent"), "received": ("接收", "Received"),
}
KINDS = {"process": "P", "file": "F", "permission": "A", "registry": "R", "session": "S", "network": "N",
         "disk": "D", "vm": "V", "memory": "M"}


def _sample(items, limit):
    if len(items) <= limit:
        return items
    return [items[i*(len(items)-1)//(limit-1)] for i in range(limit)]


def _read(db, start, end, at, cancelled):
    rows = []
    consumed = 0
    sql = f"""SELECT {graph.COLUMNS},meta FROM events
              WHERE t>=? AND lo>=? AND hi<? AND lo<=? ORDER BY t DESC,id DESC LIMIT 2001"""
    boundary = 0
    for row in db.execute(sql, (start, start, end, at)):
        store._check_cancel(cancelled)
        consumed += sum(len(x) for x in row if isinstance(x, str))
        if len(rows) >= 2000 or consumed > observed.MAX_CHARS:
            return rows, boundary, True
        event = dict(row)
        event["meta"] = json.loads(event["meta"])
        rows.append(event)
        if event["hi"] > at:
            boundary += 1
    return rows, boundary, False


def _claims(event):
    meta = event["meta"]
    for kind, scope, key, label, status, reasons in history._claims(event):
        if kind not in KINDS:
            continue
        # File paths and PIDs cannot establish identity. Preserve single observations.
        if kind == "permission":
            action = meta.get("action", "")
            if event["kind"] in ("ad","evtx") and action in history.PERMISSION:
                if action.endswith("GROUP_MEMBER_ADDED"):
                    status = "group_add"
                elif action.endswith("GROUP_MEMBER_REMOVED"):
                    status = "group_remove"
                else:
                    status = {"USER_ENABLED":"account_enabled","USER_DISABLED":"account_disabled",
                              "USER_CREATED":"account_created","USER_DELETED":"account_deleted"}.get(action,status)
            target = meta.get("resource")
            if _usable(target) and _usable(meta.get("scope")):
                key, label = target, target
        yield kind, scope, key, label, status, bool(reasons)
    if meta.get("provider")=="plugin:TraceGraphForensics" and event["kind"]=="plugin":
        category, _, status = meta.get("action","").partition("_")
        identity = meta.get("resource")
        if (category in ("disk","vm","memory","hive","revisions") and status in (
                "added","metadata_changed","observed","block_changed","not_in_later_export",
                "inventory","partial_inventory") and _usable(identity)):
            domain = {"hive":"registry","revisions":"file"}.get(category,category)
            yield domain, observed.source_scope(event), identity, identity, status, status in (
                "not_in_later_export","partial_inventory")
    if meta.get("object_type") == "REGISTRY":
        identity = event["object"] if _usable(event["object"]) else event["id"]
        state = {"WRITE":"registry_write", "DELETE":"registry_delete"}.get(meta.get("action"), "registry")
        yield "registry", observed.source_scope(event), identity, identity, state, True
    if (meta.get("provider") or "").casefold() == "microsoft-windows-sysmon" and meta.get("event_id") in (12,13,14):
        # Native normalized Sysmon fields don't retain the target key or value.
        yield "registry", observed.source_scope(event), event["id"], event["id"], "registry", True


def _track(items, kind, at, zh, barrier):
    def text(status):
        return LABELS[status][int(not zh)]
    # Retain each observation with its own source reference, but never infer
    # that the ID order in an overlapping group is a valid lifecycle order.
    relevant = [item for item in items if item[0]["lo"] <= at]
    if not relevant:
        return text("absent"), False, []
    relevant.sort(key=lambda item: (item[0]["lo"], item[0]["hi"], item[0]["id"]))
    blocks = []
    high = observed.MIN - 1
    for item in relevant:
        if item[0]["lo"] > high:
            blocks.append([])
        blocks[-1].append(item)
        high = max(high, item[0]["hi"])
    version, stopped, known = 0, False, text("absent")
    uncertain, changes = False, []
    for block in blocks:
        applied = []
        for e, status, weak in block:
            if kind == "file" and status == "read_only":
                if e["hi"] <= at:
                    changes.append(dict(t=e["hi"], event_id=e["id"], status=text(status)))
                if known == text("absent"):
                    known, uncertain = text("unknown"), True
            else:
                applied.append((e, status, weak))
        if not applied:
            continue
        for e, status, weak in applied:
            ambiguous = len(applied) > 1 or e["hi"] > at
            if kind == "process" and stopped:
                ambiguous = True
            if kind == "file" and barrier >= e["lo"]:
                ambiguous = True
            stopped |= status == "terminated"
            known = text("uncertain" if ambiguous else status)
            if not ambiguous and status == "replaced":
                version += 1
                known += f" · v{version}"
            uncertain = weak or ambiguous
            if e["hi"] <= at:
                changes.append(dict(t=e["hi"], event_id=e["id"], status=known))
    if kind == "file" and barrier >= observed.MIN and barrier >= relevant[-1][0]["lo"]:
        known, uncertain = text("uncertain"), True
    changes.sort(key=lambda c: (c["t"], c["event_id"]))
    return known, uncertain, changes


def playback(db, query, params, zh, masked, cancelled):
    start, end = query.get("start", observed.MIN), query.get("end", observed.MAX)
    at = graph.integer(params.get("at", end-1), start, end-1)
    rows, boundary, limited = _read(db, start, end, at, cancelled)
    complete = sorted((e for e in rows if e["hi"] <= at), key=lambda e: (e["hi"], e["id"]))
    if "at" not in params:
        at = complete[-1]["hi"] if complete else max(start, min(0, end-1))
    default = complete[0]["hi"] if complete else at
    previous = graph.integer(params.get("compare_at", default), start, at)
    hosts, frames, n = set(), [], 0
    for t, items in groupby(complete, key=lambda e: e["hi"]):
        for event in items:
            n += 1
            hosts.add((observed.source_scope(event), event["host"]))
        frames.append(dict(t=t, events=n, hosts=len(hosts)))
    groups = defaultdict(list)
    metadata = {}
    for row in rows:
        for kind, scope, key, label, status, weak in _claims(row):
            identifier = observed.token(kind, scope, row["host"], key)
            metadata[identifier] = (kind, scope, row["host"], label)
            groups[identifier].append((row, status, weak))
    # Exclude histories made up entirely of not-yet-complete observations.
    group_ids = [k for k, g in groups.items() if any(e["hi"]<=at for e, _, _ in g)]
    group_ids.sort(key=lambda k: (-max(e["hi"] for e, _, _ in groups[k] if e["hi"]<=at), k))
    limited |= len(group_ids) > TRACKS
    def alias(kind, value, scope):
        if not masked:
            return value[:180]
        # A host keeps the same alias while the playhead moves through this query.
        return kind + observed.token(params["run_id"],kind,scope,value)[:10]
    tracks = []
    for key in group_ids[:TRACKS]:
        store._check_cancel(cancelled)
        kind, scope, host, label = metadata[key]
        items = groups[key]
        before_barrier = after_barrier = observed.MIN - 1
        if kind == "file":
            sample = items[0][0]
            if sample["op"] in ("read", "replace", "partial") and _usable(sample["object"]):
                barriers = db.execute("""SELECT max(CASE WHEN lo<=? THEN hi END),max(hi)
                       FROM conflicted_writes WHERE kind=? AND host=? AND object=? AND lo<=?""",
                       (previous, sample["kind"], host, sample["object"], at)).fetchone()
                before_barrier, after_barrier = (v if v is not None else observed.MIN - 1 for v in barriers)
        before, was, _ = _track(items, kind, previous, zh, before_barrier)
        after, now, changes = _track(items, kind, at, zh, after_barrier)
        cut = len(changes)>CHANGES
        limited |= cut
        tracks.append(dict(id=observed.token(params["run_id"],key), kind=kind, label=alias(KINDS[kind], str(label), (scope,host)),
                           host=alias("H", host, scope), before=before, after=after,
                           uncertain=bool(now or was or cut or limited),
                           changes=_sample(changes, CHANGES), total=len(changes)))
    summary = (f"时间窗内有 {n} 条已完成观测，{boundary} 条跨越截止时间。版本号仅计窗口内的明确替换。"
               "权限记录不能证明实际生效。重叠区间不按编号推断顺序。" if zh else
               f"{n} complete observations and {boundary} spanning the cutoff. Revisions count visible replacements "
               "in this window. Permission records do not establish effective access. Overlaps remain unordered.")
    return dict(summary=summary, limited=bool(limited or len(frames)>FRAMES), at=at, compare_at=previous,
                frames=_sample(frames, FRAMES), tracks=tracks, events=n, hosts=len(hosts), boundary=boundary)
