"""Read-only, query-pinned investigation tools. No inferred input enters the event graph."""
from __future__ import annotations

from collections import defaultdict
from statistics import median_low

from . import graph, observed, store

SECTIONS = ("coverage", "causal", "agent", "cloud")
OPTIONS = ("section", "language", "masked", "model", "gap_us", "question", "draft",
           "prior", "loss", "samples", "exclude", "at", "compare_at")
SAMPLE = 20_000
MAX_SOURCES = 128
MAX_FINDINGS = 100
# The label is an interpretation of a graph flag, never a new observation.
FLAGS = {
    "ambiguous_actor": ("conflict", "同一进程出现重叠的时间区间，操作顺序未知。",
                        "Overlapping process intervals leave the order unresolved."),
    "ambiguous_version": ("conflict", "文件版本有多个候选或写入时间重叠。",
                          "Competing file versions or overlapping writes."),
    "duplicate_instance": ("conflict", "同一实例存在多次创建记录。", "Multiple creations for one instance."),
    "ambiguous_creation": ("conflict", "进程创建与首次操作的先后不明确。",
                           "Process creation cannot be ordered against its first activity."),
    "ambiguous_bridge": ("conflict", "有多个网络观测映射，未采用唯一对应。",
                         "Multiple mappings for the same network observation."),
    "ambiguous_flow": ("conflict", "多个流量记录同时匹配。", "Multiple matching network records."),
    "clock_conflict": ("conflict", "流量时间区间不支持预期顺序。", "Network intervals contradict the required order."),
    "missing_version": ("gap", "读取前没有可见版本，可复查较早的写入日志。",
                        "No visible prior version. Check earlier write logs."),
    "partial_version": ("gap", "先前仅观测到局部写入，文件内容来源未知。",
                        "Only a partial write is visible. The content origin is unknown."),
    "missing_bridge": ("gap", "缺少终端与传感器记录的对应信息。",
                       "The endpoint to sensor mapping is absent."),
    "incomplete_flow": ("gap", "流量字段或传感器标识不完整。", "Flow fields or sensor identity are incomplete."),
    "unmatched_flow": ("gap", "时间窗内没有满足条件的传感器记录。",
                       "No qualifying sensor record was found within the window."),
    "direction_unknown": ("gap", "未确定网络传输方向。", "Network direction is unknown."),
    "missing_actor": ("gap", "进程实例未知，不能单靠 PID 归并。", "Unknown instance. PID alone cannot link events."),
    "missing_object": ("gap", "缺少对象标识。", "Missing object identity."),
    "unknown_action": ("gap", "操作类型未识别。", "Unclassified operation."),
}


def _source_window(db, query, info, threshold, cancelled):
    """A gap in a filtered graph may simply reflect the traversal. Use actual source rows."""
    start, end = query.get("start", observed.MIN), query.get("end", observed.MAX)
    entries = {}
    limited = False
    volume = 0
    boundary = 0
    for row in db.execute("""SELECT id,lo,hi,kind FROM events WHERE t >= ? AND t < ?
                             ORDER BY t DESC,id DESC LIMIT ?""", (start, end, SAMPLE+1)):
        eid, lo, hi, kind = row
        volume += len(eid)
        if len(entries) >= SAMPLE or volume > 3_000_000:
            limited = True
            break
        # Include overlapping intervals conservatively when testing for silence.
        if lo < start or hi >= end:
            boundary += 1
        entries[eid] = (lo, hi, eid, kind)
    streams = {}
    for src in info["sources"]:
        block = src.get("stream")
        if block:
            streams[src["source_id"]] = (src["kind"], block["key"], block["generation"])
    groups = defaultdict(list)
    for marks, chunk in observed.batch_keys(entries):
        store._check_cancel(cancelled)
        for eid, source in db.execute(
                f"SELECT event_id,source_id FROM observations WHERE status='added' AND event_id IN ({marks})",
                chunk):
            groups[streams.get(source, source)].append(entries[eid])
    rows = []
    gaps = []
    tested = 0
    missing = 0
    for n, group in enumerate(sorted(groups, key=str), 1):
        store._check_cancel(cancelled)
        ordered = sorted(groups[group])
        name = "S" + str(n).zfill(3)
        left, high, key, kind = ordered[0]
        # Merge overlapping intervals. Count silence only after the entire union ends.
        slots = []
        for lo, hi, eid, _ in ordered[1:]:
            if lo > high:
                slots.append((lo-high, key, eid, high, lo))
            if hi > high:
                high, key = hi, eid
        cutoff = threshold or (5 * median_low(v[0] for v in slots) if len(slots) >= 4 else None)
        detected = 0
        if cutoff is not None:
            tested += len(slots)
            for length, a, b, lower, upper in slots:
                if length > cutoff:
                    detected += 1
                    gaps.append(dict(source=name, duration_us=length, start=lower, end=upper,
                                     refs=[a, b], threshold_us=cutoff))
        else:
            missing += 1
        rows.append(dict(kind=kind, source=name, events=len(ordered), start=left, end=high,
                         gaps=detected, intervals=len(slots), threshold_us=cutoff))
    rows.sort(key=lambda r: (-r["gaps"], -r["events"], r["source"]))
    gaps.sort(key=lambda r: (-r["duration_us"], r["start"], r["source"]))
    limited |= len(rows) > MAX_SOURCES or bool(boundary)
    return rows[:MAX_SOURCES], gaps, tested, missing, limited


def coverage(db, trace, query, info, params, zh, cancelled):
    threshold = params.get("gap_us")
    if threshold is not None:
        graph.integer(threshold, 1, observed.MAX)
    sources, outages, tested, untested, limited = _source_window(db, query, info, threshold, cancelled)
    snapshot = info["counts"]
    records = trace["events"]
    invalid = snapshot["conflicts"] + snapshot["rejected"]
    flags = defaultdict(list)
    problems = set()
    for issue in trace["issues"]:
        code, _, key = issue.partition(":")
        flags[code].append(key)
        problems.add(key)
    findings, predictions = [], []
    conflicts, gaps = snapshot["conflicts"], len(outages)
    if snapshot["conflicts"]:
        n = snapshot["conflicts"]
        findings.append(dict(type="conflict", code="id_conflict", count=n, refs=[],
                             detail=(f"整个快照隔离了 {n} 条标识冲突的观测，未纳入事件图。" if zh else
                                     f"{n} conflicting observations were quarantined across this snapshot.")))
    if snapshot["rejected"]:
        n = snapshot["rejected"]
        findings.append(dict(type="gap", code="rejected", count=n, refs=[],
                             detail=(f"整个快照有 {n} 条记录未能解析。" if zh else
                                     f"{n} records could not be parsed across this snapshot.")))
        gaps += n
    for code, refs in sorted(flags.items()):
        kind, cn, en = FLAGS.get(code, ("gap", "记录存在未解问题。", "Unresolved observation."))
        conflicts += len(refs) if kind == "conflict" else 0
        gaps += len(refs) if kind == "gap" else 0
        findings.append(dict(type=kind, code=code, refs=refs[:8], detail=cn if zh else en, count=len(refs)))
        if code in ("missing_version", "missing_bridge", "missing_actor", "unmatched_flow"):
            expected = {"missing_version": "write", "missing_bridge": "mapping",
                        "missing_actor": "process", "unmatched_flow": "sensor"}[code]
            predictions.append(dict(observed=False, check=expected, refs=refs[:8]))
    for gap in outages[:MAX_FINDINGS]:
        seconds = gap["duration_us"]/1_000_000
        source = gap["source"]
        detail = (f"{source} 静默 {seconds:g} 秒。核查采集状态，也可能只是业务空闲。" if zh else
                  f"{source} silent for {seconds:g} s. Check collection status. Inactivity is also possible.")
        findings.append(dict(type="silence", code="interval", count=1, detail=detail, **gap))
    if trace["truncated"] or trace["boundaries"] or limited:
        findings.append(dict(type="scope", code="bounded", count=len(trace["boundaries"]), refs=[],
                             detail=("时间边界或查询上限缩小了复核范围。" if zh else
                                     "Window boundaries or selection limits narrow this review.")))
    candidates = sum(k == "actor" for _, _, k in trace["links"])
    completeness = 1-len(problems)/max(len(records), 1)
    parsed = 1-invalid/max(1, snapshot["rows"]-snapshot.get("headers", 0))
    scope = int(not trace["truncated"] and not trace["boundaries"] and not limited)
    components = dict(observations=round(completeness, 6), ingestion=round(parsed, 6), scope=scope)
    if tested:
        components["cadence"] = round(1-len(outages)/tested, 6)
    if trace["links"]:
        components["non_candidate"] = round(1-candidates/len(trace["links"]), 6)
    quality = round(100*sum(components.values())/len(components), 1)
    return dict(events=len(records), quality=quality, components=components, conflicts=conflicts,
                gaps=gaps, sources=sources, findings=findings[:MAX_FINDINGS], hypotheses=predictions,
                unknown_cadence=untested, silence=len(outages), tested_intervals=tested,
                limited=bool(limited or len(findings)>MAX_FINDINGS or any(len(v)>8 for v in flags.values())))


def analyze(root, case, sid, db, trace, query, params, cancelled=lambda: False):
    section, language = params.get("section", "all"), params.get("language", "zh")
    masked = params.get("masked", True)
    model = params.get("model", False)
    if section not in ("all", *SECTIONS, "plan", "machine", "panel", "reliability") or language not in ("zh", "en"):
        raise ValueError("INVALID_SECTION")
    if type(masked) is not bool or type(model) is not bool or (model and masked):
        raise ValueError("INVALID_MODEL")
    zh = language == "zh"
    result = {"limited": bool(trace["truncated"])}
    for key in SECTIONS if section == "all" else (section,):
        store._check_cancel(cancelled)
        if key == "coverage":
            piece = coverage(db, trace, query, store.manifest(root, case, sid), params, zh, cancelled)
        elif key == "causal":
            from .insight_causal import simulate
            piece = simulate(trace, query, params, zh, cancelled)
        elif key == "agent":
            from .insight_agent import investigate
            piece = investigate(root, case, sid, db, trace, query, params, zh, masked, cancelled)
        elif key == "cloud":
            from .insight_cloud import twin
            piece = twin(root, case, sid, db, query, params, zh, masked, cancelled)
        elif key == "plan":
            from .insight_plan import recommend
            review = coverage(db, trace, query, store.manifest(root, case, sid), params, zh, cancelled)
            piece = recommend(trace, query, params, review, zh, cancelled)
        elif key == "reliability":
            from .reliability import assess
            piece = assess(db, trace, query, store.manifest(root, case, sid), params, zh, cancelled)
        elif key == "machine":
            from .insight_machine import playback
            piece = playback(db, query, params, zh, masked, cancelled)
        elif key == "panel":
            from .insight_panel import assemble
            piece = assemble(root, case, sid, db, trace, query, params, zh, masked, cancelled)
        result[key] = piece
        result["limited"] |= piece["limited"]
    store._check_cancel(cancelled)
    result["digest"] = observed.token("tracegraph.insight/1", sid, params["run_id"], query,
                                      {k: params[k] for k in OPTIONS if k in params}, result)
    return result
