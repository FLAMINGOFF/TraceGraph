"""Offline end-to-end investigation exercises with synthetic sources."""
from pathlib import Path
import json
import secrets
import tempfile
import unittest
from unittest.mock import patch

from tracegraph import service, training7, workspace7
from tracegraph.adapters import event_id
from tracegraph.cloud import KEYS
from tracegraph.forensics import MAP


class Investigation(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = path/"cases"
        self.path = path/"source.jsonl"
        self.base = service.dispatch(self.root, "demo", {})
        self.call = lambda method, **p: service.dispatch(self.root,method,{**self.base,**p})
        self.trace = self.call("trace", max_hops=7)
        self.base["run_id"] = self.trace["run_id"]
        self.section = lambda section, **p: self.call("v7", section=section, **p)

    def test_roles_replan_and_preserve_history(self):
        with patch("tracegraph.insight_agent._compatible", side_effect=AssertionError):
            council = self.section("council", masked=True, model=True)
        self.assertEqual(len(council["roles"]), 6)
        self.assertEqual(council["checks"]["verified"], council["checks"]["cited"])
        refs = council["roles"][0]["refs"]
        self.assertTrue(refs)
        args = dict(action="respond", role="forensics", reason="Protected reason",
                    decision="disputed", head=council["head"], ref=refs[0])
        revised = self.section("council", **args)
        self.assertNotIn("Protected reason",json.dumps(revised))
        self.assertEqual(revised["plan"][0]["role"], "forensics")
        self.assertIn("forensics",revised["disagreements"])
        with self.assertRaisesRegex(ValueError,"STALE_REVISION"):
            self.section("council", **args)
        args.update(head=revised["head"], ref="foreign")
        with self.assertRaisesRegex(ValueError,"INVALID_REFERENCE"):
            self.section("council", **args)
        args.update(ref=refs[0],decision="checked")
        done = self.section("council", masked=False, **args)
        self.assertEqual(len(done["history"]),2)
        self.assertNotIn("forensics",[x["role"] for x in done["plan"]])
        self.assertEqual(done["history"][0]["reason"],args["reason"])
        self.assertEqual(self.call("rerun"),self.trace)

    def test_missed_evidence_and_failed_verification(self):
        d = self.section("council")
        args = dict(action="respond", head=d["head"], role="identity", decision="unresolved",
                    reason="No scoped account in this source")
        with patch("tracegraph.council7._raw", side_effect=ValueError("SNAPSHOT_CHANGED")):
            with self.assertRaisesRegex(ValueError,"SNAPSHOT_CHANGED"):
                self.section("council",**args)
        after = self.section("council",**args)
        self.assertNotIn("identity", [x["role"] for x in after["plan"]])
        self.assertEqual(after["states"]["unresolved"],1)
        self.assertNotIn("checked",after["states"])
        self.assertEqual(len(after["history"]),1)

    def test_model_has_only_enums_and_counts(self):
        received = []
        def provider(payload, name, backend):
            data = json.loads(payload)
            received.append(data)
            self.assertEqual(set(data), {"role","topic","events","unresolved","concern","state"})
            return data["topic"],"latest",12
        with patch.dict("os.environ",TRACEGRAPH_AGENT_MODELS="mlx:local"), \
                patch("tracegraph.insight_agent._compatible",side_effect=provider):
            c = self.section("council",masked=False,model=True)
        self.assertTrue(all(r["agreed"] for r in c["roles"]))
        self.assertEqual(len({r["role"] for r in received}),6)
        self.assertNotIn("stock",json.dumps(received))

    def test_training_isolation_and_timeout(self):
        a = self.section("training",level=4)
        self.assertNotIn("answer",a)
        self.assertNotIn("debrief",a)
        with self.assertRaisesRegex(ValueError,"INVALID_REFERENCE"):
            self.section("training",action="submit",session=a["session"],choice="yes",refs=[8])
        with self.assertRaisesRegex(ValueError,"INVALID_SESSION"):
            training7.play("other", self.base["snapshot_id"],dict(self.base, action="status",session=a["session"]),None)
        with patch("tracegraph.training7.time.monotonic", return_value=training7._sessions[a["session"]]["start"]+181):
            d=self.section("training",action="status",session=a["session"])
        self.assertTrue(d["expired"])
        self.assertEqual(d["score"],0)

    def test_all_four_training_levels(self):
        for level,choice,refs in [(1,"outside",[1,4]),(2,"different",[1,3,5]),
                                  (3,"unknown",[2,3,6]),(4,"unknown",[1,4,7,8])]:
            token=self.section("training",level=level)["session"]
            for action in ("request","next","next"):
                self.section("training",session=token,action=action)
            d=self.section("training",session=token,action="submit",choice=choice,refs=refs)
            self.assertEqual(d["score"],100)
            self.assertEqual(d["missed"],[])
            self.assertTrue(d["finished"])
            with self.assertRaisesRegex(ValueError,"TRAINING_COMPLETE"):
                self.section("training",session=token,action="next")

    def test_identity_ticket_and_artifact_correlation(self):
        mapping = dict(MAP, fields={**MAP["fields"], **{k:k for k in KEYS}})
        rows=[dict(id=str(i),scope=scope,host=host,time=10+i,resource="same",action=act,principal="Alice")
              for i,(host,scope,act) in enumerate([
                ("A","east","process_created"),("A","east","history_visit"),
                ("A","east","fn_created"),("A","east","journal_record"),("B","west","read")])]
        self.path.write_text("".join(json.dumps(item)+"\n" for item in rows))
        self.call("import",case_id="Fusion",kind="plugin",path=self.path,plugin=mapping,parquet=False)
        trace=self.call("trace",case_id="Fusion",seed=event_id("plugin","A",json.dumps(
            ["plugin:TraceGraphForensics","plugin:TraceGraphForensics:east","0"],separators=(",",":"))),
            snapshot_id=None)
        self.base.update(case_id="Fusion",run_id=trace["run_id"],snapshot_id=trace["snapshot_id"])
        aliases = [dict(scope="plugin:TraceGraphForensics:"+s,principal="Alice",subject="ID42",start=9,end=15)
                   for s in ("east","west")]
        changes = [dict(scope=aliases[0]["scope"], principal="Alice",host="A",start=9,end=14,
                        op="history_visit",ticket="private")]
        c = self.section("correlate",aliases=aliases,changes=changes)
        self.assertEqual(c["namesakes"],1)
        self.assertEqual(c["identities"][0]["scopes"],2)
        self.assertEqual(c["counts"],dict(covered=1, outside=4))
        self.assertNotIn("private",json.dumps(c))
        self.assertEqual(c["families"],dict(memory=1,browser=1,disk=1,system=2))
        self.assertEqual(c["links"],6)
        self.assertTrue(all(r["candidate"] for r in c["artifacts"]))
        aliases.append(dict(aliases[0],subject="new",start=12,end=13))
        c = self.section("correlate",aliases=aliases)
        self.assertEqual(len(c["conflicts"]),1)
        self.assertEqual(len(self.section("correlate")["identities"]),2)
        changes[0]["end"]=9
        with self.assertRaises(ValueError):
            self.section("correlate",changes=changes)

    def test_memory_search_scoped_and_masked(self):
        note = dict(action="save",outcome="expected",note="Private assessment",next_step="Cite file")
        d=self.section("memory",**note)
        self.assertNotIn("Private assessment",json.dumps(d))
        self.assertEqual(d["matches"][0]["score"],1)
        with self.assertRaisesRegex(ValueError,"SAME_CASE"):
            self.section("memory",action="match",other_case_id="Demo-01")
        self.call("import",case_id="Other",kind="replay",parquet=False,path=Path("fixtures/01_backward/events.jsonl"))
        trace=self.call("trace",case_id="Other",seed="e5",snapshot_id=None)
        a=self.section("memory",action="match",case_id="Other",run_id=trace["run_id"],
                       snapshot_id=trace["snapshot_id"],other_case_id="Demo-01",masked=False)
        self.assertEqual(a["matches"][0]["note"],note["note"])
        self.assertLess(a["matches"][0]["score"],1)
        v=workspace7._vector(self.trace)
        self.assertNotIn("stock",json.dumps(v))

    def test_board_thread_and_readonly(self):
        ref=self.trace["events"][0]["id"]
        self.assertFalse(self.call("board")["authenticated"])
        with self.assertRaisesRegex(ValueError,"INVALID_USER"):
            self.call("post",event_id=ref,head="",text="Task",kind="handoff",assignee="Unauthenticated")
        a=self.call("post",event_id=ref,head="",text="New note")
        self.assertEqual(a["items"][0]["text"],"New note")
        with self.assertRaisesRegex(ValueError,"STALE_REVISION"):
            self.call("post",event_id=ref,head="",text="Concurrent")
        with self.assertRaisesRegex(ValueError,"INVALID_REFERENCE"):
            self.call("post",event_id="outside",head=a["head"],reply=a["head"],text="Not in run")
        b=self.call("post",event_id=ref,head=a["head"],reply=a["head"],text="Acknowledged",masked=True)
        self.assertEqual(len(b["items"]),2)
        self.assertNotIn("Acknowledged",json.dumps(b))
        self.assertTrue(self.call("attest")["verified"])

    def test_viewer_role(self):
        secret=secrets.token_urlsafe(22)
        self.call("import",case_id="Sec",kind="replay",parquet=False,user="Owner",password=secret,
                  path=Path("fixtures/01_backward/events.jsonl"))
        trace=self.call("trace",case_id="Sec",seed="e5",snapshot_id=None)
        self.base.update(case_id="Sec",run_id=trace["run_id"],snapshot_id=trace["snapshot_id"])
        self.call("grant",user="Reader",role="viewer",password=secret)
        for who in ("Reader", "Owner", "Disabled"):
            with self.assertRaisesRegex(ValueError,"INVALID_USER"):
                self.call("post",event_id="e1",head="",text="Task",kind="handoff",assignee=who)
        self.call("lock")
        self.call("unlock",user="Reader",password=secret)
        for area in ("council","lab","memory","correlate"):
            with self.assertRaisesRegex(ValueError,"PERMISSION_DENIED"):
                self.section(area)
        with self.assertRaisesRegex(ValueError,"PERMISSION_DENIED"):
            self.call("post",text="forbidden",head="",event_id="e1")
        self.assertFalse(self.call("board")["items"])
        frame=self.section("time",action="frame",masked=False)
        self.assertNotEqual(frame["events"][0]["host"],trace["events"][0]["host"])
