"""Only synthetic fixtures. No event identifiers from the public/real runs."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from tracegraph import adaptive, adaptive_structure, graph, lab, research, store
from tools import adaptive_study as study, continuous_study, feedback_study as feedback, public_labels
from tools import calibrated_study
from tools.sage4_study import shift


def events(n=35):
    return [dict(id=str(i), t=i, host="device", actor="subject", kind="replay",
                 op="read" if i%2 else "replace") for i in range(n)]


def records(n):
    return [dict(id=f"event{i}", timestamp=100000+i, hostname="workstation", actorID="agent",
                 objectID="test", object="REGISTRY", action="WRITE" if i%2 else "DELETE")
            for i in range(n)]


class Behavior(unittest.TestCase):
    def test_no_lookahead_identity_or_tie_leak(self):
        data = events(22)
        first, second = adaptive.summary(data)
        self.assertEqual((first["scored"], second["scored"]), (20,12))
        self.assertEqual(adaptive.summary(list(reversed(data))), (first,second))
        for j in range(2):
            raw = {r["event_id"]:r["score"] for r in (first,second)[j]["ranked"]}
            for row in adaptive.summary(data[:17])[j]["ranked"]:
                self.assertEqual(row["score"],raw[row["event_id"]])
            self.assertEqual(adaptive.summary([dict(r,t=7)for r in data])[j]["scored"],0)
            self.assertEqual(adaptive.summary([dict(r,hi=25)for r in data])[j]["scored"],0)
            self.assertEqual(adaptive.summary([dict(r,host=r["id"])for r in data])[j]["scored"],0)
        data[-1]["op"]="send"
        history, neural = adaptive.summary(data)
        self.assertEqual(history["ood"],1)
        self.assertEqual(neural["novel"],3)
        self.assertEqual(neural["scored"],11)
        self.assertNotIn("21",{r["event_id"] for r in neural["ranked"]})

    def test_unscoped_inputs_abstain_and_no_over_budget(self):
        unscoped = [dict(row,kind="cloudtrail") for row in events()]
        self.assertEqual(adaptive.summary(unscoped)[0]["scored"],0)
        scopes = [dict(r,meta=dict(scope=str(i//4+1))) for i,r in enumerate(unscoped)]
        self.assertEqual(adaptive.summary(scopes)[0]["hosts"],9)
        self.assertEqual(adaptive.summary(scopes)[1]["scored"],0)
        with self.assertRaisesRegex(ValueError,"MODEL_BUDGET"):
            adaptive.summary(events(2001))
        with self.assertRaisesRegex(ValueError,"INVALID_TIME"):
            adaptive.summary([dict(events()[0],lo=100)])
        with self.assertRaisesRegex(ValueError,"COHORT_BUDGET"):
            list(continuous_study.blocks([("a",(1,1,"id",None,"x"))]*16385))
        novel = [dict(row,meta={"action":"action"+row["id"],"object_type":"FILE"}) for row in events(36)]
        self.assertEqual(adaptive.summary(novel)[1]["excess"],3)

    def test_behavior_graph_and_gradient(self):
        rows = events()
        graph = adaptive.BehaviorGraph()
        neural = adaptive.OnlineSAGE()
        before = deepcopy(neural.layer)
        for _,r in adaptive.project(rows):
            neural.observe(graph,[r])
            graph.step([r])
        self.assertNotEqual(before,neural.layer)
        self.assertEqual(len(neural.values),25)
        self.assertEqual(neural.trained,33)
        self.assertTrue(all(0<=p<=100 for p in neural.values.values()))
        self.assertLess(neural.values["34"], neural.values["10"])
        self.assertEqual(adaptive.summary([dict(r, op="send" if i>=10 else "read")
                                           for i,r in enumerate(rows[:20])])[0]["drift"],1)

    def test_continuous_crosses_fetch_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            file = home/"input.jsonl"
            file.write_text("".join(json.dumps(r)+"\n" for r in records(1006)),encoding="utf-8")
            store.ingest(home/"cases","Demo",[("ecar",file)],build_graph=graph.build_graph,rules=graph.RULESET,parquet=False)
            results = continuous_study.run(home/"cases","Demo")
            self.assertEqual(results["observed"],1006)
            self.assertEqual(results["online_sage_scored"],996)
            self.assertEqual(results["adaptive_scored"],1004)
            self.assertNotIn("workstation",json.dumps(results))
            self.assertIsNone(results["f1"])

    def test_public_aggregates_keep_distinct_denominators(self):
        entries = [store._parse(json.dumps(item).encode(),"ecar",None)[0] for item in records(80)]
        report = public_labels.score(entries,True)
        self.assertEqual(report["online_sage"]["scored"],70)
        self.assertEqual(report["adaptive"]["scored"],78)
        self.assertEqual(report["v4"]["scored"],0)
        self.assertIsNone(report["online_sage"]["f1"])
        self.assertNotIn("event_id",json.dumps(report))
        self.assertNotIn("workstation",json.dumps(report))


class Experiments(unittest.TestCase):
    def test_reproducible_component_dispatch_and_denoising(self):
        model = adaptive_structure.ready()
        g = research.holdout(400)[0]
        self.assertEqual(adaptive_structure.summary(g)["flagged"],2)
        small = research.Graph(events(2), [("0","1")])
        self.assertEqual(len(model.predict(small)),2)
        scene = shift(50000,True)[0]
        old = deepcopy(scene.ops)
        p = model.predict(scene)
        self.assertEqual(p, model.predict(scene))
        self.assertEqual(old,scene.ops)
        self.assertTrue(all(0<=x<=1 for x in p.values()))
        self.assertEqual(len(p),len(scene.ids))
        self.assertLess(len(model.predict(lab._thin(scene))),len(scene.ids))
        scene.ops[0]=research.OPS.index("auth")
        self.assertEqual(model.predict(scene),{})
        self.assertEqual(model.chain_threshold,max(model.grid,key=lambda r:(r["f1"],r["cut"]))["cut"])

    def test_different_scopes_and_strict_paths(self):
        actual = dict(complete=True,truth=[["a","b","c"],["x","y"]],
                      predicted=[["a","b","c"],["y","x"],["a","b","c"]])
        result = study.paths(actual)
        self.assertEqual(result["path"]["f1"],.5)
        self.assertAlmostEqual(result["directed_edge"]["f1"],2/3,places=5)
        self.assertNotIn('"a"',json.dumps(result))
        with self.assertRaises(ValueError):
            study.paths(dict(actual,complete=False))
        with self.assertRaises(ValueError):
            study.paths(dict(actual,truth=[["a","a"]]))

    def test_matched_model_probabilities(self):
        pairs = [adaptive_structure.serial(seed,True) for seed in range(350,450)]
        m = calibrated_study.Local(pairs)
        seq = pairs[0][1]
        result = m.probabilities(seq)
        self.assertEqual(len(result),len(seq))
        self.assertTrue(all(0<=p<=1 for p in result))
        self.assertEqual(result,m.probabilities(seq))
        with self.assertRaises(ValueError):
            m.probabilities(seq*128)

    def test_reliability_and_paired_randomization(self):
        self.assertIsNone(study.reliability([])["ece"])
        v = study.reliability([(1., True),(0.,False),(.2,None)])
        self.assertEqual((v["count"],v["brier"],v["ece"]),(2,0,0))
        trial = lab.tally({"a":True},{"a":90},50)
        self.assertEqual(study.paired([trial],[trial])["p"],1)
        missed = lab.tally({"a":True},{},50)
        self.assertEqual(study.paired([missed]*15,[trial]*15)["delta"],1)

    def test_reviewer_threshold_guard_and_holdout(self):
        controls = [(10,10,False)]*35
        training = controls+[(0,90,True)]*5
        inverse = controls+[(90,0,True)]*5
        a = dict(calibrate=controls,feedback=training,gate=training,holdout=inverse)
        promoted = feedback.update(a)
        self.assertEqual(promoted["status"],"promoted")
        self.assertEqual(promoted["active"],feedback.update(dict(a,holdout=training))["active"])
        failures = [(80,80,False)]*35+[(90,90,True)]*5
        self.assertEqual(feedback.update(dict(a,gate=failures))["status"],"suspended")
        gate = [(10,80,False)]*35+[(90,0,True)]*5
        self.assertEqual(feedback.update(dict(a,gate=gate))["status"],"rolled_back")
        with self.assertRaises(ValueError):
            feedback.update(dict(a,calibrate=[(9,9,None)]*100))

class Independent(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_ballot_progress_refuses_mismatched_content(self):
        from tools import review_study
        keys = {"A":{"a":{"event_id":"item","digest":study.digest({})}},
                "B":{"b":{"event_id":"item","digest":study.digest({})}}}
        packet = {"version":review_study.VERSION,"count":1,"keys":keys}
        private, a, b = [self.tmp/k for k in ("keys", "a", "b")]
        private.write_text(json.dumps(packet))
        def ballot(path, name, vote, reason, evidence):
            path.write_text(json.dumps(dict(version=packet["version"],reviewer=name,
                items=[dict(token=path.name,vote=vote,reason=reason,evidence=evidence)])))
        def progress():
            return review_study.progress(private,study.digest(packet),a,b)
        ballot(a,"Alice","normal","fixture",{})
        ballot(b,"",None,"",{})
        self.assertIsNone(progress()["agreement"])
        self.assertEqual(progress()["pending"],1)
        ballot(b,"alice","unknown","fixture",{})
        with self.assertRaises(ValueError):
            progress()
        ballot(b,"Bob","unknown","fixture",{})
        self.assertEqual(progress()["agreement"]["unknown_b"],1)
        ballot(b,"Bob","unknown","fixture",{"changed":1})
        with self.assertRaises(ValueError):
            progress()

    def test_feedback_manifest_aggregate_and_no_reuse(self):
        from tools import review_labels
        root = self.tmp/"cases"
        groups = []
        for i, split in enumerate(feedback.SPLITS):
            case = f"Demo{i}"
            source = self.tmp/f"synthetic{i}"
            source.write_text("".join(json.dumps(dict(r,hostname=case))+"\n" for r in records(52)))
            info = store.ingest(root,case,[("ecar",source)],build_graph=graph.build_graph,
                                rules=graph.RULESET,parquet=False)
            # Synthetic simulated reviews for the file contract only.
            with closing(store.open_snapshot(root,case,info["snapshot_id"])) as db:
                truth = {row[0]: n>=46 for n,row in enumerate(db.execute("SELECT id FROM events ORDER BY t"))}
            packet = dict(version=review_labels.VERSION, case_id=case,snapshot_id=info["snapshot_id"],
                sheets=["one","two"],labels=truth,stats=dict(positives=6,negatives=46,total=52,unresolved=0))
            name = f"votes{i}.json"
            (self.tmp/name).write_text(json.dumps(packet))
            groups.append(dict(split=split,file=name,digest=study.digest(packet)))
        plan = self.tmp/"feedback.json"
        plan.write_text(json.dumps(dict(version=1,groups=groups)))
        value = feedback.run(root,plan)
        self.assertEqual(value["sizes"]["gate"],52)
        self.assertNotIn("Demo0",json.dumps(value))
        plan.write_text(json.dumps(dict(version=1,groups=groups+groups)))
        with self.assertRaises(ValueError):
            feedback.run(root,plan)

    def test_transfer_uses_only_training_activity_dictionary(self):
        scenes = []
        for i, partition in enumerate(("train","calibration","holdout")):
            rows=["id,date,user,pc,activity"]
            for n in range(16):
                rows.append(f"e{i}-{n},03/08/2025 20:00:{n:02},u{i},p{i},"+("Logon" if n%2 else "Logoff"))
            name = f"test{i}.csv"
            (self.tmp/name).write_text("\n".join(rows))
            scenes.append(dict(split=partition,file=name,group=f"g{i}",profile="cert-logon"))
        plan = self.tmp/"manifest.json"
        plan.write_text(json.dumps(dict(version=1,projection="activity",scenes=scenes)))
        row = study.transfer(plan)["holdout"]["cert-logon"]
        self.assertEqual(row["metrics"]["unknown"],16)
        self.assertIsNone(row["metrics"]["f1"])
