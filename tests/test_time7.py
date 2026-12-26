"""Regression tests for late evidence, event isolation and deliberate revisions."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tracegraph import cases, service, store, time7
from tracegraph.adapters import event_id


def example(uid, ms, action, obj, actor, kind="FILE"):
    return dict(id=uid, timestamp_ms=ms, hostname="private-host", actorID=actor, objectID=obj,
                object=kind, action=action)


class TestTime7(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.root = self.path / "cases"
        self.import_events([
            example("write", 1000, "REPLACE", "private-file", "writer"),
            example("read", 3000, "READ", "private-file", "reader"),
            example("last", 4000, "REPLACE", "private-note", "reader"),
        ])
        self.read = event_id("ecar", "private-host", "read")
        self.write = event_id("ecar", "private-host", "write")

    def import_events(self, events, **options):
        p = self.path / "source.jsonl"
        p.write_text("".join(json.dumps(e)+"\n" for e in events), encoding="utf-8")
        info = service.dispatch(self.root, "import", dict(case_id="Analysis", sources=[("ecar", p)],
                                                        parquet=False, **options))
        self.sid = info["snapshot_id"]
        self.params = dict(case_id="Analysis", snapshot_id=self.sid, action="frame", section="time")
        self.params["run_id"] = service.dispatch(self.root, "trace", dict(
            **self.params, seed=event_id("ecar", "private-host", "last")))["run_id"]

    def call(self, **params):
        return service.dispatch(self.root, "v7", {**self.params, **params})

    def test_late_write_replaces_prior_without_erasing_original(self):
        old = self.call()
        self.assertIn([self.write, self.read, "version"], old["links"])
        self.import_events([example("late", 2000, "REPLACE", "private-file", "other")])
        latest = self.call()
        self.assertNotIn([self.write, self.read, "version"], latest["links"])
        then = self.call(receipt=old["clock"]["seq"], at=3000000)
        self.assertEqual(then["clock"], old["clock"])
        self.assertIn([self.write, self.read, "version"], then["links"])
        self.assertEqual(len(then["events"]), 2)
        self.assertEqual(len(self.call(at=3000000)["events"]), 3)
        with self.assertRaisesRegex(ValueError, "NO_RECEIPT"):
            self.call(as_of_us=old["clock"]["received_us"]-1)
        self.assertEqual(self.call(as_of_us=latest["clock"]["received_us"])["clock"], latest["clock"])
        with self.assertRaisesRegex(ValueError, "NO_RECEIPT"):
            self.call(receipt=9999999)
        self.assertNotIn("private-", json.dumps(latest))

    def test_future_creation_cannot_erase_past_link(self):
        self.import_events([example("create", 500, "CREATE", "writer", "parent", "PROCESS"),
                            example("future", 6000, "CREATE", "writer", "other", "PROCESS")])
        link = [event_id("ecar", "private-host", "create"), self.write, "create"]
        self.assertIn(link, self.call(at=3000000)["links"])
        self.assertNotIn(link, self.call()["links"])
        self.assertFalse(self.call(at=499999)["events"])
        self.assertEqual(self.call(at=1000000, question="Timeline")["citations"], [link[0], self.write])

    def test_no_leak_in_qa_and_clocks(self):
        first = self.call(at=1000000, question="Timeline", language="en")
        self.assertEqual(first["citations"], [self.write])
        self.assertTrue(first["verified"])
        self.assertFalse(self.call(at=1000000, question="object=private-note")["citations"])
        self.assertNotIn("private-note", json.dumps(self.call(at=3000000, masked=False)))
        self.assertEqual(self.call(action="compare", at=3000000, compare_at=1000000)["machine"]["events"], 2)
        with self.assertRaisesRegex(ValueError, "INVALID_CLOCK"):
            self.call(as_of_us=20, receipt=1)
        cases.record(self.root, "Analysis", "import", self.sid, recorded_at=0)
        with self.assertRaisesRegex(ValueError, "CLOCK_ROLLBACK"):
            self.call(as_of_us=90)

    def test_no_unsafe_edges_on_partial_project(self):
        with patch.object(time7, "MAX_EVENTS", 1):
            frame = self.call()
            self.assertFalse(frame["links"])
            self.assertTrue(frame["limited"])
            with self.assertRaisesRegex(ValueError, "REDUCE_WINDOW"):
                self.call(action="save")

    def test_early_report_uses_its_original_horizon(self):
        self.import_events([example("create", 500, "CREATE", "writer", "parent", "PROCESS")])
        baseline = self.call(action="save", at=1000000)
        self.import_events([example("future", 6000, "CREATE", "writer", "other", "PROCESS")])
        self.assertEqual(self.call(action="history", revision=baseline["id"])["affected"], 0)

    def test_strict_mode_and_boundaries(self):
        self.import_events([example("span", 1500, "READ", "private-file", "writer")],
                           uncertainty_us=100_000)
        frame = self.call(at=1599999, masked=False)
        self.assertEqual([event["origin_id"] for event in frame["events"]], ["write"])
        self.assertEqual(len(self.call(at=1600000)["events"]), 2)
        self.params["run_id"] = service.dispatch(self.root, "trace", dict(
            **self.params, seed=self.read, strict=True))["run_id"]
        self.assertFalse(any(l[2] == "actor" for l in self.call()["links"]))

    def test_revision_review(self):
        baseline = self.call(action="save")
        self.assertEqual(self.call(action="history")["affected"], 0)
        self.import_events([example("late", 2000, "REPLACE", "private-file", "other")])
        review = self.call(action="history")
        self.assertEqual(review["affected"], 1)
        disputed = [c for c in review["claims"] if c["status"] != "retained"]
        self.assertEqual(disputed[0]["refs"], [self.write, self.read])
        opts = dict(action="review", head=review["head"], revision=baseline["id"], reason="Late replacement")
        with self.assertRaisesRegex(ValueError, "REVIEW_REQUIRED"):
            self.call(**opts)
        opts["affected"] = [disputed[0]["id"]]
        new = self.call(**opts)
        self.assertEqual(new["count"], baseline["count"] - 1)
        self.assertEqual(self.call(action="history")["affected"], 0)
        with self.assertRaisesRegex(ValueError, "REVISION_STALE"):
            self.call(**opts)
        old = self.call(action="history", revision=baseline["id"])
        self.assertEqual(old["claims"], review["claims"])
        self.assertEqual(old["revisions"][0]["parent"], baseline["id"])
        self.assertNotIn("Late replacement", json.dumps(old))
        self.assertEqual(self.call(action="history", masked=False)["revisions"][0]["reason"], opts["reason"])
        self.assertTrue(cases.audit(self.root, "Analysis")["verified"])

    def test_corrupt_audit_prevents_asof(self):
        with cases._audit(self.root, "Analysis") as db:
            db.execute("UPDATE log SET at=2 WHERE seq=1")
        db.close()
        with self.assertRaisesRegex(ValueError, "AUDIT_CHANGED"):
            self.call()

    def test_corrupt_original_prevents_save(self):
        source = store.manifest(self.root, "Analysis")["sources"][0]
        (self.root / "Analysis" / "sources" / source["sha256"]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "EVIDENCE_CHANGED"):
            self.call(action="save")
