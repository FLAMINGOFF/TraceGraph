"""Isolated operational checks. No external brokers, identities or logs."""
from contextlib import closing
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import secrets
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from tracegraph import service, locker, stream, resilience, team_network, federation, store

SOURCE=Path("fixtures/01_backward/events.jsonl")


class Queue(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.rows=SOURCE.read_bytes().splitlines()

    def test_resume_lateness_atomic_capacity_and_freeze(self):
        folder=self.home/"spool"
        items=[(0,i,v) for i,v in enumerate(self.rows[::-1])]
        with closing(stream.Window(folder,"source","Lab","replay",capacity=4,late_us=0)) as q:
            with self.assertRaisesRegex(ValueError,"BACKPRESSURE"):
                q.push(items)
            self.assertEqual(q.status()["pending"],0)
            self.assertTrue(q.push(items[:4])["paused"])
        with closing(stream.Window(folder,"source","Lab","replay",late_us=0)) as q:
            status=q.push(items)
            self.assertEqual((status["added"],status["duplicates"]),(1,4))
            self.assertGreater(status["late"],0)
            self.assertEqual(status["candidate_links"],1)
            with self.assertRaisesRegex(ValueError,"STREAM_CONFLICT"):
                q.push([(0,1,b'{}')])
            self.assertEqual(q.publish(self.home/"root")["published"],5)
            self.assertEqual(q.push(items)["added"],0)
            self.assertEqual(q.publish(self.home/"root")["published"],0)
            self.assertEqual(service.dispatch(self.home/"root","search",dict(case_id="Lab"))["total"],5)
        with self.assertRaisesRegex(ValueError,"STREAM_PROFILE_CHANGED"):
            stream.Window(folder,"other","Lab","replay")

    def test_plugin_sdk(self):
        spec=dict(name="Example",time_format="s",fields=dict(host="host",action="auth.action",time="date"))
        result=next(stream.preview(spec,[dict(host="A",auth=dict(action="login"),date=10)]))
        self.assertEqual(result["action"],"login")
        with self.assertRaises(ValueError):
            next(stream.preview(dict(spec,script="not allowed"),[{}]))

    def test_consumer_ack_after_staging(self):
        with closing(stream.Window(self.home/"topic","topic","Lab","replay",capacity=1)) as q:
            from unittest.mock import Mock
            item,client=Mock(),Mock()
            item.topic.return_value="topic"
            item.error.return_value=None
            item.value.return_value=self.rows[0]
            item.offset.return_value=11
            item.partition.return_value=2
            client.consume.return_value=[item]
            factory=Mock(return_value=client)
            def ack(**kwargs):
                self.assertEqual(q.status()["pending"],1)
                return []
            client.commit.side_effect=ack
            settings={"bootstrap.servers":"example.invalid","group.id":"Example","ssl.ca.location":"ca.pem"}
            self.assertTrue(stream.consume(q,settings,1,factory=factory)["paused"])
            self.assertFalse(factory.call_args.args[0]["enable.auto.commit"])
            client.commit.assert_called_once()
            client.close.assert_called_once()
            with self.assertRaises(ValueError):
                stream.consume(q,{**settings,"security.protocol":"plaintext"},1,factory=factory)


@unittest.skipUnless(importlib.util.find_spec("nacl"),"needs PyNaCl")
class Secure(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root=self.home/"store"
        self.owner=dict(user="Owner",password=secrets.token_urlsafe(26))
        self.other=dict(user="Approver",password=secrets.token_urlsafe(26))
        self.call("import",kind="replay",path=SOURCE,parquet=False,**self.owner)
        self.folder=self.root/".protected"/"Lab"

    def call(self,method,**kw):
        return service.dispatch(self.root,method,{"case_id":"Lab",**kw})

    def test_journal_replays_once_and_survives_rotation(self):
        before=self.call("audit")["entries"]
        archive=next(self.folder.glob("*.tgcase"))
        with patch.object(locker,"_open",side_effect=AssertionError("archive expanded")):
            self.call("lock")
            self.call("unlock",**self.owner)
        self.assertTrue(archive.is_file())
        first=self.call("audit")
        self.assertEqual(first,self.call("audit"))
        self.assertEqual([e["action"] for e in first["entries"][:2]],["unlock","lock"])
        self.assertEqual(len(first["entries"]),len(before)+2)
        self.call("grant",role="admin",**self.other)
        self.call("revoke",user=self.other["user"])
        self.assertEqual(first["entries"],self.call("audit")["entries"][2:])
        self.assertTrue(self.call("audit")["verified"])

    def test_unlock_checks_archive_before_open(self):
        archive=next(self.folder.glob("*.tgcase"))
        self.call("lock")
        with archive.open("ab") as f:
            f.write(b"corrupt")
        with self.assertRaisesRegex(ValueError,"PROTECTED_CASE_CHANGED"):
            self.call("unlock",**self.owner)

    def test_gate_single_use_and_independence(self):
        self.call("grant",role="admin",**self.other)
        self.call("gate",required=True)
        run=self.call("trace",seed="e5")["run_id"]
        with self.assertRaisesRegex(ValueError,"PERMISSION_DENIED"):
            self.call("request",assignee="Owner",purpose="export",run_id=run)
        key=self.call("request",assignee="Approver",purpose="export",run_id=run)["task"]
        with self.assertRaisesRegex(ValueError,"PERMISSION_DENIED"):
            self.call("decision",task=key,decision="approve")
        opts=dict(run_id=run,task=key,path=self.home)
        with self.assertRaisesRegex(ValueError,"PERMISSION_DENIED"):
            self.call("export",**opts)
        self.call("unlock",**self.other)
        self.assertEqual(self.call("decision",task=key,decision="approve")["status"],"approved")
        self.call("unlock",**self.owner)
        self.assertTrue(self.call("export",**opts)["folder"])
        self.assertEqual(self.call("tasks")["items"][0]["status"],"used")
        with self.assertRaisesRegex(ValueError,"PERMISSION_DENIED"):
            self.call("export",**opts)

    def test_immutable_backup_drill_and_fallback(self):
        targets=[self.home/"first",self.home/"second"]
        for d in targets:
            d.mkdir()
        self.call("note",text="Preserve this")
        self.call("lock")
        receipt=resilience.checkpoint(self.root,"Lab",targets)["receipt"]
        self.assertEqual(resilience.checkpoint(self.root,"Lab",targets)["receipt"],receipt)
        new=self.home/"new"
        self.assertTrue(resilience.recover(new,"Lab",targets,receipt,"Owner",self.owner["password"])["verified"])
        self.assertFalse(new.exists())
        next((targets[0]/receipt).glob("*.tgcase")).write_bytes(b"broken")
        res=resilience.recover(new,"Lab",targets,receipt,"Owner",self.owner["password"],publish=True)
        self.assertEqual(res["source"],1)
        self.root=new
        self.call("unlock",**self.owner)
        self.assertEqual(self.call("notes")["notes"][0]["text"],"Preserve this")
        with self.assertRaises(ValueError):
            resilience.recover(new,"Lab",targets,receipt,"Owner",self.owner["password"],publish=True)


class Policy(unittest.TestCase):
    def test_tenant_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp)
            entry=dict(user="A",case_id="Same",sha256="a"*64,methods=["notes"],tenant="red",until=2**31)
            p=home/"policy"
            for tenant in ("red","blue"):
                (home/"tenants"/tenant).mkdir(parents=True)
            self.assertNotEqual(federation.tenant_root(home,"red"),federation.tenant_root(home,"blue"))
            p.write_text(json.dumps(dict(version=2,members=[entry])))
            self.assertEqual(team_network.policy(p)["a"*64]["methods"],["notes"])
            for bad in (dict(tenant=".."),dict(tenant="Red"),dict(methods=["export"]),dict(until=True)):
                p.write_text(json.dumps(dict(version=2,members=[{**entry,**bad}])))
                with self.assertRaises(ValueError):
                    team_network.policy(p)

    @unittest.skipUnless(importlib.util.find_spec("jwt") and importlib.util.find_spec("cryptography"),"ops extra")
    def test_bound_identity(self):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
        private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        with tempfile.TemporaryDirectory() as d:
            pub=Path(d)/"key.pem"
            pub.write_bytes(private.public_key().public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo))
            cfg=dict(key=str(pub),issuer="https://id.example.invalid",audience="TraceGraph",subject="Reviewer")
            now=int(time.time())
            pin=secrets.token_bytes(32)
            data=dict(iss=cfg["issuer"],aud=cfg["audience"],iat=now,nbf=now,exp=now+90,
                      sub="Reviewer",amr=["mfa"],cnf={"x5t#S256":jwt.utils.base64url_encode(pin).decode()})
            def issue(**changes):
                return jwt.encode({**data,**changes},private,algorithm="RS256")
            self.assertEqual(federation.token_expiry(issue(),cfg,pin.hex()),now+90)
            for token in (issue(sub="Another"),issue(amr=[]),issue(exp=now-1),issue(aud="Other"),issue(cnf={})):
                with self.assertRaises(ValueError):
                    federation.token_expiry(token,cfg,pin.hex())
