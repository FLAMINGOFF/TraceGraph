"""Passive readers for local event exports. Never open a path mentioned inside a record."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import ipaddress
import re
import struct
import uuid

from .adapters import InvalidRow, _text, _us, _int, _network, canonical

WINDOWS = {"evtx", "sysmon", "ad"}
CLOUD = {"cloudtrail", "azure", "gcp"}
MAX_RECORD = 8 * 1024 * 1024


def _first(*values):
    return next((v for v in values if v not in ("", None, "-")), None)


def _string(value):
    if value in (None, "-", ""):
        return None
    return _text(str(value) if type(value) is int else value, required=True)


def _number(value):
    if isinstance(value, str):
        if not re.fullmatch(r"(?:[0-9]{1,19}|0[xX][a-fA-F0-9]{1,16})", value):
            raise InvalidRow("INVALID_INTEGER")
        value = int(value, 16 if value.lower().startswith("0x") else 10)
    return _int(value)


def _dict(obj):
    return obj if isinstance(obj, dict) else {}


def _attributes(obj):
    return _dict(_dict(obj).get("#attributes", obj))


def _guid(value):
    if not value or value == "-":
        return None
    try:
        guid = uuid.UUID(_text(value, required=True))
    except ValueError:
        return None
    return str(guid) if guid.int else None


def _clock(v):
    """Preserve sub-microsecond precision as a closed uncertainty interval."""
    if not isinstance(v, str):
        raise InvalidRow("MISSING_TIME")
    v = v.removesuffix(" UTC")
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:?\d\d)", v):
        raise InvalidRow("INVALID_TIME")
    match = re.search(r"\.\d{6}(\d+)", v)
    if match:
        lo = _us(v[:match.start(1)] + v[match.end(1):], 1)
        return lo, int(int(match.group(1)) != 0)
    return _us(v, 1), 0


def _seconds(v):
    try:
        us = Decimal(str(v)) * 1_000_000
        if not us.is_finite() or abs(us) >= 2**63:
            raise InvalidRow("INVALID_TIME")
        t = int(us.to_integral_value(rounding="ROUND_FLOOR"))
        return t, int(us != t)
    except (InvalidOperation, ArithmeticError):
        raise InvalidRow("INVALID_TIME") from None


def _windows(row, kind, fallback):
    event = _dict(row.get("Event", row))
    winlog = _dict(event.get("winlog"))
    system = _dict(event.get("System", event))
    fields = _dict(event.get("EventData", winlog.get("event_data", event)))
    raw_code = _first(system.get("EventID"), event.get("Id"), winlog.get("event_id"))
    code = _number(raw_code.get("#text") if isinstance(raw_code, dict) else raw_code)
    if not 0 <= code <= 65535:
        raise InvalidRow("INVALID_EVENT_ID")
    raw_time = system.get("TimeCreated")
    value = _first(_attributes(raw_time).get("SystemTime"),
                   _dict(system.get("TimeCreated_attributes")).get("SystemTime"),
                   raw_time if isinstance(raw_time, str) else None, row.get("@timestamp"),
                   row.get("timestamp"))
    if not value and fields.get("UtcTime"):
        value = str(fields["UtcTime"]).replace(" ", "T")
        if not re.search(r"(?:Z|[+-]\d\d:?\d\d)$", value):
            value += "Z"
    t, extra = _clock(value)
    host = _text(_first(system.get("Computer"), event.get("MachineName"), winlog.get("computer_name"),
                        row.get("hostname"), _dict(row.get("host")).get("name")), required=True)
    prov = system.get("Provider")
    provider = _string(_first(_attributes(prov).get("Name"), _dict(system.get("Provider_attributes")).get("Name"),
                              prov if isinstance(prov, str) else None, event.get("ProviderName"),
                              winlog.get("provider_name")))
    channel = _string(_first(system.get("Channel"), event.get("LogName"), winlog.get("channel")))
    record = _string(_first(system.get("EventRecordID"), event.get("RecordId"), winlog.get("record_id")))
    origin = canonical([channel, record, value]) if record and channel else fallback
    sysmon = (provider or "").casefold() == "microsoft-windows-sysmon" or (
        not provider and ((channel or "").casefold() == "microsoft-windows-sysmon/operational" or kind == "sysmon"))
    if kind == "sysmon" and not sysmon:
        raise InvalidRow("PROVIDER_CONFLICT")
    if sysmon:
        provider = provider or "Microsoft-Windows-Sysmon"
    action = "EVENT"
    op = "activity"
    actor = target = None
    pid = _first(fields.get("ProcessId"), fields.get("NewProcessId"))
    if sysmon:
        actor = _guid(fields.get("ProcessGuid"))
        if code == 1:
            action, op = "CREATE", "create"
            actor, target = _guid(fields.get("ParentProcessGuid")), actor
            pid = fields.get("ParentProcessId")
        elif code == 3:
            action, op = "CONNECT", "flow"
        elif code in (11, 23, 26):
            action, op = ("CREATE" if code == 11 else "DELETE"), "file"
        elif code == 5:
            action, op = "TERMINATE", "process"
        elif code == 22:
            action, op = "DNS", "dns"
    elif provider == "Microsoft-Windows-Security-Auditing":
        action = {4624: "LOGON", 4625: "LOGON_FAILED", 4634: "LOGOFF",
                  4688: "PROCESS_START", 4689: "PROCESS_END"}.get(code, action)
        if code in (4624, 4625, 4634):
            op = "auth"
    meta = dict(event_id=code, channel=channel, provider=provider, record_id=record, action=action,
                object_type={"file": "FILE", "flow": "FLOW", "auth": "ACCOUNT", "dns": "DNS"}.get(
                    op, "PROCESS" if sysmon else "WINDOWS"),
                image=_string(_first(fields.get("Image"), fields.get("NewProcessName"), fields.get("ProcessName"))),
                parent_image=_string(fields.get("ParentImage")), target_filename=_string(fields.get("TargetFilename")))
    if kind == "ad" and provider != "Microsoft-Windows-Security-Auditing":
        raise InvalidRow("PROVIDER_CONFLICT")
    if provider == "Microsoft-Windows-Security-Auditing":
        from .cloud import windows
        windows(meta, fields)
    if code == 1 and sysmon:
        meta["child_pid"] = _number(fields["ProcessId"]) if fields.get("ProcessId") else None
    if op == "flow" or op == "auth":
        meta.update(_network(dict(src_ip=_first(fields.get("SourceIp"), fields.get("IpAddress")),
                                  src_port=_first(fields.get("SourcePort"), fields.get("IpPort")),
                                  dest_ip=fields.get("DestinationIp"), dest_port=fields.get("DestinationPort"),
                                  proto=fields.get("Protocol")), {}, kind))
    # Paths are display attributes, never file identity. No command lines in the index.
    if op == "file":
        target = meta["target_filename"]
    if op == "dns":
        target = _string(fields.get("QueryName"))
    return host, origin, actor, target, op, t, pid, meta, extra


def audit_record(text):
    # Accept keyed kernel auditd messages. Separate observations of a common
    # audit serial are not separate process instances or duplicate event IDs.
    match = re.search(r'(?:^|\s)msg=audit\(([0-9]+(?:\.[0-9]+)?):([0-9]+)\):', text)
    if not match:
        raise InvalidRow("INVALID_AUDIT_RECORD")
    row = {"timestamp": match[1], "serial": match[2]}
    for key, value in re.findall(r'(?:^|\s)(\w+)=("[^"]*"|\'[^\']*\'|\S+)', text):
        if key not in ("node", "type", "pid", "ppid", "exe", "syscall", "success", "comm"):
            continue
        if key in row:
            raise InvalidRow("DUPLICATE_KEY")
        row[key] = value[1:-1] if value[:1] in ('"', "'") else value
    return row


def _audit(row, fallback, source):
    data = _dict(row.get("data", row))
    stamp = _first(row.get("timestamp"), row.get("ts"), row.get("@timestamp"))
    t, extra = _clock(stamp) if isinstance(stamp, str) and "T" in stamp else _seconds(stamp)
    host = _string(_first(row.get("node"), row.get("hostname"), _dict(row.get("host")).get("name"))) or source
    action = _text(_first(row.get("type"), row.get("record_type")), required=True).upper()
    serial = _string(_first(row.get("serial"), row.get("sequence")))
    meta = dict(action=action, event_type=action, object_type="AUDIT", serial=serial,
                image=_string(data.get("exe")), syscall=_string(data.get("syscall")),
                success=_string(data.get("success")))
    target = canonical([t, serial]) if serial else None
    return host, fallback, None, target, "audit", t, data.get("pid"), meta, extra


def _cloud(row, kind, fallback, source):
    if kind == "cloudtrail":
        stamp = row.get("eventTime")
        provider, action = row.get("eventSource"), row.get("eventName")
        host = row.get("recipientAccountId")
        target = row.get("requestID")
        origin = row.get("eventID")
        remote = row.get("sourceIPAddress")
    elif kind == "azure":
        stamp = _first(row.get("eventTimestamp"), row.get("time"))
        operation = row.get("operationName")
        action = operation.get("value") if isinstance(operation, dict) else operation
        provider = "azure"
        host = _first(row.get("subscriptionId"), row.get("tenantId"))
        target = row.get("resourceId")
        origin = row.get("eventDataId")
        remote = _dict(row.get("httpRequest")).get("clientIpAddress")
    else:
        stamp = row.get("timestamp")
        payload = _dict(row.get("protoPayload"))
        provider, action = payload.get("serviceName"), payload.get("methodName")
        host = _dict(_dict(row.get("resource")).get("labels")).get("project_id")
        target, origin = payload.get("resourceName"), row.get("insertId")
        if origin and row.get("logName"):
            origin = canonical([_string(row["logName"]), _string(origin), stamp])
        remote = _dict(payload.get("requestMetadata")).get("callerIp")
    t, extra = _clock(stamp)
    name = _text(action, required=True)
    meta = dict(action=name, event_type=name, object_type="CLOUD", provider=_string(provider) or kind)
    try:
        meta["src_ip"] = str(ipaddress.ip_address(_string(remote)))
    except ValueError:
        pass
    from .cloud import enrich
    enrich(meta, row, kind)
    return (_string(host) or source, _string(origin) or fallback, None, _string(target),
            "cloud", t, None, meta, extra)


def project(row, kind, fallback):
    source = kind + "-" + fallback[1:65]
    if kind in WINDOWS:
        return _windows(row, kind, fallback)
    if kind in CLOUD:
        return _cloud(row, kind, fallback, source)
    if kind == "auditd":
        return _audit(row, fallback, source)
    if kind not in {"zeek", "suricata", "pcap"}:
        from .cloud import project as project_extra
        return project_extra(row, kind, fallback, source)
    meta = _network(row, {}, kind)
    host = _string(row.get("hostname")) or meta.get("sensor") or source
    meta["object_type"] = "FLOW"
    if kind == "zeek":
        t, extra = _seconds(row.get("ts"))
        uid = _text(row.get("uid"), required=True)
        meta.update(bro_id=uid, action="CONNECTION", event_type="conn")
        return host, fallback, None, uid, "bro", t, None, meta, extra
    if kind == "suricata":
        t, extra = _clock(row.get("timestamp"))
        action = _text(row.get("event_type"), required=True)
        alert = _dict(row.get("alert"))
        meta.update(event_type=action, action=action.upper(), signature=_string(alert.get("signature")),
                    signature_id=_string(alert.get("signature_id")), category=_string(alert.get("category")),
                    severity=_number(alert["severity"]) if alert.get("severity") is not None else None)
        return (host, fallback, None, _string(row.get("flow_id")), "alert" if action == "alert" else "flow",
                t, None, meta, extra)
    if kind == "pcap":
        meta.update(action="PACKET", event_type="packet", captured_bytes=row["captured_bytes"],
                    wire_bytes=row["wire_bytes"], link_type=row["link_type"])
        return host, fallback, None, None, "packet", row["t"], None, meta, row["extra"]
    raise InvalidRow("UNKNOWN_SOURCE")


def normalize_external(row, kind, fallback):
    host, origin, actor, target, op, t, pid, meta, extra = project(row, kind, fallback)
    pid = None if pid in (None, "", "0", 0, "-") else _number(pid)
    return host, origin, actor, target, op, t, pid, {k: v for k, v in meta.items() if v is not None}, extra


def zeek_header(line, fields):
    """Track Zeek tabular state during sequential reads, including resumed ones."""
    if line.startswith(b"#separator ") and line.rstrip(b"\r\n") not in (b"#separator \\x09", b"#separator \t"):
        raise ValueError("UNSUPPORTED_ZEEK_SEPARATOR")
    if line.startswith(b"#path\t") and line.rstrip(b"\r\n") != b"#path\tconn":
        raise ValueError("NOT_ZEEK_CONN")
    if line.startswith(b"#fields\t"):
        fields = line.rstrip(b"\r\n").decode("utf8").split("\t")[1:]
        if len(fields) > 512 or len(set(fields)) != len(fields) or not {"ts", "uid"}.issubset(fields):
            raise ValueError("INVALID_ZEEK_HEADER")
    return fields


def _packet(meta, data):
    """Read only framing and IP/transport header fields. Do not emit packet payload."""
    link = meta["link_type"]
    pos = 0
    if link == 1:  # Ethernet including common 802.1Q / QinQ tags.
        if len(data) < 14:
            return
        proto = data[12:14]
        pos = 14
        while proto in (b"\x81\x00", b"\x88\xa8") and pos + 4 <= len(data):
            proto = data[pos+2:pos+4]
            pos += 4
        if proto not in (b"\x08\x00", b"\x86\xdd"):
            return
    elif link not in (101, 228, 229):  # Raw IPv4 and IPv6.
        return
    segment = data[pos:]
    if not segment:
        return
    version = segment[0] >> 4
    if version == 4 and len(segment) >= 20:
        header = (segment[0] & 15) * 4
        total = int.from_bytes(segment[2:4], "big")
        if not 20 <= header <= min(total, len(segment)):
            return
        protocol = segment[9]
        src, dst = segment[12:16], segment[16:20]
        fragment = int.from_bytes(segment[6:8], "big") & 0x1FFF
        segment = segment[:total]
    elif version == 6 and len(segment) >= 40:
        header, protocol = 40, segment[6]
        src, dst = segment[8:24], segment[24:40]
        # Extension headers/fragments are not interpreted as port pairs.
        fragment = False
        segment = segment[:40 + int.from_bytes(segment[4:6], "big")]
    else:
        return
    meta.update(src_ip=str(ipaddress.ip_address(src)), dest_ip=str(ipaddress.ip_address(dst)),
                proto={6: "tcp", 17: "udp", 1: "icmp", 58: "icmpv6"}.get(protocol, str(protocol)))
    if protocol in (6, 17) and not fragment and header + 4 <= len(segment):
        meta["src_port"], meta["dest_port"] = struct.unpack_from("!HH", segment, header)


def pcap_records(path):
    """Yield (byte offset, original bytes, readable projection) in capture order."""
    flags = {b"\xd4\xc3\xb2\xa1": ("<", 10**6), b"\xa1\xb2\xc3\xd4": (">", 10**6),
             b"\x4d\x3c\xb2\xa1": ("<", 10**9), b"\xa1\xb2\x3c\x4d": (">", 10**9)}
    with path.open("rb") as stream:
        head = stream.read(24)
        if len(head) != 24 or head[:4] not in flags:
            raise ValueError("INVALID_PCAP")
        order, scale = flags[head[:4]]
        major, minor, _, _, snaplen, link = struct.unpack_from(order + "HHIIII", head, 4)
        if (major, minor) != (2, 4) or not snaplen:
            raise ValueError("INVALID_PCAP")
        while True:
            offset = stream.tell()
            frame = stream.read(16)
            if not frame:
                return
            if len(frame) != 16:
                raise ValueError("TRUNCATED_PCAP")
            sec, sub, caplen, wirelen = struct.unpack(order + "IIII", frame)
            if caplen > min(snaplen, wirelen, MAX_RECORD - 16) or sub >= scale:
                raise ValueError("INVALID_PACKET")
            data = stream.read(caplen)
            if len(data) != caplen:
                raise ValueError("TRUNCATED_PCAP")
            micros, remaining = divmod(sub, scale // 1_000_000)
            row = dict(t=sec * 1_000_000 + micros, extra=int(remaining > 0), link_type=link & 0xFFFF,
                       captured_bytes=caplen, wire_bytes=wirelen)
            _packet(row, data)
            yield offset, frame + data, canonical(row)


def evtx_records(path):
    """Pair a checked, allocated native EVTX record with its physical source extent."""
    try:
        from evtx import PyEvtxParser
    except ImportError:
        raise ValueError("EVTX_READER_UNAVAILABLE") from None
    try:
        parser = PyEvtxParser(str(path), number_of_threads=1, validate_checksums=True)
        if not parser.header.checksum_valid:
            raise ValueError("INVALID_EVTX_CHECKSUM")
        chunks = parser.chunks()
        decoded = parser.records_json()
        with path.open("rb") as raw:
            for chunk in chunks:
                if chunk.offset is None or not chunk.header_checksum_valid or not chunk.events_checksum_valid:
                    raise ValueError("INVALID_EVTX_CHECKSUM")
                pos = 512
                limit = chunk.free_space_offset
                if not pos <= limit <= 65536:
                    raise ValueError("INVALID_EVTX_CHUNK")
                while pos < limit:
                    offset = chunk.offset + pos
                    raw.seek(offset)
                    header = raw.read(24)
                    if len(header) != 24 or header[:4] != b"**\0\0":
                        raise ValueError("INVALID_EVTX_RECORD")
                    size, number = struct.unpack_from("<IQ", header, 4)
                    if not 28 <= size <= limit - pos:
                        raise ValueError("INVALID_EVTX_RECORD")
                    record = header + raw.read(size - 24)
                    if len(record) != size or int.from_bytes(record[-4:], "little") != size:
                        raise ValueError("INVALID_EVTX_RECORD")
                    parsed = next(decoded, None)
                    if parsed is None or parsed["event_record_id"] != number:
                        raise ValueError("INVALID_EVTX_SEQUENCE")
                    body = parsed["data"]
                    if len(body.encode("utf8")) > MAX_RECORD:
                        raise ValueError("LINE_LIMIT")
                    yield offset, record, body
                    pos += size
            if next(decoded, None) is not None:
                raise ValueError("INVALID_EVTX_SEQUENCE")
    except (RuntimeError, OverflowError, KeyError, TypeError, IndexError, struct.error):
        raise ValueError("INVALID_EVTX") from None
