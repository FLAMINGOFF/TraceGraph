"""Synthetic workbench queries with bounded, citation-grounded responses."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tracegraph import assistant, investigate, service


class Investigation(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "cases"
        info = service.dispatch(self.root, "demo", {})
        self.run = service.dispatch(self.root, "trace", dict(**info, max_hops=7))
        self.ref = dict(case_id=info["case_id"], snapshot_id=info["snapshot_id"], run_id=self.run["run_id"])

    def ask(self, question, **params):
        return service.dispatch(self.root, "ask", dict(**self.ref, question=question, **params))

    def test_snapshot_search_is_explicit_and_citations_resolve(self):
        self.assertEqual(self.ask("概述")["scope"]["total"], 10)
        answer = self.ask("2026-03-18 10:00-10:15 UTC 的异常活动", snapshot_search=True)
        self.assertEqual(answer["scope"]["total"], 11)
        self.assertEqual(answer["topic"], "review")
        self.assertGreater(len(answer["review"]), 0)
        self.assertIn("rule_match", answer["review"][0]["reasons"])
        refs = {row["event_id"] for row in answer["timeline"]}
        self.assertTrue(answer["citations"] and set(answer["citations"]) <= refs)
        for ident in answer["citations"]:
            evidence = service.dispatch(self.root, "evidence", dict(**self.ref, event_id=ident))
            self.assertTrue(evidence["verified"])
        self.assertEqual(self.run, service.dispatch(self.root, "rerun", self.ref))

    def test_intervals_half_open_explicit_and_relative(self):
        for phrase in ("1970-01-01 00:00-00:15", "00:00 至 00:15 UTC", "12:00am to 12:15am"):
            self.assertEqual(investigate.window(phrase, {}, 0), (0, 900_000_000))
        self.assertEqual(investigate.window("1970-01-01 下午三点半到五点", {}, 0),
                         (55_800_000_000, 61_200_000_000))
        low, high = investigate.window("昨天下午三点到五点", {}, 0)
        self.assertEqual(high-low, 7_200_000_000)
        self.assertEqual(low % investigate.DAY, 54_000_000_000)
        times = [e["t"] for e in self.run["events"]]
        answer = self.ask("timeline", start=times[0], end=times[1])
        self.assertEqual(answer["scope"]["total"], 1)
        self.assertEqual(answer["citations"], [self.run["events"][0]["id"]])
        for phrase in ("2026-02-29", "25:00-26:00", "03:00-02:00", "17:30", "下午十十点到五点"):
            with self.assertRaisesRegex(ValueError, "INVALID_WINDOW"):
                self.ask(phrase)
        for fields in (dict(start=True), dict(start=7, end=7), dict(end=2**63)):
            with self.assertRaisesRegex(ValueError, "INVALID_WINDOW"):
                self.ask("timeline", **fields)

    def test_uncertain_boundary_and_empty_scope(self):
        trace = deepcopy(self.run)
        first = trace["events"][0]
        first["lo"] -= 1
        answer = assistant.answer(trace, dict(question="events", start=first["t"]), {"seed": first["id"]})
        self.assertEqual(answer["scope"]["boundary_excluded"], 1)
        self.assertIn("uncertain_time", answer["gaps"])
        self.assertNotIn(first["id"], answer["citations"])
        empty = self.ask("upstream 2022-01-01")
        self.assertEqual(empty["confidence"]["status"], "no_data")
        self.assertEqual(empty["citations"], [])
        self.assertIn("absent", empty["gaps"])

    def test_local_filters_cannot_expand_scope_or_disclose_fields_in_brief(self):
        response = self.ask("文件 host=LAB-01", snapshot_search=True)
        self.assertEqual(response["topic"], "file")
        self.assertTrue(response["citations"])
        self.assertEqual({e["host"] for e in response["timeline"]}, {"LAB-01"})
        empty = self.ask('时间线 host="LAB-01 OR 1=1"', snapshot_search=True)
        self.assertEqual(empty["scope"]["total"], 0)
        self.assertEqual(set(response["brief"]), {"zh", "en"})
        expected = response["brief"]
        response.update(brief={"en": "leak"}, answer="leak", citations=["leak"])
        safe = assistant.redacted_brief(response)
        self.assertEqual(safe, expected)
        self.assertNotIn("LAB-01", str(safe))
        self.assertNotIn("stock.csv", str(safe))
        response["entities"]["objects"] = "leak"
        with self.assertRaisesRegex(ValueError, "INVALID_SUMMARY"):
            assistant.redacted_brief(response)

    def test_model_only_plans_literal_filters_and_order(self):
        with patch.dict(os.environ, {"TRACEGRAPH_MODEL": "example"}), \
                patch("http.client.HTTPConnection") as conn:
            resp = conn.return_value.getresponse.return_value
            resp.status = 200
            def reply(**plan):
                resp.read.return_value = json.dumps({"response": json.dumps(plan)}).encode()
                return self.ask("Show the timeline on LAB-01", model=True)
            result = reply(topic="timeline", priority="latest", field="host", literal="LAB-01")
            self.assertEqual(result["mode"], "local")
            self.assertEqual({e["host"] for e in result["timeline"]}, {"LAB-01"})
            self.assertEqual(result["citations"][0], result["timeline"][-1]["event_id"])
            conn.assert_called_once_with("127.0.0.1", 11434, timeout=15)
            sent = conn.return_value.request.call_args.args[2]
            self.assertNotIn("stock.csv", sent)
            self.assertNotIn(self.ref["run_id"], sent)
            self.assertEqual(reply(topic="network", field="host", literal="OPS-02")["mode"], "offline")
            self.assertEqual(reply(topic="timeline", priority="invented")["mode"], "offline")
            self.assertEqual(reply(topic="timeline", start=0)["mode"], "offline")
        with patch.dict(os.environ, {"TRACEGRAPH_MODEL": "blocked-cloud"}), \
                patch("http.client.HTTPConnection", side_effect=AssertionError("unexpected model request")):
            self.assertEqual(self.ask("summary", model=True)["mode"], "offline")

    def test_snapshot_limit_and_nested_origin_data(self):
        now = 1_601_234_567
        path = self.root.parent / "events.example"
        with path.open("w", encoding="utf-8") as stream:
            for i in range(investigate.BUDGET+1):
                stream.write(json.dumps(dict(id=f"e{i}", host="W", op="replace", actor="a", pid=1,
                                             object="o", t=now+i)) + "\n")
        data = service.dispatch(self.root, "import", dict(case_id="Limited", kind="replay", path=path,
                                                          parquet=False))
        ref = dict(case_id="Limited", snapshot_id=data["snapshot_id"])
        r = service.dispatch(self.root, "trace", dict(**ref, seed="e1", strict=True))
        answer = service.dispatch(self.root, "ask", dict(**ref, run_id=r["run_id"], snapshot_search=True,
                                                         question="summary"))
        self.assertTrue(answer["scope"]["truncated"])
        self.assertEqual(answer["candidates"], 0)
        self.assertEqual(answer["scope"]["total"], investigate.BUDGET)
        self.assertEqual(len(answer["timeline"]), 64)
        self.assertEqual(len(answer["citations"]), 12)
        self.assertIn("partial", answer["gaps"])
