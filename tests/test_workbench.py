"""Integration tests for the versioned workbench service. Synthetic cases only."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tracegraph import service, store, assistant


class Workbench(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "work"
        self.logs = self.home / "source.jsonl"
        self.logs.write_bytes(Path('fixtures/01_backward/events.jsonl').read_bytes())
        self.name = "Training"
        self.snapshot = self.load(self.logs)
        self.sid = self.snapshot["snapshot_id"]
        self.trace = self.call("trace",seed="e5")
        self.run = self.trace["run_id"]

    def call(self, method, **kwargs):
        kwargs.setdefault("case_id", self.name)
        return service.dispatch(self.root, method, kwargs)

    def load(self, path, **args):
        return self.call("import", path=path, kind='replay', parquet=False, **args)

    def test_diff_in_both_directions_and_prior_run(self):
        new = self.home/"extra.jsonl"
        row = dict(json.loads(self.logs.read_text().splitlines()[0]), id="e6", t=15, op="read")
        new.write_text(json.dumps(row))
        sid2 = self.load(new)["snapshot_id"]
        result = self.call("diff", other_snapshot_id=self.sid)
        self.assertEqual((result['added'],result['removed'],result['changed']), (1,0,0))
        self.assertEqual(result['samples'][0]['event']['id'],"e6")
        self.assertGreater(result["added_edges"],0)
        rev = self.call('diff',snapshot_id=self.sid,other_snapshot_id=sid2)
        self.assertEqual(rev['removed_edges'],result["added_edges"])
        history = self.call('snapshots')
        self.assertEqual([i["current"] for i in history['snapshots']], [True,False])
        self.assertEqual(history['runs'][0]['run_id'], self.run)
        self.assertEqual(self.trace,self.call('rerun',run_id=self.run,snapshot_id=self.sid))

    def test_explicit_clock_correction_replaces_observations(self):
        sid2 = self.load(self.logs,offset_us=3_000_000,uncertainty_us=50)["snapshot_id"]
        self.assertNotEqual(sid2,self.sid)
        result = self.call("diff",other_snapshot_id=self.sid)
        self.assertEqual(result["changed"],5)
        self.assertEqual(self.call("manifest")["counts"]["events"],5)
        evidence = self.call("evidence",event_id="e1")
        self.assertEqual(evidence["offset_us"],3_000_000)
        self.assertTrue(evidence["verified"])

    def test_strict_compare_is_not_evidence_of_transfer(self):
        self.load(self.logs,case_id='Elsewhere')
        matches = self.call('compare',run_id=self.run,other_case_id='Elsewhere')
        self.assertIn(('e1','e1','object'), [(m['event_id'],m['other_event_id'],m['kind'])
                                             for m in matches["matches"]])
        self.assertEqual(self.trace,self.call('rerun',run_id=self.run))
        with self.assertRaisesRegex(ValueError,'SAME_CASE'):
            self.call('compare',run_id=self.run,other_case_id=self.name)

    def test_audit_detects_changes_but_keeps_case_data_out(self):
        self.call("evidence",event_id="e2")
        self.call("transfer",custodian='Reviewer_02')
        status = self.call("audit")
        self.assertTrue(status['verified'])
        self.assertEqual(status['entries'][0]['detail'],'Reviewer_02')
        self.assertNotIn(self.logs.name,json.dumps(status))
        with closing(sqlite3.connect(self.root/self.name/'audit.sqlite')) as db, db:
            db.execute("UPDATE log SET detail='Reviewer_99' WHERE action='transfer'")
        self.assertFalse(self.call("audit")["verified"])
        with self.assertRaisesRegex(ValueError,'AUDIT_CHANGED'):
            self.call("attest")

    def test_removal_stale_snapshot_unknown_files_and_confirmation(self):
        base = self.root/self.name
        for confirm,sid in [("other",self.sid),(self.name,"0"*64)]:
            with self.assertRaisesRegex(ValueError,"CONFIRM_CASE"):
                self.call("remove",snapshot_id=sid,confirm=confirm)
        extra = base/"keep.txt"
        extra.write_text("do not remove")
        with self.assertRaisesRegex(ValueError,"UNKNOWN_CASE_FILE"):
            self.call("remove",snapshot_id=self.sid,confirm=self.name)
        self.assertTrue(extra.exists())
        extra.rename(base/"stage"/extra.name)
        with self.assertRaisesRegex(ValueError,"UNKNOWN_CASE_FILE"):
            self.call("remove",snapshot_id=self.sid,confirm=self.name)

    def test_uncommitted_source_not_archived(self):
        if not importlib.util.find_spec("nacl"):
            self.skipTest("requires PyNaCl")
        extra = self.root/self.name/"sources"/("0"*64)
        extra.write_bytes(b"failed import")
        password = "not part of any snapshot"
        res = self.call("seal",path=self.home,password=password)
        self.call("remove",snapshot_id=self.sid,confirm=self.name)
        self.call("restore",path=self.home/res['folder'],password=password)
        self.assertFalse(extra.exists())
        with self.assertRaisesRegex(ValueError,'DEMO_READ_ONLY'):
            self.call("demo")
            self.call("seal",case_id="Demo-01",path=self.home,password=password)

    @unittest.skipUnless(importlib.util.find_spec("nacl"), "requires PyNaCl")
    def test_archive_authentication_and_no_partial_restore(self):
        password = "coffee at the station"
        with self.assertRaisesRegex(ValueError,'PASSWORD_LENGTH'):
            self.call("seal",path=self.home,password="small")
        res = self.call("seal",path=self.home,password=password)
        archive = self.home/res['folder']
        original = archive.read_bytes()
        self.assertNotIn(self.logs.read_bytes()[:38],original)
        self.assertNotIn(password.encode(),(self.root/self.name/"audit.sqlite").read_bytes())
        with self.assertRaisesRegex(ValueError,"CASE_EXISTS"):
            self.call("restore",path=archive,password=password)
        self.assertTrue(self.call("remove",snapshot_id=self.sid,confirm=self.name)["ok"])
        self.assertTrue(self.logs.exists())
        for secret, payload in [(password+"!",original),(password,original[:-1]),
                                (password,original+b"append"),(password,original[:-26]+b"X"*26)]:
            archive.write_bytes(payload)
            with self.assertRaisesRegex(ValueError,"ARCHIVE_"):
                self.call("restore",path=archive,password=secret)
            self.assertFalse((self.root/self.name).exists())
        archive.write_bytes(original)
        self.call("restore",path=archive,password=password)
        self.assertEqual(self.call("rerun",run_id=self.run),self.trace)
        self.assertTrue(self.call("attest")["verified"])

    def test_local_assistant_no_network_by_default(self):
        q = dict(run_id=self.run,question="来源是什么，有哪些上游依赖？")
        with patch("http.client.HTTPConnection",side_effect=AssertionError()):
            a = self.call("ask",**q)
        self.assertEqual(a["mode"],"offline")
        self.assertEqual(set(a["citations"]),{'e1','e2','e5'})
        self.assertNotIn('H1',a['answer'])
        with patch.dict("os.environ",{"TRACEGRAPH_MODEL":"local-demo"}), \
                patch("http.client.HTTPConnection") as conn:
            resp = conn.return_value.getresponse.return_value
            resp.status = 200
            resp.read.return_value = json.dumps({"response":'{"topic":"file"}'}).encode()
            a = self.call("ask",model=True,**q)
            self.assertEqual((a["mode"],a["topic"]),('local','file'))
            self.assertNotIn(self.sid, str(conn.return_value.request.call_args))
            resp.read.return_value = json.dumps({"response":"unverified text"}).encode()
            a = self.call("ask",model=True,**q)
            self.assertEqual(a["mode"],"offline")
            self.assertNotIn("unverified",a['answer'])

    @unittest.skipUnless(importlib.util.find_spec("docx") and importlib.util.find_spec("reportlab"),
                         "requires report renderers")
    def test_selection_minimal_and_report_integrity(self):
        opts = dict(run_id=self.run,privacy='minimal',formats=['pdf','docx','html'],path=self.home)
        for ids in [['e5','e1'],['e1'],['e5','e999']]:
            with self.assertRaisesRegex(ValueError,"INVALID_PATH"):
                self.call("export",**opts,event_ids=ids)
        folder = self.home/self.call("export",**opts,event_ids=['e5','e2'])["folder"]
        result = json.loads((folder/'evidence.json').read_bytes())
        self.assertEqual(len(result),2)
        for item in result:
            self.assertTrue({'line','source','t_us','line_digest'}.isdisjoint(item))
        payloads = json.loads((folder/'checksums.json').read_bytes())
        self.assertEqual(len(payloads),6)
        for fname,h in payloads.items():
            data = (folder/fname).read_bytes()
            self.assertEqual(sha256(data).hexdigest(),h)
        self.assertTrue((folder/'report.pdf').read_bytes().startswith(b'%PDF'))
        with zipfile.ZipFile(folder/'report.docx') as z:
            xml = z.read('word/document.xml')
        for data in (xml,(folder/'report.html').read_bytes()):
            self.assertIn(self.run.encode(),data)
            self.assertNotIn(b'H1',data)

    def test_fanout_budget_preserves_first_choices(self):
        row = json.loads(self.logs.read_text().splitlines()[0])
        path = self.home/'fanout'
        with path.open('w') as f:
            print(json.dumps(row),file=f)
            for i in reversed(range(800)):
                print(json.dumps(dict(row,id=f'x{i:04}',actor=f'a{i}',t=10+i,op='read')),file=f)
        self.load(path,case_id='Fanout')
        result = self.call("trace",case_id='Fanout',seed='e1',direction='forward',max_events=9)
        self.assertEqual([r["id"] for r in result["events"]],['e1']+[f'x{i:04}' for i in range(8)])
        self.assertTrue(result["truncated"])
