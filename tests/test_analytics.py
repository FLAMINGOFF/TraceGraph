"""Integration and invariants for offline review aids and optional ranking."""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from tracegraph import analytics, analytics_gnn, analytics_sigma, graph, service, store

try:
    import yaml
except ImportError:
    yaml = None

CUSTOM = r"""
title: Stock file read in an authorized replay
logsource:
    product: ecar
detection:
    select_file:
        op: read
        object|endswith: .csv
    select_item:
        object|contains|all: [sto, ck]
    filter_pid:
        ProcessId: [42, 43]
    condition: all of select_* and not filter_pid
level: medium
tags: [attack.t1053.005, review]
"""


class Review(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.info = service.dispatch(self.root, "demo", {})
        self.db = self.enterContext(closing(store.open_snapshot(self.root, self.info["case_id"])))
        self.seed = self.info["seed"]
        self.trace = graph.trace(self.db, self.seed, max_hops=7)

    def test_default_rules_and_paths_reference_real_edges(self):
        result = analytics.analyze(self.db, self.trace, seed=self.seed)
        self.assertEqual([f["rule_id"] for f in result["findings"]], ["tg-egress"])
        self.assertEqual(result["findings"][0]["techniques"], [])
        self.assertEqual(len(result["paths"]), 3)
        for path in result["paths"]:
            ids = path["event_ids"]
            self.assertEqual(ids[-1], self.seed)
            self.assertEqual(len(ids)-1, len(path["relations"]))
            for src, dst, kind in zip(ids, ids[1:], path["relations"]):
                self.assertIn([src, dst, kind], self.trace["links"])
            self.assertLessEqual(path["score"], 40)
            self.assertEqual(path["candidates"], path["relations"].count("actor"))
        self.assertFalse(result["truncated"])
        self.assertIsNone(result["model"])
        self.assertNotIn("summary.pdf", json.dumps(result))
        self.assertNotIn("OPS-02", json.dumps(result))

    def test_forward_strict_and_context(self):
        start = self.trace["events"][0]["id"]
        trace = graph.trace(self.db, start, direction="forward", strict=True)
        result = analytics.analyze(self.db, trace, seed=start, direction="forward")
        self.assertEqual(result["paths"][0]["event_ids"][0], start)
        self.assertEqual(result["paths"][0]["relations"], ["version"])
        self.assertEqual(result["paths"][0]["candidates"], 0)
        self.assertGreater(result["paths"][0]["score"], 40)
        trace = graph.trace(self.db, self.seed, start=self.trace["events"][1]["t"], max_hops=7)
        self.assertTrue(trace["context"])
        marked = analytics.analyze(self.db, trace)
        for path in marked["paths"]:
            self.assertNotIn(start, path["event_ids"])
        with self.assertRaisesRegex(ValueError, "INVALID_TRACE"):
            analytics.analyze(self.db, trace, seed=start)

    def test_scanner_is_stable_across_pages(self):
        all_hits = analytics.scan(self.db)
        hits, offset = [], 0
        while offset is not None:
            page = analytics.scan(self.db, limit=3, offset=offset)
            hits.extend(page["findings"])
            offset = page['next_offset']
        self.assertEqual(hits, all_hits["findings"])
        self.assertEqual(all_hits["scanned"], 11)
        for key in (-1, 0, True, 10_001):
            with self.assertRaises(ValueError):
                analytics.scan(self.db, limit=key)

    @unittest.skipUnless(yaml, "Install PyYAML for custom rules")
    def test_custom_rule_and_service(self):
        traced = service.dispatch(self.root, "trace", dict(**self.info, max_hops=7))
        params = dict(case_id=self.info["case_id"], run_id=traced["run_id"], rules=CUSTOM)
        data = service.dispatch(self.root, "analyze", params)
        self.assertEqual(len(data["findings"]), 1)
        self.assertEqual(data["findings"][0]["techniques"], ["T1053.005"])
        match = next(e for e in traced["events"] if e["id"] == data["findings"][0]["event_id"])
        self.assertEqual(match["object"], "stock.csv")
        self.assertNotEqual(data["ruleset"], analytics.scan(self.db)["ruleset"])

    @unittest.skipUnless(yaml, "Install PyYAML for custom rules")
    def test_reject_unknown_operators_fields_aliases_and_unused_selectors(self):
        docs = [CUSTOM.replace("select_*", "missing*"), CUSTOM.replace("contains", "re"),
                CUSTOM.replace("ProcessId", "unknownField"), CUSTOM.replace("product: ecar", "service: zzz"),
                CUSTOM.replace("all of select_*", "select_file"), CUSTOM.replace("not filter_pid", "2 of them"),
                CUSTOM.replace("op: read", "op: read\n        op: replace"), CUSTOM.replace("op: read", "op: r*"),
                CUSTOM.replace("op: read", "op: !!str read"), CUSTOM.replace("[42, 43]", "&names [42, 43]"),
                CUSTOM.replace("op: read", "op: null"), CUSTOM + "badkey: true",
                CUSTOM + "\n---\n" + CUSTOM, " " * 65537, "x: " + "["*51 + "]"*51]
        for doc in docs:
            with self.subTest(prefix=doc[:10]), self.assertRaises(ValueError):
                analytics.scan(self.db, rules=doc)

    def test_mapped_findings_constrained_by_channel_and_kind(self):
        row = {field: None for field in analytics_sigma.COLUMNS}
        row.update(id="example", kind="evtx")
        rules = analytics_sigma.compile_rules()
        for channel, code, expected in (("Security", 4698, "T1053.005"),
                                        ("Security", 1102, "T1685.005"), ("System", 1102, None)):
            row["meta"] = json.dumps({"event_id": code, "channel": channel})
            matched = analytics_sigma.findings(row, rules)
            self.assertEqual([t for hit in matched for t in hit["techniques"]], [expected] if expected else [])
        row["kind"] = "ecar"
        row["meta"] = json.dumps({"event_id": 4698, "channel": "Security"})
        self.assertEqual(analytics_sigma.findings(row, rules), [])

    def test_burst_and_baseline_do_not_use_future(self):
        source = self.root / "compact.jsonl"
        events = [dict(id=str(i), hostname="host", actorID="pid-inst", objectID=str(i),
                       object="FILE", action="READ" if i < 64 else "WRITE", timestamp_ms=100+i)
                  for i in range(80)]
        source.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        service.dispatch(self.root, "import", dict(case_id="Sample", path=source, kind="ecar", parquet=False))
        with closing(store.open_snapshot(self.root, "Sample")) as db:
            seed = db.execute("SELECT id FROM events WHERE origin_id='64'").fetchone()[0]
            trace = graph.trace(db, seed, direction="forward", max_hops=12)
            data = analytics.analyze(db, trace, seed=seed, direction="forward")
            self.assertIn("burst", data["ranking"][0]["reasons"])
            self.assertTrue(all("rare_operation" in r["reasons"] for r in data["ranking"]))
            self.assertTrue(all(r["baseline_count"] == 64 for r in data["ranking"]))
            self.assertEqual(len(data["groups"]), 1)
            self.assertCountEqual(data["groups"][0]["event_ids"], [e["id"] for e in trace["events"]])
            links = [i for g in data["group_links"] for i in g["link_indices"]]
            self.assertEqual(sorted(links), list(range(len(trace["links"]))))

    def test_gnn_trains_deterministically_without_changing_evidence(self):
        stored = deepcopy(self.trace)
        base = analytics.analyze(self.db, self.trace)
        ranked = analytics.analyze(self.db, self.trace, gnn=True)
        self.assertEqual(stored, self.trace)
        for key in ("paths", "edge_scores", "findings", "groups", "group_links"):
            self.assertEqual(base[key], ranked[key])
        self.assertTrue(all(0 <= row["gnn_score"] <= 100 for row in ranked["ranking"]))
        self.assertTrue(all("baseline_limited" in row["reasons"] for row in ranked["ranking"]))
        analytics_gnn.train.cache_clear()
        self.assertEqual(ranked, analytics.analyze(self.db, self.trace, gnn=True))
        self.assertEqual(analytics_gnn.novelty({"x": "read"}, []), {})
        links = [(0, 1, "actor"), (1, 2, "actor")]
        normal = analytics_gnn.novelty({0: "send", 1: "bro", 2: "receive"}, links)
        shifted = analytics_gnn.novelty({0: "send", 1: "create", 2: "receive"}, links)
        self.assertGreater(shifted[1], normal[1])

    def test_calibration_and_missing_anchors(self):
        pairs = [dict(observed_us=x, reference_us=x+offset) for x, offset in enumerate([-3, -5, 5, -3])]
        plan = analytics.calibrate(pairs)
        self.assertEqual(plan["offset_us"], -3)
        self.assertEqual(plan["uncertainty_us"], 8)
        self.assertEqual(plan, analytics.calibrate(pairs[::-1]))
        self.assertTrue(analytics.calibrate(pairs[:1])["single_anchor"])
        self.assertEqual(analytics.analyze(self.db, self.trace, anchors=pairs)["calibration"], plan)
        self.assertEqual(self.trace, graph.trace(self.db, self.seed, max_hops=7))
        for bad in ([], pairs * 17, [{}], [{"observed_us": True, "reference_us": 9}],
                    [{"observed_us": 0, "reference_us": 100_000_000_000}]):
            with self.assertRaisesRegex(ValueError, "INVALID_ANCHORS"):
                analytics.calibrate(bad)
