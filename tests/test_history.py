"""Offline temporal and hypothesis regressions using only disposable synthetic observations."""
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest

from tracegraph import history, hypotheses, identities, service, store


def replay(key, t, op="replace", **changes):
    return dict(dict(id=key, t=t, actor="worker", host="H", object="asset", op=op, pid=10), **changes)


def win(record, time, code, fields, provider="Microsoft-Windows-Security-Auditing"):
    return dict(System=dict(TimeCreated=f"2026-02-04T03:04:{time:02d}Z", Channel="Security",
                            Computer="Lab", EventID=code, Provider=provider, EventRecordID=record),
                EventData=fields)


def card(data, key):
    return next(c for c in data["hypotheses"] if c["id"] == key)


def claim(data, key):
    return next(c for c in data["states"] if c["type"] == key)


class Temporal(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cases"
        self.case = "Review"

    def call(self, method, **args):
        return service.dispatch(self.root, method, dict(case_id=self.case, **args))

    def put(self, kind, *events):
        path = self.home / kind
        path.write_bytes(b"".join(json.dumps(e).encode() + b"\n" for e in events))
        return self.call("import", kind=kind, path=path, parquet=False)

    def project(self, module=history, **params):
        with closing(store.open_snapshot(self.root, self.case)) as db:
            before = db.total_changes
            value = module.evaluate(db, params)
            self.assertEqual(db.total_changes, before)
            return value

    def test_two_instants_and_induced_edge_change(self):
        self.put("replay", replay("a", 1), replay("b", 2, "read"), replay("c", 3), replay("d", 4, "read"))
        left = self.project(at=2_000_000)
        self.assertEqual(claim(left, "file")["event_id"], "a")
        self.assertEqual(left["observed"], 2)
        right = self.project(compare_at=2_000_000, bins=3)
        self.assertEqual(claim(right, "file")["event_id"], "c")
        self.assertEqual(right["diff"]["events_added"], ["c", "d"])
        self.assertIn(["c", "d", "version"], right["diff"]["new_links"])
        self.assertNotIn(["a", "b", "version"], right["diff"]["new_links"])
        self.assertTrue(any(r["before"] == "a" and r["after"] == "c" for r in right["diff"]["details"]))
        self.assertEqual(sum(c["count"] for c in right["heatmap"]), 4)
        self.assertEqual(len(right["heatmap"]), 3)
        self.assertEqual(right["heatmap"][-1]["end"], right["at"] + 1)
        self.assertEqual(self.project(at=1)["states"], [])
        self.assertEqual(self.project(host="absent")["heatmap"], [])
        self.assertEqual(self.project(limit=1)["truncated"], True)

    def test_overlap_and_boundary_are_not_settled(self):
        self.put("replay", replay("a", 1), replay("b", 2, uncertainty_us=1_000_000), replay("c", 4, "read"))
        asof = self.project(at=2_000_000)
        file = claim(asof, "file")
        self.assertEqual(file["status"], "unknown")
        self.assertEqual(file["reasons"], ["boundary", "overlap"])
        self.assertEqual(asof["boundary"], 1)
        self.assertEqual(asof["uncertain"], 1)
        self.assertFalse(asof["diff"]["new_links"])
        self.assertEqual(claim(self.project(), "file")["reasons"], ["overlap"])
        self.assertEqual(self.project(identities, start=2_000_000)["observed"], 1)

    def test_conflict_barrier_and_recovery(self):
        self.put("replay", replay("a", 1), replay("b", 2), replay("b", 2, "partial"), replay("c", 4))
        self.assertEqual(claim(self.project(at=1_000_000), "file")["status"], "replaced")
        uncertain = claim(self.project(at=2_000_000), "file")
        self.assertEqual(uncertain["status"], "unknown")
        self.assertIn("conflicted_write", uncertain["reasons"])
        self.assertEqual(claim(self.project(), "file")["status"], "replaced")

    def test_process_identity_and_filename_does_not_form_a_version(self):
        guid = "00000000-0000-0000-0000-000000000123"
        provider = "Microsoft-Windows-Sysmon"
        self.put("sysmon", win(1, 1, 1, dict(ProcessGuid=guid, ProcessId=123), provider),
                 win(2, 2, 11, dict(ProcessGuid=guid, TargetFilename="same.txt"), provider),
                 win(3, 4, 5, dict(ProcessGuid=guid), provider))
        end = self.project()
        self.assertEqual(claim(end, "process")["status"], "terminated")
        self.assertEqual(claim(end, "file")["status"], "path_observed")
        self.assertFalse(any(k["type"] == "file" for k in self.project(identities)["nodes"]))
        self.put("sysmon", win(4, 5, 3, dict(ProcessGuid=guid, DestinationIp="192.0.2.2"), provider))
        report = self.project()
        self.assertIn("inconsistent_lifetime", claim(report, "process")["reasons"])
        self.assertIn("lifetime_unknown", claim(report, "network")["reasons"])

    def test_account_history_keeps_failed_attempt_separate(self):
        sid = "S-1-5-21-100-200-300-400"
        self.put("ad", win(1, 1, 4625, dict(TargetUserSid=sid)),
                 win(2, 2, 4624, dict(TargetUserSid=sid)),
                 win(3, 3, 4722, dict(SubjectUserSid=sid, TargetUserSid=sid+"1")),
                 win(4, 4, 4625, dict(TargetUserSid=sid)),
                 win(5, 5, 4740, dict(SubjectUserSid=sid+"1", TargetUserSid=sid)),
                 win(6, 6, 4634, dict(TargetUserSid=sid)))
        snapshot = self.project()
        self.assertEqual({s["status"] for s in snapshot["states"] if s["type"] == "session"},
                         {"failed", "sign_out"})
        self.assertEqual(claim(snapshot, "permission")["key"], sid)
        first = card(self.project(hypotheses), "account")
        self.assertEqual((len(first["support"]), len(first["against"]), first["balance"]), (2, 1, 1))
        dropped = card(self.project(hypotheses, exclude=[first["support"][0]]), "account")
        self.assertEqual(dropped["initial"], 1)
        self.assertFalse(dropped["support"])

    def test_scope_and_signin_order(self):
        base = dict(userId="u", tenantId="one", createdDateTime="2026-01-01T00:00:00Z",
                    id="a", status={"errorCode": 1}, deviceDetail={"deviceId": "H"})
        self.put("entra", base,
                 dict(base, id="b", tenantId="two", status={"errorCode": 0},
                      createdDateTime="2026-01-01T00:00:01Z"),
                 dict(base, id="c", tenantId="", status={"errorCode": 0},
                      createdDateTime="2026-01-01T00:00:02Z"))
        scoped = self.project(identities)
        self.assertEqual({n["scope"] for n in scoped["nodes"] if n["type"] == "principal"},
                         {"azure:one", "azure:two"})
        self.assertGreater(scoped["unscoped"], 0)
        self.assertFalse(card(self.project(hypotheses), "account")["support"])
        self.put("defender", dict(machineId="endpoint", id="alert", category="example", accountObjectId="u",
                                  tenantId="one", alertCreationTime="2026-01-01T00:00:05Z"))
        combined = self.project(identities)
        entity = next(n for n in combined["nodes"] if n["scope"] == "azure:one")
        self.assertEqual(entity["count"], 2)
        self.assertLess(entity["first"], entity["last"])
        self.assertEqual(len([l for l in combined["links"] if l["dst"] == entity["id"]]), 2)

    def test_network_relations_need_sensor_bridge(self):
        demo = service.dispatch(self.root, "demo", {})
        self.case = demo["case_id"]
        graph = self.project(identities)
        net = [l for l in graph["links"] if l["kind"] == "network"]
        self.assertEqual(len(net), 2)
        anchor_ids = {n["id"] for n in graph["nodes"]}
        self.assertTrue(all(l["candidate"] and l["src"] in anchor_ids and l["dst"] in anchor_ids
                            for l in graph["links"]))
        claim = card(self.project(hypotheses, language="zh"), "transfer")
        self.assertEqual(len(claim["support"]), 2)
        self.assertTrue(all(i["delta"] == -2 for i in claim["impact"]))
        self.assertIn("读取", claim["title"])
        self.assertEqual(self.project(identities, host="LAB-01")["observed"], 4)
        self.assertTrue(self.call("attest")["verified"])

    def test_custom_references_and_source_withdrawal(self):
        initial = replay("a", 1)
        original = self.put("replay", initial)
        first = original["sources"][0]["source_id"]
        updated = self.put("replay", initial, replay("b", 2), replay("c", 4))
        second = next(s["source_id"] for s in updated["sources"] if s["source_id"] != first)
        custom = [dict(title="Review required", support=["a", "b"], against=["c"], gaps=["Review change"])]
        keep = self.project(hypotheses, custom=custom, exclude_sources=[first])
        self.assertEqual(keep["removed"], [])
        item = card(keep, "custom-1")
        self.assertEqual(item["balance"], 1)
        self.assertEqual({r["event_id"]: r["delta"] for r in item["impact"]}, {"a": -1, "b": -1, "c": 1})
        lose = self.project(hypotheses, custom=custom, exclude_sources=[second])
        self.assertEqual(lose["removed"], ["b", "c"])
        self.assertEqual(card(lose, "custom-1")["support"], ["a"])
        self.assertEqual(self.project(hypotheses, custom=custom, exclude_sources=[first, second])["retained"], 0)
        with self.assertRaisesRegex(ValueError, "INVALID_SOURCE"):
            self.project(hypotheses, exclude_sources=["a"*64])

    def test_periodicity_and_heatmap(self):
        self.put("replay", *[replay(str(n), n, "read") for n in (1, 2, 3, 9)])
        item = card(self.project(hypotheses), "automation")
        self.assertEqual(item["mixed"], ["2", "3"])
        self.assertEqual(item["support"], ["1"])
        self.assertEqual(item["against"], ["9"])
        heatmap = self.project(bins=12)["heatmap"]
        self.assertEqual(sum(c["gaps"] for c in heatmap), 4)
        self.assertTrue(any(c["count"] == 0 for c in heatmap))

    def test_explicit_references_pin_old_evidence_but_respect_filters(self):
        self.put("replay", replay("a", 1), replay("b", 2), replay("c", 3))
        query = dict(limit=1, custom=[dict(title="Prior observation", support=["a"])])
        value = self.call("hypotheses", **query)
        self.assertEqual((value["observed"], value["pinned"], value["truncated"]), (2, 1, True))
        self.assertEqual(card(value, "custom-1")["support"], ["a"])
        for params in (dict(start=2_000_000), dict(host="Other")):
            with self.assertRaisesRegex(ValueError, "INVALID_REFERENCE"):
                self.call("hypotheses", **query, **params)

    def test_time_of_network_link_not_before_its_later_endpoint(self):
        service.dispatch(self.root, "demo", {})
        self.case = "Demo-01"
        projection = self.call("identities")
        first = {item["id"]: item["first"] for item in projection["nodes"]}
        for link in projection["links"]:
            self.assertGreaterEqual(link["first"], max(first[link["src"]], first[link["dst"]]))
        report = self.call("history")
        self.assertEqual(report["observed"], 11)
        self.assertEqual(len(report["diff"]["new_links"]), 10)

    def test_sandbox_mutations_are_disposable(self):
        self.put("replay", replay("a", 1, actor="A"), replay("b", 2, actor="B"), replay("c", 3, "read"))
        run = self.call("trace", seed="c")
        rid = run["run_id"]
        trial = self.call("counterfactual", run_id=rid, edits=[dict(event_id="b", op="read")], rank=True)
        self.assertEqual(trial["edited"], ["b"])
        self.assertIn(("a", "c", "version"), trial["new_links"])
        shifted = self.call("counterfactual", run_id=rid, edits=[dict(event_id="b", t=4_000_000)])
        self.assertIn(("a", "c", "version"), shifted["new_links"])
        self.assertEqual(self.call("rerun", run_id=rid), run)
        for edits in ([dict(event_id="b", op="send")], [dict(event_id="b", t=True)],
                      [dict(event_id="a", t=10)], [dict(event_id="c", actor="X")],
                      [dict(event_id="b", t=0)] * 2, [dict(event_id="b", t=100_000_000_000)]):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                self.call("counterfactual", run_id=rid, edits=edits)
        self.assertTrue(self.call("attest")["verified"])

    def test_invalid_inputs_and_limits(self):
        self.put("replay", *[replay(str(i), i) for i in range(55)])
        self.assertTrue(self.project(hypotheses)["impact_truncated"])
        for module in (history, identities, hypotheses):
            with self.subTest(module=module):
                with self.assertRaises(ValueError):
                    self.project(module, host=3)
                with self.assertRaises(ValueError):
                    self.project(module, limit=True)
                with closing(store.open_snapshot(self.root, self.case)) as db:
                    with self.assertRaisesRegex(ValueError, "CANCELLED"):
                        module.evaluate(db, {}, lambda: True)
        for params in [dict(custom=[{"title": "x", "support": ["y"]}]),
                       dict(custom=[{"title": "x", "support": ["1"], "against": ["1"]}]),
                       dict(exclude=["7", "7"]), dict(language="xx"), dict(start=5, end=5)]:
            with self.assertRaises(ValueError):
                self.project(hypotheses, **params)
        with self.assertRaises(ValueError):
            self.project(history, at=9, compare_at=10)
