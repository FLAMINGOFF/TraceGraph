"""Synthetic, distinct eCAR scenes only. No benchmark or claim on real OpTC."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.evaluate_optc import evaluate, summarize
from tracegraph import adapters, graph, store


class HoldoutTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cases"
        self.plan = {"version": 1, "sample_seed": 43, "sample_size": 3, "scenarios": []}
        self.labels = {"anchors": [], "reviews": []}
        for split in ("dev", "holdout"):
            case = "private-" + split
            host = "workspace-" + split
            scenario = "scene-" + split
            items = [dict(id="event-" + str(i), hostname=host, timestamp_ms=1000 * i, actorID="a" + str(i),
                          object="FILE", objectID="f" if i != 3 else "unrelated",
                          action="REPLACE" if i != 4 else "READ") for i in range(1, 5)]
            source = self.home / ("data-" + split)
            source.write_text("".join(json.dumps(row) + "\n" for row in items))
            manifest = store.ingest(self.root, case, [("ecar", source)], rules=graph.RULESET,
                                    build_graph=graph.build_graph, parquet=False)
            q = dict(seed=adapters.event_id("ecar", host, "event-4"), direction="backward",
                     start=0, end=5_000_000, max_hops=5, max_events=30, max_edges=40)
            self.plan["scenarios"].append(dict(id=scenario, split=split, case_id=case,
                                                snapshot_id=manifest["snapshot_id"], queries=[q]))
            self.labels["anchors"].extend([
                dict(scenario=scenario, query=0, event=adapters.event_id("ecar", host, "event-2"),
                     status="observable"),
                dict(scenario=scenario, query=0, event="withheld", status="unobservable"),
                dict(scenario=scenario, query=0, event="no-label", status="unknown"),
            ])

    def test_deterministic_sampling_and_partial_adjudication(self):
        report, sheet = evaluate(self.root, self.plan, self.labels)
        self.assertEqual((report, sheet), evaluate(self.root, self.plan, self.labels))
        self.assertEqual(len(sheet["reviews"]), 6)
        stats = report["totals"]["holdout"]
        self.assertEqual(stats["time"]["coverage"], 0)
        self.assertEqual(stats["unversioned"]["review_events"], 3)
        self.assertEqual(stats["versioned"]["review_events"], 2)
        self.assertEqual(stats["versioned"]["coverage"], 1)
        ratios = report["samples"][1]["methods"]["versioned"]["reviews"]["version"]
        self.assertEqual(ratios["unknown_rate"], 1)
        self.assertIsNone(ratios["review_quality"])
        for label in sheet["reviews"]:
            host = "workspace-" + label["scenario"].split("-")[1]
            if label["src"] == adapters.event_id("ecar", host, "event-2"):
                label["verdict"] = "confirmed"
            elif label["src"] == adapters.event_id("ecar", host, "event-3"):
                label["verdict"] = "denied"
        update, _ = evaluate(self.root, self.plan, sheet)
        self.assertEqual(update["totals"]["holdout"]["time"]["denied_sampled_links"], 1)
        self.assertEqual(update["totals"]["holdout"]["versioned"]["coverage"], 1)
        ratios = update["samples"][1]["methods"]["unversioned"]["reviews"]["version"]
        self.assertEqual((ratios["unknown_rate"], ratios["review_quality"]), (0.5, 1))
        for secret in ("private-", "workspace-", "scene-dev", "withheld", "event-2", "no-label"):
            self.assertNotIn(secret, json.dumps(update))

    def test_refuses_shared_evidence_or_bad_reference(self):
        plan = deepcopy(self.plan)
        scenario = plan["scenarios"][1]
        scenario.update({k: plan["scenarios"][0][k] for k in ("case_id", "snapshot_id")})
        with self.assertRaisesRegex(ValueError, "SHARED_EVIDENCE"):
            evaluate(self.root, plan, self.labels)
        self.labels["anchors"][0]["event"] = "not-in-snapshot"
        with self.assertRaisesRegex(ValueError, "ANCHOR_NOT_VISIBLE"):
            evaluate(self.root, self.plan, self.labels)

    def test_per_seed_summary_requires_one_experiment(self):
        first, sheet = evaluate(self.root, self.plan, self.labels)
        self.plan["sample_seed"] += 1
        for edge in sheet["reviews"]:
            edge["verdict"] = "denied"
        second, _ = evaluate(self.root, self.plan, sheet)
        result = summarize([first, second])
        self.assertEqual(result["results"]["holdout"]["versioned"]["denied_sampled_links"],
                         dict(n=2, min=0, median=0.5, max=1))
        with self.assertRaisesRegex(ValueError, "EXPERIMENT_MISMATCH"):
            summarize([first, first])
        self.plan["sample_size"] += 1
        changed, _ = evaluate(self.root, self.plan, sheet)
        with self.assertRaisesRegex(ValueError, "EXPERIMENT_MISMATCH"):
            summarize([first, changed])

    def test_review_sheet_exclusive_output(self):
        args = [sys.executable, "tools/evaluate_optc.py", "--root", str(self.root)]
        for name, data in (("plan", self.plan), ("labels", self.labels)):
            path = self.home / name
            path.write_text(json.dumps(data))
            args.extend(["--" + name, str(path)])
        sheet = self.home / "review"
        args.extend(["--review-sheet", str(sheet)])
        first = subprocess.run(args, capture_output=True)
        self.assertEqual(first.returncode, 0)
        self.assertNotIn(b"workspace-", first.stdout)
        original = sheet.read_bytes()
        second = subprocess.run(args, capture_output=True)
        self.assertEqual(second.returncode, 2)
        self.assertEqual(original, sheet.read_bytes())
        self.assertNotIn(str(sheet).encode(), second.stderr)
