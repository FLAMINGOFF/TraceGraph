"""Synthetic regression checks for the 3.0 desktop and IPC endpoints."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from tracegraph import service, locker, store, desk


class Session(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "store"
        self.source = Path("fixtures/01_backward/events.jsonl")
        self.creds = dict(user="Admin", password="Temporary demonstration")
        self.params = dict(kind="replay",path=self.source,parquet=False)

    def call(self, method, **kw):
        return service.dispatch(self.root, method, {"case_id":"Sample", **kw})


@unittest.skipUnless(importlib.util.find_spec("nacl"),"requires PyNaCl")
class Pages(Session):
    def test_filter_stripes_match_all_alignments_and_detect_missing_groups(self):
        from nacl.secret import SecretBox
        from tracegraph import pages
        box = SecretBox(os.urandom(SecretBox.KEY_SIZE))
        state = {"case":"Sample", "snapshot":"rev"}
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE search_filters(page INTEGER PRIMARY KEY, bitmap BLOB)")
            keys = (b"e901fa52", "测试片段".encode(), b"abcdefgg")
            for group, needle in enumerate(keys):
                items = [pages._filter(b"." * i + needle) for i in range(4)]
                items.append(pages._filter(b""))
                pages._publish_filters(db, box, state, group, items)
            for group, needle in enumerate(keys):
                probes = [pages.crc32(needle[i:i+5]) & pages.MASK for i in range(4)]
                self.assertEqual(pages._select_pages(db,box,state,group,5,probes),set(range(4)))
            db.execute("DELETE FROM search_filters")
            with self.assertRaisesRegex(ValueError,"SEARCH_INDEX_CHANGED"):
                pages._select_pages(db,box,state,0,5,probes)

    def test_boundaries_text_rekey_fallback_and_tamper(self):
        file = self.base/"data"
        file.write_text("".join(json.dumps(dict(id=f"r{i}",host="研究A",actor="x", object=f"log{i%7}",
                                                   op="read",pid=i,t=i))+"\n" for i in range(615)))
        self.call("import", **dict(self.params,path=file))
        searches = [dict(text=t, offset=o, limit=n) for t,o,n in
                    [("",0,1),("",254,9),("",511,256),("",820,8),("log2",5,400),("研究a",13,321),
                     ("x",600,80),("12",0,1000),("log4",95,6),("unknown",0,2)]]
        previous = [self.call("search", **p) for p in searches]
        self.call("protect", confirm="Sample", **self.creds)
        self.call("unlock", **self.creds)
        with patch.object(locker,"_open",side_effect=AssertionError("full case read")):
            self.assertEqual(previous,[self.call("search",**p) for p in searches])
        self.call("grant",user="Second",password="Temporary analyst",role="analyst")
        self.call("revoke",user="Second")
        self.assertEqual(previous[3],self.call("search",**searches[3]))
        file = self.root/".protected"/"Sample"/"policy.sqlite"
        self.assertNotIn("研究A".encode(),file.read_bytes())
        with closing(sqlite3.connect(file)) as db, db:
            db.execute("UPDATE search_pages SET data=(SELECT data FROM search_pages WHERE page=1) WHERE page=0")
        with self.assertRaisesRegex(ValueError,"SEARCH_INDEX_CHANGED"):
            self.call("search")

    def test_identifier_slot_and_old_snapshot(self):
        file = self.base/"ecar"
        def make(name, offset):
            return dict(hostname="Lab", id=name, timestamp_ms=1773828000000+offset,
                        actorID="x",object="FILE",objectID="doc",action="READ",pid=88)
        file.write_text(json.dumps(make("e",1))+"\n")
        info = self.call("import",kind="ecar",path=file,parquet=False,**self.creds)
        event = self.call("search")["events"][0]
        self.assertEqual(self.call("search",text=event["id"].upper())["events"],[event])
        self.assertEqual(self.call("search",text=event["id"][1:])["events"],[event])
        file.write_text(json.dumps(make("f",2))+"\n")
        self.call("import",kind="ecar",path=file,parquet=False)
        self.assertEqual(self.call("search")["total"],2)
        self.assertEqual(self.call("search",snapshot_id=info["snapshot_id"])["total"],1)
        policy = self.root/".protected"/"Sample"/"policy.sqlite"
        with closing(sqlite3.connect(policy)) as db, db:
            db.execute("DELETE FROM event_slots")
        with self.assertRaisesRegex(ValueError,"SEARCH_INDEX_CHANGED"):
            self.call("search",text=event["id"])

    def test_annotation_and_private_material_survives_reopen(self):
        self.call("import", **self.params, **self.creds)
        rid = self.call("trace",seed="e5")["run_id"]
        settings = dict(run_id=rid, command="save", title="Record", steps=[dict(type="memo",value="Confidential analysis")])
        self.call("journal", **settings)
        self.call("knowledge",title="Notes",text="Confidential analysis")
        self.call("annotate",event_id="e2",vote="anomaly",reason="Synthetic observation")
        for user,role in (("B","analyst"),("C","viewer")):
            self.call("grant",user=user,role=role,password="Synthetic temporary")
        self.call("lock")
        self.call("unlock",user="C",password="Synthetic temporary")
        for task,params in (("journal",settings),("annotate",dict(event_id="e2")),("knowledge",{})):
            with self.assertRaisesRegex(ValueError,"PERMISSION_DENIED"):
                self.call(task,**params)
        self.call("unlock",user="B",password="Synthetic temporary")
        self.assertIsNone(self.call("review",event_id="e2")["own"])
        second = self.call("annotate",event_id="e2",vote="normal",reason="Different interpretation")
        self.assertEqual(second["status"],"unresolved")
        self.assertIsNone(second["label"])
        self.assertEqual(self.call("journal",run_id=rid)["books"][0]["steps"],settings["steps"])
        for p in self.root.rglob("*"):
            if p.is_file():
                self.assertNotIn(b"Confidential analysis",p.read_bytes())


class Investigation(Session):
    def setUp(self):
        super().setUp()
        self.call("import",**self.params)
        self.run_id = self.call("trace",seed="e5")["run_id"]

    def test_evidence_fingerprint_replay_and_clusters(self):
        first = self.call("center",run_id=self.run_id)
        self.assertTrue(first["verified"])
        self.assertEqual(first["sources"][0]["rows"],5)
        seq = next(e["seq"] for e in first["activity"] if e["action"]=="trace")
        replay = self.call("playback",seq=seq)
        self.assertEqual(replay["run_id"],self.run_id)
        self.assertEqual(replay["events"],3)
        self.call("import",case_id="Other",**self.params)
        self.assertTrue(self.call("clusters",run_id=self.run_id,other_case_id="Other")["clusters"])
        self.assertEqual(first["dna"],self.call("center",run_id=self.run_id)["dna"])
        with self.assertRaisesRegex(ValueError,"NOT_PROTECTED"):
            self.call("search",_require_protected=True)

    def test_sensitive_fields(self):
        masked = desk.redact("contact a@sample.org 192.0.2.9 /Users/Analyst/file 2001:db8::1 password=private")
        for value in ("sample.org","192.0.2","Analyst","db8","private"):
            self.assertNotIn(value,masked["text"])
        self.assertGreaterEqual(len(masked["counts"]),5)

    def test_local_retrieval_citations_and_model_disagreement(self):
        ref = self.call("knowledge",title="文件核验",text="文件需要检查来源。")
        ask = dict(run_id=self.run_id,question="继续检查这些文件",history=["op=read"])
        with patch("tracegraph.assistant._local",side_effect=AssertionError("unexpected model")):
            result = self.call("consult",**ask)
        self.assertTrue(result["reused_filter"])
        self.assertEqual(result["documents"][0]["id"],ref["id"])
        self.assertTrue(result["verified"])
        self.assertTrue(set(result["citations"]) <= {"e1","e2","e5"})
        with patch.dict(os.environ,TRACEGRAPH_MODELS="first,second,model-cloud"), \
                patch("tracegraph.assistant._local",side_effect=[("file","latest",None),("network","latest",None)]) as model:
            result = self.call("consult",model=True,**ask)
            self.assertEqual(model.call_count,2)
            self.assertIn("disagree",{p["status"] for p in result["checks"]})
            self.assertEqual(result["checks"][-1]["status"],"unavailable")
        with patch("tracegraph.assistant.answer",return_value={"answer":"text","citations":["phantom"]}):
            with self.assertRaisesRegex(ValueError,"UNSUPPORTED_CITATION"):
                self.call("consult",**ask)

    def test_grounded_model_quote_verbatim_or_discard(self):
        from tracegraph import consult
        docs = [dict(excerpt="A complete passage that can be checked.")]
        with patch("http.client.HTTPConnection") as http:
            mock = http.return_value.getresponse.return_value
            mock.status = 200
            for text, ok in (("A complete passage",True),("A fabricated claim",False)):
                mock.read.return_value = json.dumps(dict(response=json.dumps(dict(index=0,quote=text))))
                actual = consult._extract("local", "What is this?", docs)
                self.assertEqual(actual,(0,text) if ok else None)
            http.assert_called_with("127.0.0.1",11434,timeout=12)

    def test_prefilter_never_skips_present_substrings(self):
        from tracegraph import pages
        values = bytes(range(128))*3
        bits = pages._filter(values)
        from zlib import crc32
        for i in range(128):
            needle = values[i:i+8]
            probes = [crc32(needle[k:k+5]) & pages.MASK for k in range(4)]
            self.assertTrue(any(bits[pos>>3] & (1 << (pos & 7)) for pos in probes))

    def test_steps_run_offline_with_audit(self):
        steps = [dict(type="summary"),dict(type="memo",value="Review"),dict(type="rules"),
                 dict(type="ask",value="files"),dict(type="exclude",value="e2"),dict(type="gaps")]
        params = dict(steps=steps,run_id=self.run_id)
        self.call("journal",command="save",title="Workflow",**params)
        out = self.call("journal",command="run",**params)
        self.assertEqual([o["type"] for o in out["outputs"]],[s["type"] for s in steps])
        self.assertEqual(self.call("journal",command="run",**params)["digest"],out["digest"])
        with self.assertRaisesRegex(ValueError,"INVALID_WORKFLOW"):
            self.call("journal",run_id=self.run_id,command="run",steps=[dict(type="unknown")])
        self.assertTrue(self.call("attest")["verified"])


if __name__=="__main__":
    unittest.main()
