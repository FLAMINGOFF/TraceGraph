"""Synthetic-only checks. Deliberately no public event identifiers or human review data."""
from collections import Counter
from copy import deepcopy
import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools import dataset_benchmark as datasets, research_lab, review_labels, public_labels
from tracegraph import lab, research, service, store
from tracegraph.graph_models import EXTENDED, Graph, OPS, fit
from tracegraph.model_v4 import activity_scores, transition_scores


def chain(ops):
    return Graph([dict(id=str(i), t=i*1000000, op=op) for i, op in enumerate(ops)],
                 [[str(i-1), str(i)] for i in range(1, len(ops))])


class Models(unittest.TestCase):
    def test_v4_comparison_is_additive_and_scores_are_reproducible(self):
        with tempfile.TemporaryDirectory() as home:
            case = service.dispatch(home, "demo", {})
            scene = service.dispatch(home, "trace", dict(**case, max_hops=7))
            original = deepcopy(scene)
            run = dict(**case, run_id=scene["run_id"], algorithm="extended")
            result = service.dispatch(home, "models", run)
            self.assertEqual(tuple(row["id"] for row in result["models"]), tuple(EXTENDED))
            for m in result["models"]:
                self.assertEqual(m["scored"]+m["abstained"], result["events"])
                self.assertEqual(sum(m["reasons"].values()), m["abstained"])
                self.assertEqual(m, research.score(scene, {"algorithm": m["id"]})["models"][0])
            self.assertEqual(scene, original)
            self.assertEqual(len(research.score(scene, {})["models"]), 6)

    def test_new_models_dont_depend_on_the_identifiers(self):
        g = research._normal(3)
        changed = deepcopy(g)
        changed.ids = [f"unrelated-{len(g.ids)-i}" for i in range(len(g.ids))]
        for name in EXTENDED:
            model, _ = research.ready(name)
            scores = model.predict(g)
            self.assertTrue(scores)
            self.assertTrue(all(0 <= v <= 1 for v in scores.values()))
            self.assertEqual(list(scores.values()), list(model.predict(changed).values()))
            for row in research._explain(model, g, research.percentages(model, g), sorted(scores)[:2]):
                alternative = deepcopy(g)
                alternative._contexts.clear()
                key = row["event_id"]
                alternative.ops[g.ids.index(key)] = OPS.index(row["alternative"])
                delta = research.percentages(model, g)[key] - research.percentages(model, alternative)[key]
                self.assertAlmostEqual(delta, row["delta"], places=4)

    def test_time_memory_and_typed_edges(self):
        g = chain(["read", "replace", "read", "send"])
        extra = chain(["read", "replace", "read", "alert"])
        model = research.ready("tgn")[0]
        self.assertNotIn("0", model.predict(g))
        self.assertEqual(model.predict(g)["2"], model.predict(extra)["2"])
        extra.times[2] += 800000
        self.assertNotEqual(model.predict(g)["2"], model.predict(extra)["2"])
        for name in ("rgcn", "hgt"):
            typed = deepcopy(g)
            typed.relations[1, 2] = "file"
            trained = fit(name, [typed, g], 900)
            self.assertNotEqual(trained.predict(typed), trained.predict(g))

    def test_abstention_coverage_and_uncertainty(self):
        g = chain(["read", "other", "replace"])
        self.assertEqual(g.total, 3)
        self.assertEqual(g.active, [])
        for name in EXTENDED:
            self.assertEqual(research.ready(name)[0].predict(g), {})
        self.assertIsNone(lab.confidence([Counter(tp=1)], 3)["f1"])
        self.assertIsNone(lab.confidence([Counter(unknown=5)]*4, 3)["recall"])
        sample = [Counter(tp=4, fp=1), Counter(fn=3)]
        self.assertEqual(lab.confidence(sample, 9), lab.confidence(sample, 9))
        self.assertEqual(lab.confidence(sample, 9)["recall"], [0., 1.])
        unsupported = chain(["flow", "dns", "auth"])
        self.assertFalse(research.ready("sage4")[0].predict(unsupported))

    def test_guard_uses_only_development_sources(self):
        normal = chain(["read", "replace"]*8)
        shifted = chain(["read"]*16)
        model = research.ready("sage4")[0]
        with self.assertRaisesRegex(ValueError, "INSUFFICIENT_REFERENCE"):
            lab.local_policy(model, [normal], [normal]*9, 95)
        policy = lab.local_policy(model, [normal], [normal]*10, 95)
        self.assertIsNone(lab.screened(model, normal, policy)[1])
        altered, cause = lab.screened(model, shifted, policy)
        self.assertEqual(cause, "transition_shift")
        self.assertEqual(lab.tally({"0": True}, altered, policy[1]["threshold"])["missed_positive"], 1)
        with self.assertRaisesRegex(ValueError, "INVALID_EXPERIMENT"):
            lab.experiment(dict(algorithm="sage4", guarded=True))

    def test_v4_regression_and_intervention(self):
        report = lab.experiment(dict(algorithm="sage4"))
        tests = {v["name"]: v for v in report["ablation"]}
        self.assertGreater(report["pooled"]["f1"], .80)
        self.assertGreater(report["pooled"]["f1"], tests["v3"]["f1"])
        self.assertGreater(tests["drop-20pct-edges"]["f1"], .60)
        self.assertGreater(tests["random-20pct-edges"]["unscored_negative"], 0)
        self.assertEqual(report["threshold"], research.ready("sage4")[1])

    def test_prequential_activity_never_fits_its_current_block(self):
        rows = [dict(id=str(i), t=i, op="read", actor="a", host="h", kind="replay")
                for i in range(5)]
        rows[4].update(t=3, op="replace")
        earlier = transition_scores(rows)
        self.assertEqual(set(earlier), {"3", "4"})
        self.assertEqual(earlier["3"]["history"], 2)
        self.assertAlmostEqual(earlier["3"]["score"], 33.3333)
        self.assertEqual(earlier["4"]["score"], 100)
        self.assertEqual(earlier, transition_scores(list(reversed(rows))))
        self.assertEqual(earlier["3"], transition_scores(rows[:4])["3"])
        self.assertFalse(transition_scores([dict(row, t=1) for row in rows]))
        self.assertFalse(transition_scores([dict(row, hi=20) for row in rows]))
        self.assertFalse(transition_scores([dict(row, actor=row["id"]) for row in rows]))
        self.assertFalse(transition_scores([dict(row, kind="cloudtrail") for row in rows]))
        self.assertFalse(transition_scores([dict(row, t=400_000_000*row["t"]) for row in rows]))
        rows[1]["op"] = "other"
        self.assertFalse(transition_scores(rows))

    def test_peer_context_is_separate_and_scoped(self):
        raw = [dict(id=f"x{n}", hostname="lab", actorID="actor", object="REGISTRY",
                    action="WRITE" if n < 2 else "DELETE", objectID="item", timestamp=1700000000000+n)
               for n in range(3)]
        rows = [store._parse(json.dumps(item).encode(), "ecar", None)[0] for item in raw]
        result = public_labels.score(rows, True)
        self.assertEqual(result["scored"], 0)
        self.assertEqual(result["v4"]["scored"], 0)
        self.assertEqual(result["peer_context"]["only_peer"], 3)
        self.assertIsNone(result["precision"])
        records = [dict(id=str(i), t=i, op="read", actor="actor", host="host", kind="cloudtrail")
                   for i in range(3)]
        self.assertFalse(activity_scores(records))
        records = [dict(r, meta={"scope": "lab"}) for r in records]
        self.assertEqual(len(activity_scores(records)), 3)
        records[0]["host"] = "another"
        self.assertFalse(activity_scores(records))


class Inputs(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_supported_source_subsets(self):
        cdm = dict(type="EVENT_READ", timestampNanos=1710000000000000100,
                   subject={"org.test.UUID": "actor"}, uuid="row0")
        for kind, number in (("tc3", 18), ("tc5", 20)):
            row = {"hostId": "lab", "datum": {f"com.bbn.tc.schema.avro.cdm{number}.Event": cdm}}
            point = datasets.parse(kind, json.dumps(row))
            self.assertEqual((point["op"], point["t"]), ("read", 1710000000000000))
            with self.assertRaises(ValueError):
                datasets.parse(kind, json.dumps(row), "other")
        lanl = "12,Test@Group,Reader@Group,LabA,LabB,Auth,Network,LogOn,Success"
        self.assertEqual(datasets.parse("lanl-auth", lanl)["hi"], 12999999)
        line = "e01,03/18/2025 12:58:16,Test,LabA,Logon"
        self.assertEqual(datasets.parse("cert-logon", line)["activity"], "logon")
        raw = dict(id="record", hostname="lab", actorID="test", object="FILE",
                   action="WRITE", objectID="item", timestamp=1700000000000)
        self.assertEqual(datasets.parse("optc", json.dumps(raw))["op"], "partial")
        with self.assertRaises(ValueError):
            datasets.parse("cert-logon", "invalid")

    def test_disjoint_local_groups_and_export(self):
        scenes = []
        for i in range(12):
            body = "id,date,user,pc,activity\n"
            for n in range(12):
                event = "Logon" if n % 2 or i == 11 else "Logoff"
                body += f"case{i}-{n},03/18/2025 12:58:{n:02},User{i},LabA,{event}\n"
            name = f"{i}.csv.gz"
            (self.home/name).write_bytes(gzip.compress(body.encode()))
            split = "train" if i == 0 else "holdout" if i == 11 else "calibration"
            scenes.append(dict(file=name, split=split, profile="cert-logon", group=f"g{i}"))
        scenes[-1]["labels"] = "judgments.json"
        (self.home/"judgments.json").write_text(json.dumps({"2": True, "3": False}))
        plan = dict(version=1, scenes=scenes, projection="activity")
        src = self.home/"plan.json"
        src.write_text(json.dumps(plan))
        result = datasets.run(src, "sage4", self.home, guarded=True)
        report = research_lab.verify(self.home/result["result"]["folder"])
        self.assertNotIn("User1", json.dumps(result))
        self.assertEqual(report["guard"]["abstained"], {"transition_shift": 1})
        self.assertEqual(report["pooled"]["unscored_positive"], 1)
        self.assertEqual(report["pooled"]["unknown"], 10)
        scenes[0]["labels"] = "judgments.json"
        src.write_text(json.dumps(plan))
        with self.assertRaises(ValueError):
            datasets.suite(src)
        del scenes[0]["labels"]
        scenes[2]["file"] = scenes[1]["file"]
        src.write_text(json.dumps(plan))
        with self.assertRaises(ValueError):
            datasets.suite(src)

    def test_reject_time_ties_and_unscoped_users(self):
        row = "1,Test@G,Test@G,LabA,LabB,Auth,Network,LogOn,Success"
        rows = [dict(datasets.parse("lanl-auth", row.replace("1,", f"{t},")), id=str(i))
                for i, t in enumerate([1, 2, 2, 3])]
        self.assertFalse(datasets.project(rows, None).edges)

    def test_real_cli_fake_votes_kappa(self):
        root = self.home / "cases"
        source = self.home / "synthetic.json"
        source.write_text("".join(json.dumps(dict(id=f"r{i}", t=i, op="read", actor="a", host="h",
                                                  object="o"))+"\n" for i in range(1, 7)))
        service.dispatch(root, "import", dict(case_id="Synthetic", kind="replay", path=source, parquet=False))
        sheets = self.home / "sheets"
        cli = [sys.executable, "tools/review_labels.py"]
        info = json.loads(subprocess.check_output(cli+["prepare", "--root", str(root), "--case", "Synthetic",
                                                        "--output", str(sheets), "--count", "6"]))
        private = sheets / "private.json"
        jobs = review_labels.read(private)["keys"]
        argv = cli+["merge", "--root", str(root), "--digest", info["digest"], "--private", str(private),
                    "--output", str(self.home/"consensus.json")]
        for channel in "AB":
            path = sheets / channel / "review.json"
            sheet = review_labels.read(path)
            sheet["reviewer"] = channel
            for row in sheet["items"]:
                key = jobs[channel][row["token"]]["event_id"]
                vote = ("normal", "anomaly", "normal" if channel == "A" else "anomaly",
                        "anomaly", "unknown", "unknown" if channel == "A" else "normal")[int(key[1:])-1]
                row.update(vote=vote, reason="Synthetic labels only")
            path.write_text(json.dumps(sheet))
            argv += ["--"+channel.lower(), str(path)]
        result = json.loads(subprocess.check_output(argv))
        self.assertEqual(result["agreement"]["cohen_kappa"], .5)
        self.assertEqual(result["agreement"]["definite"], 4)
        self.assertEqual(result["agreement"]["excluded_unknown"], 2)
        self.assertEqual(result["unresolved"], 3)
        self.assertIsNone(review_labels.agreement({"a": "normal"}, {"a": "normal"})["cohen_kappa"])
        self.assertIsNone(review_labels.agreement({"a": "unknown"}, {"a": "unknown"})["cohen_kappa"])
