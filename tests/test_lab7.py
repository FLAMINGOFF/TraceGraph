from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree

from tracegraph import demo, desk, lab7, lab7_model, service
from tracegraph.graph_models import Graph
from tools import study7, rules7
from tools.sage4_study import shift

SAMPLE = """title: Example
id: internal-revision
logsource: {product: ecar}
detection:
  x: {op: read}
  condition: x
"""
OTHER = SAMPLE.replace("op: read", "op: send")


def example(key, op, truth):
    return dict(row=dict(id=key,op=op,kind="ecar",host="h",actor="a",object="file",pid=2,
                         origin_id="raw"),expected=truth)


class Rules(unittest.TestCase):
    def setUp(self):
        self.rows = [example("one","read",True),example("two","send",False)]

    def test_no_negative_by_default(self):
        report = rules7.evaluate(OTHER,SAMPLE,self.rows)
        self.assertEqual(report["state"],"no_new_errors")
        self.assertEqual(report["corrections"]["fixed"]["sample_numbers"], [1,2])
        self.assertEqual(report["candidate"]["exercised"],1)
        self.assertEqual(report["candidate"]["f1"],1.)
        self.assertNotIn("internal-revision",json.dumps(report))
        self.rows[0]["expected"] = None
        no = rules7.evaluate(OTHER,SAMPLE,self.rows)
        self.assertEqual(no["state"],"insufficient")
        self.assertEqual(no["candidate"]["unknown"],1)
        self.assertEqual(no["candidate"]["tp"],0)

    def test_new_misses_and_false_positives_fail_even_if_f1_is_unchanged(self):
        rows = self.rows + [example("three","read",False),example("four","send",True)]
        result = rules7.evaluate(SAMPLE,OTHER,rows)
        self.assertEqual(result["state"],"regression")
        self.assertEqual(result["errors"],dict(read=dict(fn=1),send=dict(fp=1)))
        self.assertEqual(result["corrections"]["regression"]["count"],2)
        self.assertEqual(result["baseline"]["f1"], result["candidate"]["f1"])

    def test_fail_closed(self):
        for samples in ([],self.rows*2,[{}],[example("Z","read",1)]):
            with self.assertRaises(ValueError):
                rules7.evaluate(OTHER,SAMPLE,samples)
        with self.assertRaises(ValueError):
            rules7.evaluate(SAMPLE,"title: broken",self.rows)

    def test_revision_history_and_stale_writers(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            ref = service.dispatch(root,"demo",{})
            run = service.dispatch(root,"trace",dict(ref,max_hops=8))
            def request(action, **kw):
                return service.dispatch(root,"v7",dict(ref,run_id=run["run_id"],section="lab",
                                                  action=action,masked=True,**kw))
            self.assertEqual(request("history")["revisions"],[])
            experiment = request("compare",yaml=SAMPLE)
            self.assertEqual(experiment["state"],"insufficient")
            self.assertGreater(experiment["candidate"]["hits"],0)
            self.assertNotIn("internal-revision",json.dumps(experiment))
            self.assertFalse(experiment["revisions"])
            saved = request("save_rules",yaml=SAMPLE,expected="")
            first = saved["saved"]
            with self.assertRaisesRegex(ValueError,"PERMISSION_DENIED"):
                request("copy_rules",candidate=first)
            unmasked = service.dispatch(root,"v7",dict(ref,run_id=run["run_id"],section="lab",
                                         action="copy_rules",masked=False,candidate=first))
            self.assertEqual(unmasked["yaml"],SAMPLE)
            with self.assertRaisesRegex(ValueError,"STALE_REVISION"):
                request("save_rules",yaml=OTHER,expected="")
            self.assertEqual(len(request("history")["revisions"]),1)
            second = request("save_rules",baseline=first,yaml=OTHER,expected=first)
            self.assertEqual(request("history")["revisions"][0]["baseline"],first)
            reverse = request("compare",baseline=second["saved"],candidate=first)
            self.assertEqual(reverse["candidate"],experiment["candidate"])
            with self.assertRaisesRegex(ValueError,"UNKNOWN_REVISION"):
                request("compare",candidate="absent")
            with self.assertRaisesRegex(ValueError,"AMBIGUOUS_CANDIDATE"):
                request("compare",candidate=first,yaml=OTHER)
            path = root / demo.CASE / "rules7.json"
            original = path.read_text()
            path.write_text(json.dumps(list(reversed(json.loads(original)))))
            with self.assertRaisesRegex(ValueError,"INVALID_RULE_HISTORY"):
                request("history")
            path.write_text(original.replace("internal-revision","revised"))
            with self.assertRaisesRegex(ValueError,"INVALID_DOCUMENT"):
                request("history")

    def test_blind_consensus(self):
        with TemporaryDirectory() as d:
            base = Path(d)
            votes = dict(A=dict(vote="normal"),B=dict(vote="anomaly"))
            for agreed in (False,True):
                if agreed:
                    votes["A"]["vote"]="anomaly"
                (base/"labels.json").write_text(json.dumps({desk.sha(["s","event"]):votes}))
                self.assertEqual(lab7._votes(base,"s",["event"],"operator")["event"],
                                 True if agreed else None)
                self.assertFalse(lab7._votes(base,"s",["event"],None))
                self.assertFalse(lab7._votes(base,"older",["event"],"operator"))

    def test_matched_contrast_counts_parents_once_and_excludes_unmatched_hosts(self):
        events = {key:dict(kind="ecar",host="B" if key=="c" else "A",op=op)
                  for key,op in zip("abcdef", ("read","partial","read","send","send","read"))}
        edges = [("a","d","actor"),("a","e","actor"),("b","f","actor"),("c","f","actor")]
        report = lab7._contrast(events,edges,"read","actor","send")
        self.assertEqual(report["difference"],1.)
        self.assertEqual(report["sources"],2)
        self.assertEqual(report["p"],1.)
        self.assertIsNone(lab7._contrast(events,edges,"partial","version","send"))
        self.assertIsNone(lab7._contrast(events,edges,"bro","actor","send"))

    def test_temporal_ablation_sandbox(self):
        with TemporaryDirectory() as d:
            root=Path(d)
            ref=service.dispatch(root,"demo",{})
            run=service.dispatch(root,"trace",dict(ref,max_hops=8))
            report=service.dispatch(root,"v7",dict(ref,run_id=run["run_id"],section="lab",action="study"))
            self.assertTrue(report["motifs"])
            self.assertTrue(report["explanations"])
            for e in report["explanations"]:
                for a in e["supporting"]:
                    self.assertIn([a,e["target"],e["kind"]],run["links"])
            self.assertIsNotNone(report["drift"]["js"])
            self.assertEqual(run["links"],service.dispatch(root,"trace",dict(ref,max_hops=8))["links"])


class Candidate(unittest.TestCase):
    def test_no_id_or_labels_and_abstain_on_disconnected(self):
        g,_=shift(719100,True)
        m=lab7_model.Challenger()
        channel, values=m.infer(g)
        self.assertEqual(channel,"pooled")
        self.assertTrue(all(0<=x<=1 for x in values.values()))
        other=deepcopy(g)
        other.ids=list(reversed(g.ids))
        self.assertEqual(list(m.predict(other).values()),list(values.values()))
        self.assertEqual(m.predict(Graph([dict(t=1,op="read",id="orphan")],[])),{})

    def test_recorded_public_aggregates_and_chart(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root/"verification/study7.json").read_text(encoding="utf-8"))
        fingerprint = report.pop("digest")
        self.assertEqual(study7.digest(report),fingerprint)
        self.assertEqual(study7.gate(report["validation"]),report["decision"])
        self.assertFalse(report["decision"]["automatic_promotion"])
        self.assertEqual(study7.svg(report),(root/"docs/figures/study7.svg").read_text(encoding="utf-8"))
        self.assertEqual(report["independent_feedback"]["status"],"not_supplied")

    def test_non_compensatory_gate_and_chart(self):
        def table():
            row=dict(coverage=1,f1=.91,false_positive_rate=.002,bootstrap=dict(f1=[.89,.94]))
            return dict(v6=dict(row),v7=row)
        rows={name:dict(full=table(),drop_edges=table()) for name in ("mixed","swap","normal")}
        self.assertTrue(study7.gate(rows)["eligible"])
        rows["mixed"]["full"]["v7"]["f1"]=.89
        rows["normal"]["full"]["v7"]["false_positive_rate"]=.003
        rows["swap"]["drop_edges"]["v7"]["coverage"]=.9
        reasons=study7.gate(rows)["reasons"]
        self.assertIn("mixed.full.target",reasons)
        self.assertIn("normal.full.false_alarm_regression",reasons)
        self.assertIn("swap.drop_edges.coverage",reasons)
        rows["normal"]["full"]["v7"]["f1"]=rows["normal"]["drop_edges"]["v7"]["f1"]=None
        ElementTree.fromstring(study7.svg(dict(holdout=rows)))


if __name__=="__main__":
    unittest.main()
