"""Exercise the persisted graph from source files, independently of the M1 engine."""
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tracegraph import adapters, demo, graph, store


def event(name, ms, action="REPLACE", **overrides):
    row = dict(id=name, hostname="A", timestamp_ms=ms, actorID=name, pid=23,
               objectID="file", object="FILE", action=action)
    return {**row, **overrides}


def eid(name, host="A"):
    return adapters.event_id("ecar", host, name)


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "cases"
        self.serial = 0

    def ingest(self, sources):
        self.serial += 1
        case = f"Case-{self.serial}"
        info = store.ingest(self.root, case, sources, build_graph=graph.build_graph,
                            rules=graph.RULESET, parquet=False)
        return self.enterContext(closing(store.open_snapshot(self.root, case, info["snapshot_id"])))

    def snapshot(self, events, bridges=(), flows=()):
        sources = []
        for kind, rows in (("ecar", events), ("ecar-bro", bridges), ("bro", flows)):
            if rows:
                path = self.tmp / f"{kind}.jsonl"
                path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
                sources.append((kind, path))
        return self.ingest(sources)

    def test_persistent_replay_projection(self):
        fixtures = Path(__file__).resolve().parents[1] / "fixtures"
        cases = sorted(fixtures.glob("[0-9][0-9]_*"))
        self.assertEqual(len(cases), 14)
        for folder in cases:
            with self.subTest(case=folder.name):
                db = self.ingest([("replay", folder / "events.jsonl")])
                query = json.loads((folder / "query.json").read_text(encoding="utf-8"))
                for field in ("start", "end"):
                    query[field] *= 1_000_000
                result = graph.trace(db, **query)
                actual = {k: result[k] for k in ("links", "issues", "truncated")}
                for field in ("events", "context"):
                    actual[field] = [row["id"] for row in result[field]]
                expected = json.loads((folder / "expected.json").read_text(encoding="utf-8"))
                self.assertEqual(actual, expected)

    def test_no_stale_version_through_uncertain_write(self):
        original, read = event("old", 1), event("read", 10, "READ")
        write = event("new", 5)
        scenarios = [
            ("partial_version", [event("part", 5, "WRITE")]),
            ("partial_version", [write, event("new", 6, objectID="other")]),
            ("ambiguous_version", [write, event("tie", 6, uncertainty_us=1000)]),
            ("ambiguous_version", [event("touch", 9, uncertainty_us=1000)]),
            ("ambiguous_version", [event("late", 11, uncertainty_us=1000)]),
        ]
        for issue, rows in scenarios:
            with self.subTest(rows=rows):
                db = self.snapshot([read, *rows, original])
                result = graph.trace(db, eid("read"), strict=True)
                self.assertEqual(result["links"], [])
                self.assertEqual(result["issues"], [f"{issue}:{eid('read')}"])

    def test_complete_replacement_after_partial_recovers_version(self):
        db = self.snapshot([event("old", 1, "WRITE"),
                            event("new", 2, "WRITE", properties={"full_replace": True}),
                            event("read", 3, "READ")])
        self.assertEqual(graph.trace(db, eid("read"))["links"],
                         [[eid("new"), eid("read"), "version"]])
        rows = db.execute("SELECT writer,coverage FROM versions")
        self.assertEqual(dict(rows), {eid("old"): "partial", eid("new"): "replace"})

    def test_missing_identity_and_host_scoping(self):
        db = self.snapshot([event("write", 1, actorID="same"),
                            event("read", 2, "READ", hostname="B", actorID="same"),
                            event("unknown", 3, actorID=None, objectID=adapters.ZERO_ID),
                            event("missing", 4, "READ", actorID=adapters.ZERO_ID, objectID=None)])
        self.assertEqual(db.execute("SELECT count(*) FROM edges").fetchone()[0], 0)
        other = eid("read", "B")
        self.assertEqual(graph.trace(db, other)["issues"], [f"missing_version:{other}"])
        for key in (eid("unknown"), eid("missing")):
            self.assertEqual(graph.trace(db, key)["issues"],
                             [f"missing_actor:{key}", f"missing_object:{key}"])

    def test_actor_overlap_breaks_adjacency(self):
        db = self.snapshot([event(str(t), t, actorID="p", uncertainty_us=500 if t in (2, 3) else 0)
                            for t in range(1, 6)])
        self.assertEqual(list(map(tuple, db.execute("SELECT src,dst,kind FROM edges"))),
                         [(eid("4"), eid("5"), "actor")])
        for name in ("2", "3"):
            self.assertEqual(graph.trace(db, eid(name))["issues"], [f"ambiguous_actor:{eid(name)}"])

    def test_creation_only_links_first_action_of_unique_child(self):
        creator = event("parent", 1, "CREATE", object="PROCESS", objectID="child")
        actions = [event("first", 2, actorID="child"), event("second", 3, actorID="child")]
        db = self.snapshot([creator, *actions])
        self.assertEqual(graph.trace(db, eid("parent"), direction="forward", strict=True)["links"],
                         [[eid("parent"), eid("first"), "create"]])
        db = self.snapshot([creator, dict(creator, id="other", actorID="other"), *actions])
        result = graph.trace(db, eid("parent"), direction="forward")
        self.assertEqual(result["links"], [])
        self.assertEqual(result["issues"], [f"duplicate_instance:{eid('parent')}"])

    def test_parallel_links_strict_mode_and_edge_budget(self):
        db = self.snapshot([event("w", 1, actorID="p"), event("r", 2, "READ", actorID="p")])
        w, r = eid("w"), eid("r")
        self.assertEqual(graph.trace(db, r)["links"], [[w, r, "actor"], [w, r, "version"]])
        for strict in (True, False):
            result = graph.trace(db, r, strict=strict, max_edges=1)
            self.assertEqual(result["links"], [[w, r, "version"]])
            self.assertEqual(result["truncated"], not strict)
            self.assertEqual(result["reason"], None if strict else "max_edges")

    def test_closed_intervals_and_half_open_window(self):
        db = self.snapshot([event("w", 10, uncertainty_us=100), event("r", 20, "READ")])
        w, r = eid("w"), eid("r")
        self.assertEqual(graph.trace(db, r, start=9900)["links"], [[w, r, "version"]])
        for start in (9901, 10100):
            result = graph.trace(db, r, start=start)
            self.assertEqual(result["boundaries"], [w])
            self.assertFalse(result["context"] or result["links"])
        result = graph.trace(db, r, start=10101, max_hops=0)
        self.assertEqual([v["id"] for v in result["context"]], [w])
        self.assertEqual(result["links"], [[w, r, "version"]])
        self.assertFalse(result["truncated"])
        with self.assertRaisesRegex(ValueError, "SEED_UNAVAILABLE"):
            graph.trace(db, r, end=20000)

    def test_unique_network_chain_and_rejected_matches(self):
        net = dict(sensor="S", src_ip="192.0.2.1", dest_ip="192.0.2.2",
                   src_port=49152, dest_port=443, proto="tcp")
        send = event("tx", 1000, "SEND", object="FLOW", properties=net)
        receive = event("rx", 1300, "RECEIVE", object="FLOW", properties=net, hostname="B")
        bridge = dict(hostname="A", id="tx", bro_id="flow", sensor="S")
        flow = dict(net, id="net", uid="flow", ts=1.2)
        db = self.snapshot([send, receive], [bridge, dict(bridge, hostname="B", id="rx")], [flow])
        src, mid, dst = eid("tx"), adapters.event_id("bro", "S", "net"), eid("rx", "B")
        chain = [[src, mid, "network"], [mid, dst, "network"]]
        self.assertEqual(graph.trace(db, src, direction="forward", strict=True)["links"], chain)
        self.assertEqual(graph.trace(db, dst, strict=True)["links"], chain)
        scenarios = [
            ("missing_bridge", [], [flow]),
            ("ambiguous_bridge", [bridge, dict(bridge, bro_id="other")], [flow]),
            ("ambiguous_flow", [bridge], [flow, dict(flow, id="copy")]),
            ("unmatched_flow", [bridge], [dict(flow, sensor="another")]),
            ("unmatched_flow", [bridge], [dict(flow, dest_port=80)]),
            ("unmatched_flow", [bridge], [dict(flow, ts=6.000001)]),
            ("clock_conflict", [bridge], [dict(flow, ts=1)]),
        ]
        for issue, bridges, flows in scenarios:
            with self.subTest(issue=issue, flows=flows):
                db = self.snapshot([send], bridges, flows)
                result = graph.trace(db, src, direction="forward")
                self.assertEqual(result["issues"], [f"{issue}:{src}"])
                self.assertEqual(result["links"], [])

    def test_demo_expands_candidates_without_future_overwrite(self):
        info = demo.create(self.root)
        with closing(store.open_snapshot(self.root, info["case_id"], info["snapshot_id"])) as db:
            result = graph.trace(db, info["seed"], max_hops=20)
            self.assertEqual({v["origin_id"] for v in result["events"]},
                             {"inventory", "open", "send", "link-04", "receive", "template",
                              "pricing", "view-template", "view-pricing", "final"})
            self.assertFalse(result["truncated"])
            self.assertEqual(graph.trace(db, info["seed"], strict=True)["links"], [])
