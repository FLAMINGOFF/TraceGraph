"""Synthetic fixtures. These tests never run an external model or open a connection."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tracegraph import service, store, insight, insight_cloud

T = "2026-01-01T00:00:00Z"
T2 = "2026-01-01T00:00:03Z"
T3 = "2026-01-01T00:00:05Z"
BASE = 1767225600000000


class Pinned(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cases"
        self.case = "Lab"
        self.number = 0

    def call(self, method, **params):
        return service.dispatch(self.root, method, dict(case_id=self.case, **params))

    def put(self, kind, *items):
        self.number += 1
        path = self.home / f"{kind}{self.number}.txt"
        path.write_bytes(b"".join(item if isinstance(item, bytes) else json.dumps(item).encode()+b"\n"
                                  for item in items))
        return self.call("import", kind=kind, path=path, parquet=False)

    def select(self, seed=None, **kwargs):
        if not seed:
            seed = self.call("search", limit=1)["events"][0]["id"]
        run = self.call("trace", seed=seed, **kwargs)
        self.ref = dict(run_id=run["run_id"], snapshot_id=run["snapshot_id"])
        return run

    def demo(self):
        info = service.dispatch(self.root, "demo", {})
        self.case = info["case_id"]
        return self.select(info["seed"], max_hops=7)

    def inspect(self, part, **values):
        return self.call("insight", section=part, **self.ref, **values)[part]


def file(i, t, op="replace", **extras):
    return dict(id=f"r{i}", actor="editor", object="data", t=t, host="H", op=op, **extras)


class Continuity(Pinned):
    def test_silence_never_inserts_a_link_and_tracks_quarantines(self):
        records = [file(i, t) for i, t in enumerate((1, 2, 3, 4, 50, 51))]
        self.put("replay", *records, file(10, 52), file(10, 54), b"incomplete\n")
        self.select("r5", max_hops=0)
        report = self.inspect("coverage")
        self.assertEqual(report["events"], 1)
        self.assertEqual(report["silence"], 1)
        self.assertEqual(report["sources"][0]["events"], 6)
        self.assertEqual(report["sources"][0]["threshold_us"], 5_000_000)
        outage, = (f for f in report["findings"] if f["type"]=="silence")
        self.assertEqual(outage["refs"], ["r3", "r4"])
        self.assertEqual(outage["duration_us"], 46_000_000)
        self.assertEqual(report["conflicts"], 2)
        self.assertEqual(report["gaps"], 2)
        self.assertEqual(self.inspect("coverage", gap_us=46_000_000)["silence"], 0)
        self.assertEqual(self.call("rerun", **self.ref)["links"], [])

    def test_overlap_and_missing_observation(self):
        self.put("replay", file(1,1,"read"), file(2,2), file(3,3,"read", uncertainty_us=2_000_000))
        self.select("r1")
        report = self.inspect("coverage", language="en", gap_us=1)
        self.assertEqual(report["silence"], 0)
        self.assertIn(dict(observed=False, check="write", refs=["r1"]), report["hypotheses"])
        self.select("r3")
        report = self.inspect("coverage")
        self.assertGreater(report["conflicts"], 0)
        self.assertIn("ambiguous_version", [f["code"] for f in report["findings"]])
        self.assertEqual(report["unknown_cadence"], 1)

    def test_stream_generations_are_separate(self):
        path = self.home / "stream"
        def observe(row, mode):
            with path.open(mode) as output:
                output.write(json.dumps(row)+"\n")
            self.call("poll", kind="replay", path=path, parquet=False)
        observe(file(1, 1), "w")
        observe(file(2, 10), "a")
        path.unlink()
        observe(file(3, 20), "w")
        self.select("r3")
        report = self.inspect("coverage", gap_us=1)
        self.assertEqual(report["silence"],1)
        self.assertEqual(len(report["sources"]),2)

    def test_newest_window_reports_capping(self):
        self.put("replay", *[file(i,i) for i in range(10)])
        self.select("r9")
        with patch.object(insight, "SAMPLE", 4):
            report = self.inspect("coverage")
            self.assertTrue(report["limited"])
            self.assertEqual(report["sources"][0]["start"], 6_000_000)

    def test_demo_sections_are_deterministic_readonly_and_audited(self):
        self.demo()
        sid = self.ref["snapshot_id"]
        a = self.call("insight", **self.ref)
        b = self.call("insight", **self.ref)
        self.assertEqual(a, b)
        self.assertEqual(set(a), {"coverage","agent","cloud","causal","digest","limited"})
        self.assertEqual(a["cloud"]["events"], 0)
        self.assertEqual(store.current(self.root, self.case), sid)
        self.assertEqual(self.call("audit")["entries"][0]["action"], "insight")
        self.assertNotIn("stock.csv", json.dumps(a))
        with self.assertRaisesRegex(ValueError, "CANCELLED"):
            service.dispatch(self.root, "insight", dict(case_id=self.case, **self.ref), lambda: True)
        with self.assertRaisesRegex(ValueError, "INVALID_SECTION"):
            self.inspect("unknown")

    def test_no_edges_prior_and_parameter_guards(self):
        self.put("replay", file(1,1))
        self.select("r1")
        v = self.inspect("causal", prior=.32, samples=64)
        self.assertEqual(v["posterior"], .32)
        self.assertEqual(v["interval"], [.32, .32])
        self.assertEqual(v["influence"], [])
        for field, value in (("loss",1), ("prior",0), ("prior",True), ("samples",30), ("samples",1025),
                             ("loss",float("nan")), ("exclude",["outside"]), ("exclude",["r1","r1"])):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.inspect("causal", **{field:value})
        with self.assertRaises(ValueError):
            self.inspect("coverage",gap_us=False)

    def test_closed_form_and_structural_intervention(self):
        first, last = file(1,1), file(2,2,"read")
        last["actor"] = "reader"
        self.put("replay", first, last)
        for seed, direction, omitted in (("r1","forward","r2"),("r2","backward","r1")):
            self.select(seed, direction=direction)
            v = self.inspect("causal", prior=.4, loss=0, exclude=[omitted], samples=64)
            self.assertAlmostEqual(v["posterior"], .4*.6/(.4*.6+.6*.18), places=6)
            self.assertEqual(v["intervened"], .4)
            self.assertEqual(v["retained"], 1)
            self.assertEqual(v["stability"], 1.0)
            self.assertEqual(v["interval"], [v["posterior"]]*2)
            self.assertEqual(v["influence"][0]["event_id"], omitted)
            for i in (0,1):
                self.assertAlmostEqual(sum(x[i] for x in v["emissions"].values()), 1)
            self.assertLess(self.inspect("causal", loss=.8)["stability"], .5)

    def test_joint_removal_respects_independent_paths(self):
        self.demo()
        baseline = self.inspect("causal")
        self.assertGreater(len(baseline["evolution"]),1)
        self.assertGreater(baseline["stability"],0)
        self.assertLess(baseline["stability"],1)
        self.assertEqual(baseline, self.inspect("causal"))
        item = baseline["influence"][0]
        changed = self.inspect("causal", exclude=[item["event_id"]])
        self.assertEqual(changed["retained"]+item["lost"],baseline["events"])
        self.assertAlmostEqual(changed["intervened"]-baseline["posterior"], item["delta"], places=5)


class Investigator(Pinned):
    def test_quoted_path_and_draft_cross_references(self):
        self.put("replay",file(1,1),file(2,2,"read"),file(3,3))
        self.select("r3")
        request = 'Find the path from "r1" to "r3"'
        draft = "[r1] -> [r2] → [r3] proves transfer\n[r3] → [r2]\n[not-in-scope]\nNo citation"
        v = self.inspect("agent", question=request, draft=draft, language="en")
        self.assertIn("2 hops", v["answer"])
        self.assertEqual(v["citations"], ["r1","r2","r3"])
        self.assertEqual({r["code"] for r in v["review"]},
                         {"unknown","candidate","uncited","certainty","edge"})
        self.assertNotIn("not-in-scope",json.dumps(v))
        self.assertEqual(self.inspect("agent", question='从 "r3" 到 "r1"')["citations"], [])
        self.assertEqual(self.inspect("agent", question='从 "data" 到 "r1"')["citations"], [])
        self.assertEqual(self.inspect("agent", question="时间线 host=absent")["citations"], [])
        with self.assertRaises(ValueError):
            self.inspect("agent", draft="a"*8193)

    def test_local_model_consensus_only_receives_question(self):
        self.demo()
        with patch.dict(os.environ, TRACEGRAPH_AGENT_MODELS="mlx:model,openai:other,ollama:alternative"), \
                patch("http.client.HTTPConnection") as connection:
            no_model = self.inspect("agent", question="timeline")
            self.assertFalse(connection.called)
            with self.assertRaisesRegex(ValueError,"INVALID_MODEL"):
                self.inspect("agent",question="timeline",model=True)
            response = connection.return_value.getresponse.return_value
            response.status = 200
            content = json.dumps(dict(topic="timeline",priority="latest"))
            mocked = json.dumps(dict(choices=[{"message":{"content":content}}])).encode()
            response.read.side_effect = [mocked,mocked,json.dumps({"response":content}).encode()]
            result = self.inspect("agent",question="timeline",model=True,masked=False,draft="private text")
            self.assertEqual([c["status"] for c in result["checks"]][1:], ["agree"]*3)
            self.assertEqual(result["citations"][-1],no_model["citations"][0])
            self.assertEqual([x.args[0] for x in connection.call_args_list], ["127.0.0.1"]*3)
            sent = str(connection.return_value.request.call_args_list)
            self.assertNotIn("private text", sent)
            self.assertNotIn("stock.csv", sent)
            self.assertIn("/v1/chat/completions", sent)
            self.assertIn("/api/generate", sent)

    def test_invalid_plan_unsupported_model_and_port_cannot_expand_scope(self):
        self.demo()
        with patch.dict(os.environ, TRACEGRAPH_AGENT_MODELS="mlx:alpha,mlx:hidden-cloud,https://bad"), \
                patch("http.client.HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            msg = json.dumps(dict(topic="timeline", priority="latest", command="external"))
            response.read.return_value = json.dumps(dict(choices=[{"message":{"content":msg}}])).encode()
            result = self.inspect("agent",question="timeline",model=True,masked=False)
            self.assertEqual(connection.call_count,1)
            self.assertEqual([c["status"] for c in result["checks"]][1:], ["unavailable"]*3)
            with patch.dict(os.environ, TRACEGRAPH_MLX_PORT="host:7000"):
                self.inspect("agent", question="timeline", model=True,masked=False)
            self.assertEqual(connection.call_count,1)

    def test_multiple_questions_and_digest_bound_to_audit(self):
        self.demo()
        message = "主机和进程、上游和下游"
        out = self.call("insight", section="agent", **self.ref, question=message)
        self.assertIn("主机标识",out["agent"]["answer"])
        self.assertIn("上游",out["agent"]["answer"])
        self.assertIn("下游",out["agent"]["answer"])
        latest = self.call("audit")["entries"][0]
        self.assertEqual(latest["detail"],out["digest"])
        self.assertNotIn(message,json.dumps(latest, ensure_ascii=False))

    @unittest.skipUnless(find_spec("nacl"), "requires PyNaCl")
    def test_viewer_is_always_masked_even_if_model_is_requested(self):
        self.put("k8s-pod",Twin.pod("1",T,"Running"))
        self.select()
        self.call("protect", confirm=self.case, user="Writer",password="Synthetic trial only")
        self.call("unlock",user="Writer",password="Synthetic trial only")
        self.call("grant",user="Others",role="viewer",password="Synthetic viewer only")
        self.call("lock")
        self.call("unlock",user="Others",password="Synthetic viewer only")
        with patch.dict(os.environ,TRACEGRAPH_AGENT_MODELS="mlx:demo"), patch("http.client.HTTPConnection") as http:
            data=self.call("insight", **self.ref, masked=False, model=True, question="summary")
            self.assertNotIn("private",json.dumps(data))
            self.assertFalse(http.called)

    def test_private_reference_text_is_never_returned_masked(self):
        self.put("replay", file(1,1))
        self.select("r1")
        self.call("knowledge", title="private_title", text="Inventory and private sample.")
        reply = self.inspect("agent", question="inventory")
        self.assertNotIn("private",json.dumps(reply))
        self.assertEqual(self.inspect("agent",question="inventory",masked=False)["documents"][0]["title"],
                         "private_title")


class Twin(Pinned):
    @staticmethod
    def pod(revision, when, phase, cluster="private_cluster", image="private/image"):
        return dict(kind="Pod", metadata=dict(uid="private_pod", resourceVersion=revision, creationTimestamp=T),
                    cluster=cluster, observedAt=when,
                    spec=dict(nodeName="private_host", containers=[dict(name="app",image=image)]),
                    status=dict(phase=phase))

    def test_pod_lifecycle_and_container_provenance(self):
        img = "private/img@sha256:"+"d"*64
        self.put("k8s-pod",self.pod("1",T,"Pending"), self.pod("2",T2,"Running",image=img),
                 self.pod("3",T2,"Running",cluster="other"))
        self.put("docker",dict(Actor=dict(ID="private_container",Attributes={
            "io.kubernetes.pod.uid":"private_pod","image":img}),
            cluster="private_cluster",hostname="host",time=T3,Action="start",Type="container"))
        self.select()
        before = self.inspect("cloud",at=BASE)
        self.assertEqual(before["events"], 1)
        self.assertEqual(before["resources"], 1)
        mask = self.inspect("cloud",at=BASE+5_000_000,compare_at=BASE)
        self.assertNotIn("private",json.dumps(mask))
        self.assertEqual(mask["resources"], 3)
        state = self.inspect("cloud",masked=False,language="en",compare_at=BASE)
        self.assertEqual(state["events"], 4)
        self.assertEqual(state["timeline"][-1]["image"],img)
        self.assertEqual(state["timeline"][-1]["resource"],"private_container")
        self.assertIn("image",[c["basis"] for c in state["correlations"]])
        self.assertEqual(sum(c["basis"]=="pod" for c in state["correlations"]),2)
        self.assertTrue(any(item["before"].startswith("Pending") and item["after"].startswith("Running")
                            for item in state["changes"]))
        with self.assertRaises(ValueError):
            self.inspect("cloud",compare_at=BASE+1,at=BASE)

    def test_historical_creation_does_not_backdate_latest_configuration(self):
        self.put("k8s-pod", self.pod("1",None,"Running"))
        self.select()
        report = self.inspect("cloud",masked=False,language="en")
        record, = report["timeline"]
        self.assertEqual(record["state"],"Created")
        self.assertFalse(record["image"])

    def test_cross_cloud_uses_explicit_trace_not_equal_names(self):
        trace = "8d"*16
        aws = dict(recipientAccountId="account",eventName="Invoke",eventSource="lambda.amazonaws.com",
                   requestParameters=dict(functionName="private_fn"),userIdentity=dict(principalId="same"),
                   eventTime=T,eventID="a",traceparent=f"00-{trace}-{'e'*16}-01")
        gcp = dict(resource=dict(labels={"project_id":"account"}),timestamp=T2,insertId="1",
                   protoPayload=dict(authenticationInfo=dict(principalSubject="same"),
                                     methodName="CallFunction",resourceName="private_fn"))
        self.put("cloudtrail",aws)
        self.put("gcp",gcp)
        self.select()
        report = self.inspect("cloud",language="en")
        self.assertEqual(report["principals"], 2)
        self.assertEqual(report["correlations"],[])
        self.assertEqual(report["timeline"][0]["state"],"Invocation observed")
        self.put("gcp",dict(gcp,insertId="2",timestamp=T3,trace="projects/my/traces/"+trace))
        self.assertEqual(self.inspect("cloud")["correlations"],[])
        self.select()
        view = self.inspect("cloud",masked=False)
        self.assertTrue(any(r["basis"]=="trace" for r in view["correlations"]))
        self.assertTrue(all(r["candidate"] for r in view["correlations"]))

    def test_permission_history_without_effective_access_claim(self):
        record = dict(eventTime=T, eventID="a", eventSource="iam.amazonaws.com", recipientAccountId="a",
                      eventName="AttachRolePolicy", userIdentity=dict(principalId="analyst"),
                      requestParameters=dict(roleName="private_role", policyArn="private_policy"))
        self.put("cloudtrail",record, dict(record,eventTime=T2,eventID="b",eventName="DetachRolePolicy"),
                 dict(record,eventTime=T3,eventID="c",errorCode="denied"))
        self.select()
        view = self.inspect("cloud",language="en",at=BASE+4_000_000)
        change, = view["changes"]
        self.assertEqual((change["before"],change["after"]),("Grant requested","Revocation requested"))
        self.assertNotIn("private_role",json.dumps(view))
        self.assertEqual(self.inspect("cloud",language="en")["timeline"][-1]["state"],"Failed operation")

    def test_pending_tied_and_corrupt_sources(self):
        first = self.pod("1",T,"Running")
        second = dict(self.pod("2",T2,"Pending"),uncertainty_us=1_000_000)
        manifest = self.put("k8s-pod",first,second)
        self.select()
        pending = self.inspect("cloud",at=BASE+3_000_000)
        self.assertTrue(pending["limited"])
        self.assertEqual((pending["events"],pending["boundary"],pending["uncertain"]),(1,1,1))
        self.assertEqual(pending["inventory"],[])
        self.put("k8s-pod",self.pod("3",T2,"Running"))
        self.select()
        self.assertEqual(self.inspect("cloud")["inventory"],[])
        file = store._source_path(store._case(self.root,self.case), manifest["sources"][0]["sha256"])
        file.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"SNAPSHOT_CHANGED"):
            self.inspect("cloud")

    def test_oversize_projection_limited(self):
        self.put("k8s-pod",self.pod("1",T,"Running"))
        self.select()
        with patch.object(insight_cloud,"MAX_RECORD",10):
            data = self.inspect("cloud",masked=False)
            self.assertTrue(data["limited"])
            self.assertFalse(data["timeline"][0]["image"])
