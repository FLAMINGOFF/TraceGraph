"""Time-filtered co-observations of scoped identities, assets and process instances."""
from __future__ import annotations

from . import observed, store
from .adapters import canonical
from .cloud import KEYS, _usable


def evaluate(db, params, cancelled=lambda: False):
    rows, truncated = observed.events(db, params, cancelled)
    nodes, links, hosts = {}, {}, {}
    by_id = {row["id"]: row for row in rows}
    unresolved = 0

    def record(bucket, key, event, **fields):
        # An entity taking two roles within one row still has one observation.
        if key not in bucket:
            bucket[key] = dict(**fields, event_id=event["id"], first=event["lo"], last=event["hi"],
                               count=0, prior=None)
        current = bucket[key]
        if current["prior"] != event["id"]:
            current.update(count=current["count"] + 1, prior=event["id"])
        current.update(first=min(current["first"], event["lo"]), last=max(current["last"], event["hi"]))

    def node(e, typ, scope, label):
        key = observed.token(typ, scope, label)
        record(nodes, key, e, type=typ, id=key, scope=scope, label=label)
        return key

    def link(e, left, right, kind, target=None):
        if left and right and left != right:
            key = left, right, kind
            record(links, key, e, src=left, dst=right, kind=kind, candidate=True, target_event=target)

    for e in rows:
        store._check_cancel(cancelled)
        m, ns = e["meta"], observed.source_scope(e)
        local = canonical([ns, e["host"]])
        host = hosts[e["id"]] = node(e, "host", ns, e["host"])
        identifiers = {}
        for key in KEYS:
            value, scope = m.get(key), m.get("scope")
            if not _usable(value):
                continue
            if not _usable(scope):
                unresolved += 1
                continue
            identifiers[key] = node(e, key, scope, value)
            link(e, host, identifiers[key], key)
        resource = identifiers.get("resource")
        link(e, identifiers.get("principal"), resource, "principal_resource")
        link(e, identifiers.get("request"), resource, "request_resource")
        if e["kind"] == "docker" and _usable(m.get("container")):
            container = node(e, "container", local, m["container"])
            link(e, host, container, "container")
            if (m.get("scope") or "").startswith("k8s:"):
                link(e, container, resource, "container_resource")
        process = None
        if observed.actor_key(e):
            process = node(e, "process", local, e["actor"])
            link(e, host, process, "actor")
        if not _usable(e["object"]):
            continue
        if e["op"] == "create":
            child = node(e, "process", local, e["object"])
            link(e, process or host, child, "created")
        elif e["op"] in ("read", "partial", "replace"):
            # Sysmon filename-only records are deliberately not file instances.
            file = node(e, "file", local, e["object"])
            link(e, host, file, "file")
            link(e, process, file, "process_file")

    # A cross-host network relation needs the existing, uniquely matched
    # sensor bridge. IP equality, ports and hostnames never create such a link.
    edges, _ = observed.projection(db, set(by_id), cancelled)
    for src, dst, kind in sorted(edges, key=lambda item: (by_id[item[0]]["t"], item)):
        if kind == "network":
            # The later endpoint must exist before the slider reveals a link.
            link(by_id[dst], hosts[src], hosts[dst], "network", src)
    for item in (*nodes.values(), *links.values()):
        item.pop("prior")
    return dict(observed=len(rows), truncated=truncated, unscoped=unresolved, interpretation="coobservations_only",
                nodes=sorted(nodes.values(), key=lambda v: (-v["count"], v["type"], v["id"])),
                links=sorted(links.values(), key=lambda v: (-v["count"], v["kind"], v["src"], v["dst"])))
