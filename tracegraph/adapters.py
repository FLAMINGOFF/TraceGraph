"""Conservative, versioned adapters. No event is linked by a PID or a path."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

PARSER = "tracegraph.sources/4"
KINDS = {"replay", "ecar", "ecar-bro", "bro", "evtx", "sysmon", "auditd",
         "zeek", "suricata", "pcap", "cloudtrail", "azure", "gcp", "guardduty", "aws-vpc",
         "entra", "defender", "gcp-vpc", "k8s-audit", "k8s-pod", "docker", "ad", "plugin"}
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ZERO_ID = "00000000-0000-0000-0000-000000000000"
ALIAS = {
    "src_ip": ("src_ip", "id.orig_h", "src_addr", "source_ip"),
    "dest_ip": ("dest_ip", "id.resp_h", "dst_ip", "dest_addr", "destination_ip"),
    "src_port": ("src_port", "id.orig_p", "source_port"),
    "dest_port": ("dest_port", "id.resp_p", "dst_port", "destination_port"),
    "proto": ("proto", "protocol", "ip_protocol"),
    "sensor": ("sensor", "sensor_id"),
    "bro_id": ("bro_id", "bro-id"),
}


class InvalidRow(ValueError):
    """An error code safe for the quarantine table."""


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def event_id(kind: str, host: str, origin_id: str) -> str:
    """IDs are local to a case. A bridge refers to a host event, not a new flow."""
    if kind == "replay":
        return origin_id
    prefix = "ecar" if kind == "ecar-bro" else kind
    return prefix + ":" + hashlib.sha256(canonical([host, origin_id]).encode()).hexdigest()


def _text(value, *, required=False):
    if value is None or value == "":
        if not required:
            return None
    if not isinstance(value, str) or not value.strip() or "\0" in value or len(value) > 4096:
        raise InvalidRow("INVALID_TEXT")
    return value


def _entity(value):
    return None if value in (None, "", "-", ZERO_ID, -1, "-1", 0, "0") else _text(value)


def _int(value):
    if type(value) is not int or not -(2**63) <= value < 2**63:
        raise InvalidRow("INVALID_INTEGER")
    return value


def _us(value, scale):
    """Interpret numeric wire times by field, never by number of digits."""
    if isinstance(value, str) and "T" in value:
        try:
            if re.search(r"[.,]\d{7,}", value):
                raise InvalidRow("SUBMICROSECOND_TIME")
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is None:
                raise InvalidRow("MISSING_TIMEZONE")
            delta = dt - EPOCH
            return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
        except (ValueError, OverflowError) as exc:
            if isinstance(exc, InvalidRow):
                raise
            raise InvalidRow("INVALID_TIME") from None
    try:
        number = Decimal(str(value)) * scale
        if not number.is_finite() or abs(number) >= 2**63 or number != number.to_integral_value():
            raise InvalidRow("INVALID_TIME")
        return int(number)
    except (InvalidOperation, ArithmeticError):
        raise InvalidRow("INVALID_TIME") from None


def _network(row, props, kind):
    data = {}
    for key, aliases in ALIAS.items():
        values = [obj[k] for obj in (row, props) for k in aliases if obj.get(k) not in (None, "", "-")]
        if not values:
            continue
        if key.endswith("_port"):
            if not all(re.fullmatch(r"[0-9]{1,5}", str(v)) and int(v) <= 65535 for v in values):
                raise InvalidRow("INVALID_PORT")
            values = list(map(int, values))
        else:
            values = [_text(str(v) if type(v) is int else v, required=True) for v in values]
        if len(set(values)) > 1:
            raise InvalidRow("FIELD_CONFLICT")
        data[key] = values[0].lower() if key == "proto" else values[0]
    if kind == "bro":
        data["bro_id"] = _text(row.get("uid") or data.get("bro_id"), required=True)
    return data


def _op(obj, action, props):
    if obj == "FILE":
        if action == "READ":
            return "read"
        if action == "REPLACE" or (action == "WRITE" and props.get("full_replace") is True):
            return "replace"
        if action in {"WRITE", "MODIFY", "APPEND", "PARTIAL", "TRUNCATE", "DELETE", "CREATE"}:
            return "partial"
    if obj == "PROCESS" and action == "CREATE":
        return "create"
    if obj == "FLOW":
        return {"SEND": "send", "RECEIVE": "receive", "RECV": "receive"}.get(action, "flow")
    return "other"


def normalize(row: dict, kind: str, fallback: str, *, offset_us=0, uncertainty_us=0, plugin=None) -> tuple:
    """Return an events tuple in schema order or an (event_id, bro_id, sensor) bridge."""
    if not isinstance(row, dict):
        raise InvalidRow("EXPECTED_OBJECT")
    extra = 0
    if kind == "plugin":
        from .cloud import project_plugin
        if plugin is None:
            raise InvalidRow("INVALID_PLUGIN")
        host, origin, actor, target, op, t, pid, meta, extra = project_plugin(row, fallback, plugin)
        row = {}
    elif kind == "replay":
        host, origin, actor, target = (_text(row.get(k), required=True)
                                       for k in ("host", "id", "actor", "object"))
        op = row.get("op")
        if op not in ("read", "replace", "partial"):
            raise InvalidRow("UNKNOWN_OPERATION")
        t = _int(row.get("t")) * 1_000_000
        meta = {}
        pid = row.get("pid")
    elif kind not in ("ecar", "ecar-bro", "bro"):
        from .formats import normalize_external
        host, origin, actor, target, op, t, pid, meta, extra = normalize_external(row, kind, fallback)
    else:
        props = row.get("properties", {})
        if not isinstance(props, dict):
            raise InvalidRow("INVALID_PROPERTIES")
        meta = _network(row, props, kind)
        if kind == "bro":
            host = _text(row.get("hostname") or meta.get("sensor") or "bro", required=True)
            # Repeated Zeek UIDs can legitimately occur in separate observations.
            origin = _entity(row.get("id")) or fallback
            actor, target, op = None, meta["bro_id"], "bro"
        else:
            host = _text(row.get("hostname"), required=True)
            origin = _entity(row.get("id"))
            if kind == "ecar-bro":
                if origin is None or "bro_id" not in meta:
                    raise InvalidRow("UNRESOLVED_BRIDGE")
                return event_id(kind, host, origin), meta["bro_id"], meta.get("sensor", "")
            origin = origin or fallback
            actor, target = _entity(row.get("actorID")), _entity(row.get("objectID"))
            obj, action = (_text(row.get(k), required=True).upper() for k in ("object", "action"))
            op = _op(obj, action, props)
            meta.update(object_type=obj, action=action)
            if obj in ("HOST", "USER") or row.get("actor_type", "").upper() == "HOST":
                actor = None
        fields = [("timestamp_ms", 1000), ("timestamp", 1000)]
        if kind == "bro":
            fields.append(("ts", 1_000_000))
        times = {_us(row[key], scale) for key, scale in fields if key in row}
        if len(times) != 1:
            raise InvalidRow("TIME_CONFLICT" if times else "MISSING_TIME")
        t = times.pop()
        pid = row.get("pid")
    if pid in (None, -1, 0, "-1", "0", ""):
        pid = None
    else:
        pid = _int(pid)
    t += _int(row.get("offset_us", 0)) + _int(offset_us)
    spread = _int(row.get("uncertainty_us", 0))
    if spread < 0 or _int(uncertainty_us) < 0:
        raise InvalidRow("INVALID_TIME")
    spread += uncertainty_us
    lo, hi = t - spread, t + spread + extra
    if lo < -62135596800000000 or hi > 253402300799999999:
        raise InvalidRow("INVALID_TIME")
    return (event_id(kind, host, origin), t, lo, hi, host, actor, pid, target, op, origin,
            kind, canonical(meta))
