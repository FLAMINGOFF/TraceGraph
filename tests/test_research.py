"""Model mechanics and evaluation independence on compact synthetic examples."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from random import Random
import tempfile
import unittest

from tools import evaluate_models as exp
from tracegraph import research, service
from tracegraph.graph_models import Graph, NAMES, fit


def path_graph(ops, delta=1_000_000):
    rows = [dict(id=str(i), t=i*delta, op=op) for i, op in enumerate(ops)]
    return Graph(rows, [[str(i-1), str(i)] for i in range(1, len(rows))])


class Models(unittest.TestCase):
    def test_all_six_from_pinned_query_do_not_change_evidence(self):
        with tempfile.TemporaryDirectory() as home:
            info = service.dispatch(home, "demo", {})
            trace = service.dispatch(home, "trace", dict(**info, max_hops=7))
            before = deepcopy(trace)
            params = dict(**info, run_id=trace["run_id"])
            result = service.dispatch(home, "models", params)
            self.assertEqual(trace, before)
            self.assertEqual(trace, service.dispatch(home, "rerun", params))
            self.assertEqual(tuple(m["id"] for m in result["models"]), tuple(NAMES))
            self.assertEqual(len(result["models"]), 6)
            self.assertEqual(result, research.score(trace, {}))
            for row in result["models"]:
                self.assertGreater(row["scored"], 0)
                self.assertEqual(row["scored"]+row["abstained"], len(trace["events"]))
                self.assertTrue(0 <= row["threshold"] <= 100)
                self.assertTrue(all(0 <= r["score"] <= 100 for r in row["ranked"]))
                self.assertEqual(row["flagged"], sum(v["score"] > row["threshold"] for v in row["ranked"]))
                self.assertEqual(row, research.score(trace, {"algorithm": row["id"]})["models"][0])
            with self.assertRaisesRegex(ValueError, "INVALID_ALGORITHM"):
                research.score(trace, {"algorithm": "incompatible"})
            with self.assertRaisesRegex(ValueError, "CANCELLED"):
                research.score(trace, {}, lambda: True)

    def test_masked_features_cannot_peek_at_target(self):
        first = path_graph(["read", "replace", "read", "send"])
        second = path_graph(["read", "send", "read", "send"])
        self.assertEqual(first.mean_features(1, 2), second.mean_features(1, 2))
        for name in ("gat", "transformer"):
            head = research.ready(name)[0].heads[0]
            self.assertEqual(head.forward(first, 1)[0], head.forward(second, 1)[0])
        self.assertNotEqual(first.mean_features(1, own=True), second.mean_features(1, own=True))

    def test_attention_updates_and_longer_context(self):
        from tracegraph.graph_models import Masked
        for name in ("gat", "transformer"):
            rng = Random(911)
            model = Masked(name, rng)
            keys = deepcopy(model.heads[0].key)
            g = path_graph(["create", "read", "receive", "send"])
            model.fit([g], rng)
            self.assertNotEqual(keys, model.heads[0].key)
        changed = path_graph(["create", "read", "receive", "partial"])
        self.assertEqual(g.neighbors(0, 1), changed.neighbors(0, 1))
        self.assertNotEqual(g.neighbors(0, 4), changed.neighbors(0, 4))

    def test_temporal_model_uses_only_past_and_reacts_to_elapsed_time(self):
        temporal, _ = research.ready("temporal")
        base = temporal.predict(path_graph(["replace", "read"]))
        longer = temporal.predict(path_graph(["replace", "read", "send"]))
        delayed = temporal.predict(path_graph(["replace", "read"], 55_000_000))
        self.assertEqual(base["1"], longer["1"])
        self.assertNotIn("0", base)
        self.assertNotAlmostEqual(base["1"], delayed["1"])

    def test_forest_and_reconstruction_are_seeded(self):
        g = path_graph(["create", "read", "send", "bro", "receive", "partial"])
        for name in ("forest", "autoencoder"):
            first, second = (fit(name, [g], 812) for _ in range(2))
            self.assertEqual(first.predict(g), second.predict(g))
            self.assertGreater(len(set(first.predict(g).values())), 1)

    def test_invalid_order_and_unrecognized_operations(self):
        with self.assertRaisesRegex(ValueError, "NON_TEMPORAL_LINK"):
            path_graph(["read", "replace"], 0)
        g = path_graph(["read", "unknown", "replace"])
        self.assertEqual(g.edges, [])
        for name in NAMES:
            self.assertFalse(research.ready(name)[0].predict(g))

    def test_confusion_matrix_does_not_count_unknowns_or_hide_misses(self):
        truth = {"a": True, "b": False, "c": None, "d": True, "e": False, "f": True}
        scores = {"a": 91, "b": 91, "c": 100, "e": 90, "f": 4}
        result = exp.metrics(exp.tally(truth, scores, 90))
        self.assertEqual(result["unknown"], 1)
        self.assertEqual(result["unscored_positive"], 1)
        self.assertEqual(result["coverage"], 0.8)
        self.assertEqual(result["precision"], 0.5)
        self.assertAlmostEqual(result["recall"], 1/3, places=6)
        self.assertEqual(result["false_positive_rate"], 0.5)
        self.assertEqual(result["f1"], 0.4)
        self.assertIsNone(exp.metrics({})["precision"])

    def test_evaluation_uses_disjoint_scenarios_and_preserves_labels(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "cases"
            scenes = []
            for n, split in enumerate(["train", "calibration", "holdout"]):
                path = root.parent / ("synthetic" + str(n))
                rows = [dict(id=f"{n}-{i}", host=f"host{n}", op=op, actor="a", pid=42, object="file",
                             t=10*i+1) for i, op in enumerate(["replace", "read", "partial"])]
                path.write_text("".join(json.dumps(row)+"\n" for row in rows))
                case = f"C{n}"
                state = service.dispatch(root, "import", dict(case_id=case, kind="replay", path=path,
                                                              parquet=False))
                scenes.append(dict(case_id=case, snapshot_id=state["snapshot_id"], start=0,
                                   end=30_000_000, split=split))
            scenes[-1]["labels"] = {"2-1": True, "2-0": False}
            plan = dict(version=1, scenes=scenes)
            train, check, holdout = exp.from_cases(root, plan)
            metrics = exp.benchmark("forest", ("test", train, check, holdout))
            self.assertEqual(metrics["pooled"]["unknown"], 1)
            self.assertEqual(metrics["graphs"], 1)
            changed = deepcopy(plan)
            changed["scenes"][0]["labels"] = {"0-1": True}
            with self.assertRaisesRegex(ValueError, "INVALID_MODEL_EXPERIMENT"):
                exp.from_cases(root, changed)
            changed = deepcopy(plan)
            changed["scenes"][1].update(case_id=scenes[0]["case_id"], snapshot_id=scenes[0]["snapshot_id"])
            with self.assertRaisesRegex(ValueError, "INVALID_MODEL_EXPERIMENT"):
                exp.from_cases(root, changed)
            changed = deepcopy(plan)
            changed["scenes"][-1]["labels"]["invented"] = True
            with self.assertRaisesRegex(ValueError, "INVALID_MODEL_EXPERIMENT"):
                exp.from_cases(root, changed)
