"""All records in this file are synthetic, no provisioned cloud account is needed."""
from contextlib import closing
from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
import unittest

from tracegraph import cloud, service, store

T = "2026-01-01T00:00:00Z"
T2 = "2026-01-01T00:00:03Z"
PLUGIN = {"name": "local", "fields": {"time": "event.ts", "action": "operation",
                                      "scope": "org", "host": "server", "id": "uid",
                                      "principal": "user", "resource": "asset"}}


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "cases"

    def call(self, method, **params):
        return service.dispatch(self.root, method, dict(case_id='Lab', **params))

    def put(self, kind, *rows, **kwargs):
        path = self.base / kind
        path.write_bytes(b"".join(row if isinstance(row, bytes) else json.dumps(row).encode()+b"\n" for row in rows))
        return self.call('import', kind=kind, path=path, parquet=False, **kwargs)

    def test_aws_identity_scope_and_read_only_timeline(self):
        row = dict(eventID="ev", eventTime=T, eventName="GetObject", eventSource="s3.amazonaws.com",
                   recipientAccountId="111", userIdentity={"principalId":"p1", "accountId":"111"})
        self.put("cloudtrail", row, dict(row, eventID="other", recipientAccountId="222"),
                 dict(row, eventID="ambiguous", userIdentity={}))
        finding = dict(type="Synthetic finding", updatedAt=T2, accountId="111", id="test", severity=2.3,
                       resource={"accessKeyDetails": {"principalId": "p1"},
                                 "instanceDetails": {"instanceId": "i-03"}})
        self.put("guardduty", {"detail":finding}, dict(finding, accountId="222"))
        view = self.call("timeline")
        self.assertEqual(len(view["matches"]), 1)
        link, = view["matches"]
        self.assertEqual((link["order"],link["candidate"],link["basis"]), ("before",True,"principal"))
        focus = self.call("timeline", seed=link["src"])
        self.assertEqual(focus["matches"], view["matches"])
        self.assertEqual(focus["hosts"], ["111","i-03"])
        self.assertEqual(self.call("trace", seed=link["dst"])["links"], [])
        for e in focus["events"]:
            proof = self.call("evidence", event_id=e["id"])
            self.assertEqual(proof["source_id"], e["source_id"])
            self.assertTrue(proof["verified"])
        self.assertEqual(len(self.call("timeline", limit=2, offset=4)["events"]), 1)
        self.assertEqual(self.call("timeline", limit=2)["next_offset"], 2)
        with self.assertRaisesRegex(ValueError,"INVALID_RANGE"):
            self.call("timeline",limit=True)
        with self.assertRaisesRegex(ValueError,"INVALID_WINDOW"):
            self.call("timeline",start=1,end=1)
        with self.assertRaisesRegex(ValueError,"NO_EVENT"):
            self.call("timeline",seed="missing")

    def test_vpc_text_and_cloud_logging_json_no_ip_join(self):
        flow = b"2 111 eni-blue 192.0.2.1 192.0.2.2 54321 443 6 3 128 1767225600 1767225602 ACCEPT OK\n"
        m = self.put("aws-vpc", flow, b"2 111 invalid\n", flow.replace(b"1767225602", b"1767225500"))
        self.assertEqual(m["errors"], {"INVALID_VPC_LAYOUT":1, "INVALID_INTERVAL":1})
        data = {"connection":{"src_ip":"192.0.2.1","dest_ip":"192.0.2.2","src_port":54321,
                              "dest_port":443,"protocol":6},
                "reporter":"SRC","src_instance":{"project_id":"lab","vm_name":"vm1","zone":"a"},
                "start_time":T, "end_time":T2}
        self.put("gcp-vpc", {"timestamp":T, "resource":{"labels":{"project_id":"lab"}}, "jsonPayload":data})
        report = self.call('timeline', start=1767225601000000, end=1767225603000000)
        self.assertEqual(report['matches'], [])
        self.assertEqual(report['hosts'], ['eni-blue','vm1'])
        self.assertTrue(all(row['boundary'] for row in report['events']))
        self.put("gcp", {"timestamp":T2, "resource":{"labels":{"project_id":"lab"}},
                         "protoPayload":{"methodName":"read","resourceName":"projects/lab/zones/a/instances/vm1"}})
        link, = self.call('timeline')['matches']
        self.assertEqual((link['basis'],link['order']), ('resource','overlap'))

    def test_azure_account_and_request_overlap(self):
        self.put("entra",dict(userId="obj",id="e",createdDateTime=T,tenantId="t",
                              deviceDetail=dict(deviceId="dev"),correlationId="a",status={"errorCode":0}))
        self.put("azure",dict(operationName={"value":"read"}, eventTimestamp=T,
                              tenantId="t",subscriptionId="sub",correlationId="a",claims={"oid":"obj"}))
        self.put("defender",dict(machineId="endpoint",alertCreationTime=T2,id="A",aadTenantId="t",
                                 severity="Low",accountObjectId="obj"))
        data = self.call("timeline")
        self.assertEqual(set(data["hosts"]), {"dev","sub","endpoint"})
        self.assertEqual(sorted(x['basis'] for x in data["matches"]), ["principal","principal","request"])
        self.assertEqual(sum(x["order"]=="overlap" for x in data["matches"]), 2)
        self.assertIn("SIGN_IN_SUCCESS",[e['action'] for e in data['events']])

    def test_kubernetes_lifecycle_container_link(self):
        common = {"cluster":"prod","auditID":"request","stageTimestamp":T,"objectRef":{"uid":"pod-A"},
                  "verb":"get","user":{"uid":"op1"}}
        self.put("k8s-audit", dict(common, stage="RequestReceived"), dict(common, stage="ResponseComplete"))
        pod = dict(kind="Pod",metadata={"uid":"pod-A","resourceVersion":"4","creationTimestamp":T2},
                   spec={"nodeName":"blue"},status={"phase":"Running"})
        self.put("k8s-pod",dict(pod,cluster="prod"),dict(pod,cluster="other"),dict(pod,kind="Node"))
        actor = {"ID":"c","Attributes":{"io.kubernetes.pod.uid":"pod-A"}}
        self.put("docker", dict(Actor=actor,timeNano=1767225601000000001,cluster="prod",hostname="red",
                                Action="start",Type="container"))
        all_events = self.call("timeline")["events"]
        self.assertEqual(len(all_events),5)
        e = next(r for r in all_events if r["kind"]=="docker")
        self.assertEqual(e["hi"]-e["lo"],1)
        focus = self.call("timeline",seed=e["id"])
        self.assertEqual(len(focus["events"]),4)
        self.assertEqual(len(focus["matches"]), 5)
        self.assertIn("POD_CREATED", [r["action"] for r in focus["events"]])
        self.assertNotIn("k8s:other",[r["scope"] for r in focus["events"]])

    def test_ad_target_sid_is_scoped(self):
        sid = "S-1-5-21-40-42-43-123"
        system = dict(TimeCreated=T, Channel="Security", Computer="blue",EventID=4624,
                      Provider="Microsoft-Windows-Security-Auditing",EventRecordID=3)
        self.put("ad",dict(System=system,EventData={"TargetUserSid":sid}),
                 dict(System=dict(system,Computer="red",EventID=4720),EventData={"SubjectUserSid":sid}),
                 dict(System=dict(system,Computer="other"),EventData={"TargetUserSid":"S-1-5-18"}))
        actual = self.call("timeline")
        self.assertEqual(len(actual["matches"]),1)
        self.assertIn("USER_CREATED",[e["action"] for e in actual["events"]])
        self.assertIsNone(next(e["scope"] for e in actual["events"] if e["host"]=="other"))

    def test_plugin_revision_is_pinned_and_raw_source_preserved(self):
        row = dict(event={"ts":T},operation="opened",org="sample",server="blue",uid="a",user="p1",
                   asset="contract",offset_us=999999)
        first = self.put("plugin",row,plugin=json.dumps(PLUGIN))
        self.assertEqual(first["counts"]["events"],1)
        old = self.call("timeline")
        self.assertEqual(old["events"][0]["t"],1767225600000000)
        spec = dict(PLUGIN,fields=dict(PLUGIN["fields"],action="asset"))
        second = self.put("plugin",row,plugin=spec)
        self.assertEqual(second["counts"]["events"],1)
        self.assertNotEqual(first["snapshot_id"],second["snapshot_id"])
        self.assertEqual(self.call("timeline")["events"][0]["action"],"contract")
        self.assertEqual(self.call("timeline",snapshot_id=first["snapshot_id"]),old)
        ev=self.call("evidence",event_id=old["events"][0]["id"])
        self.assertTrue(ev["verified"])
        self.assertEqual(json.loads(ev["raw"]),row)

    def test_plugin_path_rules_and_no_namespace_leak(self):
        for spec in (dict(PLUGIN, fields={"host":"o"}),dict(PLUGIN, command="unused"),
                     dict(PLUGIN,fields=dict(PLUGIN["fields"],host="../file")), '{"a":1,"a":2}',
                     dict(PLUGIN,time_format="guess"),dict(PLUGIN,name='x'*50)):
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError,"INVALID_PLUGIN"):
                cloud.plugin_spec(spec)
        row = dict(event={"ts":10},operation="opened",server="blue",user="p1")
        self.put("plugin",row,dict(row,server="red"),plugin=dict(PLUGIN,time_format="ms"))
        data=self.call("timeline")
        self.assertFalse(data["matches"])
        self.assertEqual(data["events"][0]["t"],10000)

    def test_placeholder_identities_are_not_links(self):
        records = [dict(event=dict(ts=T), operation="read", server=host, org="example",
                        user="UNKNOWN", asset="00000000-0000-0000-0000-000000000000") for host in ("x","y")]
        self.put("plugin", *records, plugin=PLUGIN)
        result = self.call("timeline")
        self.assertEqual(len(result["events"]), 2)
        self.assertEqual(result["matches"], [])
        seed = result["events"][0]["id"]
        self.assertEqual(len(self.call("timeline", seed=seed)["events"]), 1)

    @unittest.skipUnless(find_spec("yaml"), "YAML extra unavailable")
    def test_sigma_expanded_fields(self):
        self.put("k8s-audit",dict(cluster="lab",stageTimestamp=T,objectRef={"namespace":"dev","uid":"pod"},
                                  verb="list",stage="ResponseComplete"))
        rules = """title: Review synthetic events
logsource:
  product: kubernetes
detection:
  sel:
    namespace: dev
    stage: ResponseComplete
  condition: sel
"""
        self.assertEqual(len(self.call("scan",rules=rules)["findings"]),1)

    def test_network_matches_for_demo_and_cancellation(self):
        demo = service.dispatch(self.root,'demo',{})
        with closing(store.open_snapshot(self.root,demo['case_id'])) as db:
            result=cloud.timeline(db)
            self.assertEqual([link["basis"] for link in result['matches']],["network","network"])
            with self.assertRaisesRegex(ValueError, "CANCELLED"):
                cloud.timeline(db,cancelled=lambda:True)
