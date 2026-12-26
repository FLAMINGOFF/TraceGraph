"""Independent checks of scientific accounting, reproducibility and reviewer isolation."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
import zipfile

from tools import evaluate_models, public_labels, research_lab, review_labels
from tracegraph import lab, labels, research, service
from tracegraph.graph_models import Graph, NAMES, OPS


class Lab(unittest.TestCase):
    def test_curves_ties_missing_and_roc(self):
        tied = lab.curves([(1, True), (1, False)])
        self.assertEqual(tied["roc_auc"], .5)
        self.assertEqual(tied["average_precision"], .5)
        self.assertEqual(tied["roc"], [[0., 0.], [1., 1.]])
        perfect = lab.curves([(0, False), (.3, True), (.4, True)])
        self.assertEqual((perfect["roc_auc"], perfect["average_precision"]), (1., 1.))
        self.assertFalse(lab.curves([(1, True)])["roc"])
        self.assertIsNone(lab.curves([(1, False)])["average_precision"])
        self.assertIsNone(lab.curves([])["roc_auc"])
        self.assertEqual(len(lab.curves([(i, i % 2 == 0) for i in range(600)])["pr"]), 128)

    def test_sage_fixed_regression_and_drift(self):
        report = lab.experiment({})
        baseline = next(x for x in report["ablation"] if x["name"] == "v2")
        self.assertEqual((report["graphs"], report["nodes"]), (80, 2181))
        self.assertEqual((baseline["tp"], baseline["fp"]), (152, 278))
        self.assertEqual(report["pooled"]["tp"] + report["pooled"]["fn"], 160)
        self.assertGreater(report["pooled"]["f1"], baseline["f1"])
        self.assertLess(report["pooled"]["recall"], baseline["recall"])
        self.assertTrue(0 < report["drift"]["js"] < 1)
        self.assertEqual(report["threshold"], research.ready("sage")[1])
        self.assertEqual(report["curve_scored"], 2181)

    def test_all_local_explanations_match_complete_rescoring(self):
        g = research._normal(4)
        pristine = deepcopy(g.ops)
        for name in NAMES:
            model, _ = research.ready(name)
            values = research.percentages(model, g)
            for row in research._explain(model, g, values, sorted(values)[:4]):
                alt = deepcopy(g)
                alt._contexts = {}
                key = row["event_id"]
                alt.ops[g.ids.index(key)] = OPS.index(row["alternative"])
                score = research.percentages(model, alt)[key]
                self.assertAlmostEqual(row["delta"], values[key]-score, places=4)
        self.assertEqual(g.ops, pristine)

    def test_run_guards_and_verified_dashboard(self):
        for params in (dict(seed=True), dict(corruption=-1), dict(algorithm="all"), dict(percentile=100)):
            with self.assertRaisesRegex(ValueError, "INVALID_EXPERIMENT"):
                lab.experiment(params)
        with self.assertRaisesRegex(ValueError, "CANCELLED"):
            lab.experiment({}, lambda: True)
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            train, cal, test = lab.synthetic()
            data = (train[:2], cal[:2], test[:2])
            first = lab.experiment({"algorithm": "forest"}, data=data, source="test")
            second = lab.experiment({"algorithm": "forest"}, data=data, source="test")
            for k in ("pooled", "run_id", "pr", "threshold", "roc", "ablation"):
                self.assertEqual(first[k], second[k])
            result = lab.export({"path": home, "algorithm": "forest"}, data=data, source="test")
            dest = home / result["folder"]
            self.assertEqual(research_lab.verify(dest)["run_id"], first["run_id"])
            for name in ("pr", "roc"):
                ElementTree.parse(dest / f"{name}.svg")
            summary = research_lab.dashboard([dest], home / "metrics.html")
            self.assertEqual(summary["runs"], 1)
            self.assertNotIn("<script", (home / "metrics.html").read_text(encoding="utf-8"))
            (dest / "pr.svg").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                research_lab.dashboard([dest], home / "rejected.html")


class Reviews(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cases"
        self.scenes = []
        for n in range(3):
            source = self.home / f"r{n}"
            rows = [dict(id=f"private{n}-{i}", host=f"machine{n}", actor="private actor", pid=7,
                         object="private object", op=op, t=i+1)
                    for i, op in enumerate(("replace", "read", "partial", "read"))]
            source.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf-8")
            case = f"C{n}"
            info = service.dispatch(self.root, "import", dict(case_id=case, kind="replay", path=source, parquet=False))
            self.scenes.append(dict(case_id=case, snapshot_id=info["snapshot_id"], start=0, end=9_000_000))

    def test_split_is_grouped_before_any_labels(self):
        first = research_lab.split(self.root, self.scenes, 123)
        self.assertEqual(first, research_lab.split(self.root, self.scenes[::-1], 123))
        self.assertEqual({x["split"] for x in first["scenes"]}, evaluate_models.SPLITS)
        self.assertTrue(all(x is None for x in first["scenes"][0]["labels"].values()))
        with self.assertRaises(ValueError):
            research_lab.split(self.root, self.scenes + self.scenes, 123)
        with self.assertRaises(ValueError):
            research_lab.split(self.root, first["scenes"], 123)

    def test_team_votes_hide_other_review_and_prohibit_rewrites(self):
        sid = self.scenes[0]["snapshot_id"]

        def ask(user, vote=None):
            return labels.review(self.root, "C0", sid, user, "annotate" if vote else "review",
                                 dict(event_id="private0-1", reason=f"reason-{user}", vote=vote))

        with self.assertRaisesRegex(ValueError, "PROTECTED_REVIEW_REQUIRED"):
            ask(None)
        self.assertEqual(ask("First", "anomaly")["status"], "waiting")
        with self.assertRaisesRegex(ValueError, "REVIEW_FINAL"):
            ask("first", "normal")
        self.assertIsNone(ask("Other")["own"])
        self.assertIsNone(ask("Other")["label"])
        self.assertNotIn("First", json.dumps(ask("Other")))
        self.assertIs(ask("Other", "anomaly")["label"], True)
        with self.assertRaisesRegex(ValueError, "REVIEW_FINAL"):
            ask("Third", "unknown")

    def test_independent_sheets_and_consensus(self):
        folder = self.home / "study"
        info = review_labels.prepare(self.root, "C0", folder, count=4)
        self.assertEqual(info["rated"], 0)
        private = folder / "private.json"
        key = review_labels.read(private)
        sheets = [folder / channel / "review.json" for channel in "AB"]
        self.assertTrue(key["keys"]["A"].keys().isdisjoint(key["keys"]["B"]))
        dest = self.home / "results.json"

        def merge():
            return review_labels.merge(self.root, private, info["digest"], *sheets, dest)

        for channel, path in zip("AB", sheets):
            text = path.read_text(encoding="utf-8")
            self.assertFalse(any(x in text for x in ("private", "machine", "score", "flagged", "model")))
            data = json.loads(text)
            data["reviewer"] = "Same"
            for row in data["items"]:
                event_id = key["keys"][channel][row["token"]]["event_id"]
                row["vote"] = ("anomaly", "normal", "unknown",
                               "normal" if channel == "A" else "anomaly")[int(event_id[-1])]
                row["reason"] = "Synthetic test"
            path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ValueError):
            merge()
        data["reviewer"] = "Other"
        corrupted = deepcopy(data)
        corrupted["items"][0]["evidence"]["limited"] = "changed"
        path.write_text(json.dumps(corrupted), encoding="utf-8")
        with self.assertRaises(ValueError):
            merge()
        path.write_text(json.dumps(data), encoding="utf-8")
        stats = merge()
        self.assertEqual((stats["positives"], stats["negatives"], stats["unresolved"], stats["disagreements"]),
                         (1, 1, 2, 1))
        report = review_labels.evaluate(self.root, dest, stats["digest"])
        self.assertEqual(report["pooled"]["unknown"], 2)
        with self.assertRaises(ValueError):
            review_labels.evaluate(self.root, dest, "0" * 64)

    def test_offline_public_index_fixture(self):
        path = self.home / "local.zip"
        rows = [dict(id=f"x{n}", hostname="lab", actorID="proc", object="FILE", action="READ",
                     objectID="file", timestamp=1700000000000+n) for n in range(4)]
        raw = "".join(json.dumps(row)+"\n" for row in rows)
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("local.json", raw+json.dumps(rows[0])+"\n"+json.dumps(dict(rows[1], action="WRITE"))+"\n{}\n")
        with self.assertRaises(ValueError):
            public_labels.aggregate(path)
        index = self.home / "index.bin"
        with patch.object(public_labels, "MALICIOUS", public_labels.blob_id(path)):
            out = public_labels.aggregate(path, index)
        self.assertEqual(out["counts"], dict(rows=7, valid=6, invalid=1, conflicts=1, duplicates=1, unique=3))
        self.assertEqual(index.stat().st_size, 96)
        self.assertIsNone(out["sage"]["f1"])
        source = self.home / "observed"
        source.write_text(raw, encoding="utf-8")
        service.dispatch(self.root, "import", dict(case_id="Public", kind="ecar", path=source, parquet=False))
        found = public_labels.align(index, out["output_sha256"], self.root, "Public")
        self.assertEqual((found["matched"], found["unknown"]), (3, 1))
