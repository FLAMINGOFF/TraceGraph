"""Bounded, fail-closed Sigma subset for normalized offline events only."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable


LEVELS = ("informational", "low", "medium", "high", "critical")
# Review cues, never evidence of an attack or a new graph edge.
BUILTINS = (
    dict(id="tg-egress", title="Outbound flow observed", level="informational",
         logsource={"product": "ecar"}, detection={"selected": {"op": "send"}, "condition": "selected"}),
    dict(id="tg-security-log", title="Windows security log cleared", level="high",
         logsource={"product": "windows", "service": "security"}, tags=["attack.t1685.005"],
         detection={"selected": {"EventID": 1102}, "condition": "selected"}),
    dict(id="tg-task", title="Scheduled task created", level="low",
         logsource={"product": "windows", "service": "security"}, tags=["attack.t1053.005"],
         detection={"selected": {"EventID": 4698}, "condition": "selected"}),
    dict(id="tg-eve", title="Suricata alert observed", level="medium",
         logsource={"product": "suricata"},
         detection={"selected": {"event_type": "alert"}, "condition": "selected"}),
)
# Only previously normalized fields are eligible. In particular, do not parse
# evidence.raw here or make user-provided field names part of SQL.
COLUMNS = ("host", "actor", "op", "pid", "kind", "object", "origin_id")
METADATA = ("event_id", "provider", "channel", "image", "parent_image", "target_filename",
            "action", "object_type", "event_type", "src_ip", "dest_ip", "src_port",
            "dest_port", "proto", "sensor", "signature", "severity", "category",
            "record_id", "child_pid", "syscall", "scope", "principal", "resource", "request",
            "namespace", "phase", "stage", "container", "status", "reporter")
FIELDS = {name: name for name in COLUMNS + METADATA}
FIELDS.update(eventid="event_id", computer="host", processid="process_id", parentprocessid="parent_process_id",
              parentimage="parent_image",
              targetfilename="target_filename", sourceip="src_ip", destinationip="dest_ip",
              sourceport="src_port", destinationport="dest_port", protocol="proto", provider_name="provider")
PRODUCTS = {
    "windows": ("sysmon", "evtx", "ad"), "linux": ("auditd",),
    "aws": ("cloudtrail", "aws-vpc", "guardduty"), "kubernetes": ("k8s-pod", "k8s-audit"),
    **{n: (n,) for n in ("sysmon", "evtx", "auditd", "zeek", "suricata", "pcap",
                          "cloudtrail", "azure", "gcp", "bro", "ecar", "replay", "plugin",
                          "ad", "aws-vpc", "guardduty", "gcp-vpc", "entra", "defender",
                          "k8s-audit", "k8s-pod", "docker")},
}
_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,63}")
_TAG = re.compile(r"attack\.(t[0-9]{4}(?:\.[0-9]{3})?)", re.I)
_MATCH = Callable[[dict], bool]


def _require(ok, code="INVALID_RULE"):
    if not ok:
        raise ValueError(code)


def _documents(text: str):
    _require(type(text) is str and 1 <= len(text) <= 65536, "RULE_SIZE")
    try:
        import yaml
    except ImportError:
        raise ValueError("YAML_UNAVAILABLE") from None

    class RuleLoader(yaml.SafeLoader):
        depth = nodes = 0

        def compose_node(self, parent, index):
            event = self.peek_event()
            _require(not isinstance(event, yaml.AliasEvent) and
                     not getattr(event, "anchor", None) and not getattr(event, "tag", None))
            self.depth += 1
            self.nodes += 1
            _require(self.nodes <= 2048 and self.depth <= 12, "RULE_SIZE")
            node = super().compose_node(parent, index)
            self.depth -= 1
            return node

        def construct_mapping(self, node, deep=False):
            keys = [self.construct_object(k) for k, _ in node.value]
            _require(all(isinstance(k, str) for k in keys) and len(set(keys)) == len(keys))
            return super().construct_mapping(node, deep)

    try:
        docs = list(yaml.load_all(text, Loader=RuleLoader))
    except (yaml.YAMLError, ValueError, OverflowError, TypeError, RecursionError):
        raise ValueError("INVALID_RULE_DOCUMENT") from None
    _require(1 <= len(docs) <= 32, "RULE_SIZE")
    return docs


def _source(source):
    _require(type(source) is dict and source and source.keys() <= {"product", "service", "category"},
             "UNSUPPORTED_LOGSOURCE")
    _require(all(type(v) is str for v in source.values()))
    product = source.get("product", "").casefold()
    service = source.get("service", "").casefold()
    category = source.get("category", "").casefold()
    _require(product in PRODUCTS and service in ("", "security", "sysmon", "auditd") and
             category in ("", "process_creation", "network_connection", "file_event"),
             "UNSUPPORTED_LOGSOURCE")
    if service in ("security", "sysmon"):
        _require(product in ("windows", "sysmon", "evtx", "ad"), "UNSUPPORTED_LOGSOURCE")
    if service == "auditd":
        _require(product in ("linux", "auditd"), "UNSUPPORTED_LOGSOURCE")

    def match(fields):
        if fields["kind"] not in PRODUCTS[product]:
            return False
        channel = str(fields.get("channel", "")).casefold()
        if service == "security" and channel != "security":
            return False
        if (service == "sysmon" and fields["kind"] != "sysmon"
                and str(fields.get("provider", "")).casefold() != "microsoft-windows-sysmon"
                and channel != "microsoft-windows-sysmon/operational"):
            return False
        if category == "process_creation":
            return fields["op"] == "create" or fields.get("action") == "PROCESS_START"
        if category == "network_connection":
            return fields["op"] in ("send", "receive", "flow", "bro")
        if category == "file_event":
            return fields["op"] in ("replace", "partial", "read", "file")
        return True
    return match


def _comparison(name, value):
    key, *mods = name.split("|")
    field = FIELDS.get(key.casefold())
    _require(field, "UNSUPPORTED_RULE_FIELD")
    if mods == ["exists"]:
        _require(type(value) is bool)
        return lambda fields: (fields.get(field) is not None) == value
    every = "all" in mods
    if every:
        mods.remove("all")
    _require(not mods or len(mods) == 1 and mods[0] in {"startswith", "endswith", "contains"},
             "UNSUPPORTED_RULE_MODIFIER")
    op = mods[0] if mods else "exact"
    terms = value if type(value) is list else [value]
    _require(1 <= len(terms) <= 32 and (not every or type(value) is list))
    _require(all(type(t) in (str, int, bool) and 0 < len(str(t)) <= 512 for t in terms))
    _require(not any("*" in str(t) or "?" in str(t) for t in terms), "UNSUPPORTED_RULE_WILDCARD")
    needles = tuple(str(t).casefold() for t in terms)
    combine = all if every else any

    def match(fields):
        if fields.get(field) is None:
            return False
        text = str(fields[field]).casefold()
        if op == "exact":
            return combine(text == s for s in needles)
        if op == "startswith":
            return combine(text.startswith(s) for s in needles)
        if op == "endswith":
            return combine(text.endswith(s) for s in needles)
        return combine(s in text for s in needles)
    return match


def _selector(value):
    entries = value if type(value) is list else [value]
    _require(1 <= len(entries) <= 16)
    tests = []
    for entry in entries:
        _require(type(entry) is dict and 1 <= len(entry) <= 16)
        tests.append([_comparison(name, term) for name, term in entry.items()])
    return lambda fields: any(all(test(fields) for test in alt) for alt in tests)


def _condition(text, selectors):
    """Compile boolean grammar without interpreting Python, regexes or SQL."""
    bad = "UNSUPPORTED_RULE_CONDITION"
    _require(type(text) is str and 0 < len(text) <= 1024, bad)
    tokens = re.findall(r"[a-zA-Z_][a-zA-Z_0-9]*\*?|1|[()]|\S", text)
    _require(1 <= len(tokens) <= 96, bad)
    cursor = 0
    names = set()

    def take(token):
        nonlocal cursor
        if cursor < len(tokens) and tokens[cursor] == token:
            cursor += 1
            return True
        return False

    def atom(depth):
        nonlocal cursor
        _require(depth <= 12 and cursor < len(tokens), bad)
        if take("not"):
            operand = atom(depth + 1)
            return lambda fields: not operand(fields)
        if take("("):
            node = expr(depth + 1)
            _require(take(")"), bad)
            return node
        name = tokens[cursor]
        cursor += 1
        if name in ("1", "all"):
            _require(take("of") and cursor < len(tokens), bad)
            target = tokens[cursor]
            cursor += 1
            _require(target == "them" or target.endswith("*"), bad)
            chosen = [key for key in selectors if target == "them" or key.startswith(target[:-1])]
            _require(chosen, bad)
            names.update(chosen)
            test = all if name == "all" else any
            return lambda fields: test(selectors[key](fields) for key in chosen)
        _require(name in selectors, bad)
        names.add(name)
        return selectors[name]

    def conjunction(depth):
        nodes = [atom(depth)]
        while take("and"):
            nodes.append(atom(depth))
        return lambda fields: all(f(fields) for f in nodes)

    def expr(depth):
        nodes = [conjunction(depth)]
        while take("or"):
            nodes.append(conjunction(depth))
        return lambda fields: any(f(fields) for f in nodes)

    result = expr(0)
    _require(cursor == len(tokens) and names == selectors.keys(), bad)
    return result


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    level: str
    techniques: tuple[str, ...]
    source: _MATCH
    predicate: _MATCH

    def hit(self, event_id):
        return dict(event_id=event_id, rule_id=self.id, title=self.title,
                    level=self.level, techniques=list(self.techniques))


def _compile(doc):
    allowed = {"id", "title", "level", "logsource", "tags", "detection", "description", "author",
               "status", "references", "date", "modified", "falsepositives", "license", "fields"}
    _require(type(doc) is dict and doc.keys() <= allowed, "UNSUPPORTED_RULE_ATTRIBUTE")
    title, level, tags = doc.get("title"), doc.get("level", "medium"), doc.get("tags", [])
    _require(type(title) is str and title.isprintable() and title.strip() and len(title) <= 160)
    _require(level in LEVELS and type(tags) is list and all(isinstance(t, str) for t in tags))
    ident = doc.get("id", "local-" + hashlib.sha256(title.encode()).hexdigest()[:16])
    _require(type(ident) is str and re.fullmatch(r"[\w.-]{1,80}", ident))
    detection = doc.get("detection")
    _require(type(detection) is dict and 2 <= len(detection) <= 33 and "condition" in detection)
    selectors = {}
    for name, selector in detection.items():
        if name == "condition":
            continue
        _require(_NAME.fullmatch(name) and name not in {"and", "or", "not", "all", "them", "of"})
        selectors[name] = _selector(selector)
    techniques = sorted({m.group(1).upper() for tag in tags if (m := _TAG.fullmatch(tag))})
    return Rule(ident, title, level, tuple(techniques), _source(doc.get("logsource")),
                _condition(detection["condition"], selectors))


@lru_cache(maxsize=1)
def _defaults():
    return tuple(_compile(d) for d in BUILTINS)


def compile_rules(text=None):
    """User YAML replaces defaults for this call. Do not cache private rules."""
    if text is None:
        return _defaults()
    rules = tuple(_compile(doc) for doc in _documents(text))
    _require(len({r.id for r in rules}) == len(rules), "DUPLICATE_RULE")
    return rules


def findings(row, rules):
    metadata = json.loads(row["meta"])
    fields = {k: row[k] for k in COLUMNS}
    fields.update((k, metadata[k]) for k in METADATA if k in metadata)
    # The graph actor for Sysmon creation is the parent. Sigma ProcessId refers to the child.
    if "child_pid" in metadata:
        fields.update(process_id=metadata.get("child_pid"), parent_process_id=row["pid"])
    else:
        fields["process_id"] = row["pid"]
    return [rule.hit(row["id"]) for rule in rules if rule.source(fields) and rule.predicate(fields)]
