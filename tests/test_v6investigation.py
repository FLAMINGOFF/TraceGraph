"""Synthetic metadata only. No external system or model needed."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sqlite3
import ssl
import struct
import tempfile
import unittest
from unittest.mock import patch, Mock

from tracegraph import analytics_sigma, artifacts as ar, service, gateway, gateway_ui, retention, soc


class Lab(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root=self.folder/"cases"

    def demo(self):
        data=service.dispatch(self.root,"demo",{})
        self.case=data["case_id"]
        self.trace=service.dispatch(self.root,"trace",dict(case_id=self.case,seed=data["seed"],max_hops=7))
        self.args=dict(case_id=self.case,run_id=self.trace["run_id"])

    def review(self,section="reliability",**kw):
        return service.dispatch(self.root,"insight",dict(**self.args,section=section,**kw))[section]

    def test_shared_source(self):
        self.demo()
        a=self.review(loss=0,prior=1)
        self.assertEqual(a,self.review(loss=0,prior=1))
        self.assertEqual((a["sources"],a["families"]),(2,1))
        self.assertTrue(a["defined"])
        self.assertEqual((a["robust"],a["strict"]),(1,0))
        self.assertEqual(a["critical"][0]["impact"],1)
        self.assertEqual(self.review(loss=1,prior=1)["robust"],0)
        self.assertEqual(self.review(loss=0,prior=0)["robust"],0)
        self.assertAlmostEqual(self.review(loss=.25,prior=1,samples=4096)["robust"],.75,delta=.04)
        for vals in ({"samples":True},{"prior":-1},{"loss":1.2},{"samples":4097}):
            with self.assertRaises(ValueError):
                self.review(**vals)

    def test_query_bound_retrieval(self):
        self.demo()
        result=self.review("panel",question="network")
        doc=result["retrieval"]
        self.assertTrue(doc["hits"] and doc["segments"])
        self.assertTrue(all(item["verified"] for item in doc["hits"]))
        self.assertFalse(doc["providers"])
        keys={r["id"] for r in self.trace["events"]}
        self.assertTrue({hit["ref"] for hit in doc["hits"]}<=keys)
        with patch.dict(os.environ,TRACEGRAPH_AGENT_MODELS="openai:one,glm:two"), \
             patch("tracegraph.insight_agent._compatible",return_value=("network","latest",35)) as call:
            row=self.review("panel",question="network confidential",model=True,masked=False)
            self.assertEqual(len(row["retrieval"]["providers"]),2)
            self.assertTrue(all("confidential" not in c.args[0] for c in call.call_args_list))
            self.assertEqual(row["priority"],"latest")

    def test_grouping_and_sla(self):
        alerts=[dict(id=i,event_ids=ids,count=len(ids),confidence=82,status="open",techniques=["T1001"])
                for i,ids in (("a",["1"]),("b",["1","2"]),("c",["2"]),("d",["3"]))]
        alerts[-1]["status"]="closed"
        states={v["id"]:soc.new_item(v["confidence"],50) for v in alerts}
        states["d"].update(assigned=60,closed=300)
        out=soc.summarize(alerts,states,1000)
        self.assertEqual((out["groups"],out["overdue"]),(2,3))
        self.assertEqual((out["mtta_s"],out["mttr_s"]),(10,250))
        self.assertEqual(out["cases"][0]["alerts"],["a","b","c"])

    @unittest.skipUnless(find_spec("yaml"),"optional YAML")
    def test_rules(self):
        rule=json.dumps(analytics_sigma.BUILTINS[0])
        row=dict.fromkeys(analytics_sigma.COLUMNS,"x")
        row.update(kind="ecar",op="send",id="1")
        data=[dict(row=row,expected=True),dict(row=dict(row,op="read"),expected=False)]
        check=soc.rule_version(self.folder,rule,data)
        self.assertTrue(check["passed"])
        self.assertEqual(soc.rule_version(self.folder,rule,data),check)
        data[0]["expected"]=False
        self.assertEqual(soc.rule_version(self.folder,rule,data)["counts"]["fp"],1)
        (self.folder/(check["version"]+".yaml")).write_text("replaced")
        with self.assertRaises(ValueError):
            soc.rule_version(self.folder,rule,data)

    def test_ticket(self):
        request=Mock()
        request.getresponse.return_value.status=201
        request.getresponse.return_value.read.return_value=b"{}"
        aid="f"*32
        payload=dict(fields=dict(summary="TraceGraph review "+aid,issuetype=dict(name="Task")))
        config=dict(host="local.invalid",project="SOC",target="jira")
        soc.send(config,"jira",aid,payload,client=request)
        self.assertEqual(request.request.call_args.args[1],"/rest/api/3/issue")
        self.assertNotIn("project",payload["fields"])
        with self.assertRaises(ValueError):
            soc.send(config,"jira",aid,dict(payload,untrusted="x"),client=request)
        self.assertEqual(request.request.call_count,1)

    @unittest.skipUnless(find_spec("nacl"),"optional signing")
    def test_legal_hold(self):
        from tracegraph import privacy
        self.folder.chmod(0o700)
        owner,wrong=self.folder/"first",self.folder/"second"
        public=privacy.keygen(owner,"owner")["public"]
        privacy.keygen(wrong,"owner")
        src=self.folder/"record.jsonl"
        src.write_text(json.dumps(dict(id="r",t=1,host="x",actor="p",object="o",op="replace"))+"\n")
        ref=dict(case_id="Lab")
        info=service.dispatch(self.root,"import",dict(ref,kind="replay",path=src,parquet=False))
        args=dict(ref,confirm="Lab",snapshot_id=info["snapshot_id"])
        def command(action,**opts):
            return retention.change(self.root,"Lab",action,**opts)
        held=command("hold",key=owner,previous=retention.EMPTY)
        self.assertEqual(held,command("status",owner=public))
        for key,prev in ((wrong,held["head"]),(owner,retention.EMPTY)):
            with self.assertRaises(ValueError):
                command("release",key=key,previous=prev)
        with self.assertRaisesRegex(ValueError,"CASE_ON_HOLD"):
            service.dispatch(self.root,"remove",args)
        command("release",key=owner,previous=held["head"])
        self.assertTrue(service.dispatch(self.root,"remove",args)["ok"])

    def test_lock_receipt(self):
        client=Mock()
        head="e"*64
        until=datetime.now(timezone.utc)+timedelta(days=30)
        client.put_object.return_value=dict(VersionId="v")
        def check(**options):
            return dict(ObjectLockMode="COMPLIANCE",ObjectLockRetainUntilDate=until,ContentLength=32,
                        ChecksumSHA256=client.put_object.call_args.kwargs["ChecksumSHA256"])
        client.head_object.side_effect=check
        reply=retention.lock_receipt(client,"test",head,until)
        self.assertEqual(reply["version"],"v")
        self.assertEqual(client.put_object.call_args.kwargs["Body"],bytes.fromhex(head))
        client.head_object.side_effect=lambda **kw:dict(check(),ObjectLockMode="GOVERNANCE")
        with self.assertRaises(ValueError):
            retention.lock_receipt(client,"test",head,until)

    def test_console(self):
        body,csp=gateway_ui.page()
        self.assertNotEqual(csp,gateway_ui.page()[1])
        self.assertNotIn(b"localStorage",body)
        self.assertNotIn(b"innerHTML",body)
        self.assertIn("frame-ancestors 'none'",csp)
        with gateway.Gateway(("127.0.0.1",0),self.folder,self.folder,None,rpm=1) as server:
            self.assertTrue(server.admit("tenant"))
            self.assertFalse(server.admit("tenant"))
            self.assertTrue(server.admit("other"))

    def test_safe_standby(self):
        with patch("tracegraph.team_network.tls"):
            sdk=gateway.SDK("one",1,None,None,None,standby=("two",2))
        with patch.object(sdk,"_request",side_effect=[ConnectionError(),{"result":1}]):
            self.assertEqual(sdk.call("search","synthetic"),1)
        for op,params,exc in [("note",{},ConnectionError),("search",dict(nonce="test"),TimeoutError),
                              ("search",{},ssl.SSLError),("trace",{},ConnectionError)]:
            with patch.object(sdk,"_request",side_effect=exc()) as request, self.assertRaises(exc):
                sdk.call(op,"synthetic",**params)
            self.assertEqual(request.call_count,1)


class Export(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source=self.folder/"input"
        self.ticks=(ar.WINDOWS+11)*10

    def convert(self,kind,data=None):
        if data is not None:
            self.source.write_bytes(data)
        result=ar.convert(self.source,kind,"asset","scope",offset_us=-1)
        self.assertNotIn("PRIVATE",json.dumps(result))
        self.assertEqual(result[0]["time"],10)
        return result

    def test_browser(self):
        for kind,cols in (("chromium",("visits","urls","url","visit_time",ar.WINDOWS+11)),
                          ("firefox",("moz_historyvisits","moz_places","place_id","visit_date",11))):
            a,b,c,d,t=cols
            self.source=self.folder/kind
            with closing(sqlite3.connect(self.source)) as conn:
                conn.executescript(f"""CREATE TABLE {a}(id,{c},{d});CREATE TABLE {b}(id,url);
                INSERT INTO {a} VALUES(1,2,{t});INSERT INTO {b} VALUES(2,'PRIVATE');""")
            before=self.source.read_bytes()
            self.convert(kind)
            self.assertEqual(before,self.source.read_bytes())

    def test_prefetch(self):
        data=bytearray(296)
        struct.pack_into("<I4sII",data,0,30,b"SCCA",0,len(data))
        data[16:30]="PRIVATE".encode("utf-16le")
        for fmt,where,value in [("I",84,296),("Q",128,self.ticks),("I",200,25)]:
            struct.pack_into("<"+fmt,data,where,value)
        self.assertEqual(self.convert("prefetch",data)[0]["attributes"]["run_count"],25)
        with self.assertRaises(ValueError):
            self.convert("prefetch",data[:-1])

    def test_ntfs(self):
        data=bytearray(1024)
        struct.pack_into("<4sHH",data,0,b"FILE",48,3)
        struct.pack_into("<HHHHII",data,16,9,1,56,1,120,1024)
        struct.pack_into("<II",data,56,0x10,56)
        struct.pack_into("<IH",data,72,32,24)
        struct.pack_into("<Q",data,80,self.ticks)
        struct.pack_into("<I",data,112,0xffffffff)
        for k in (48,510,1022):
            data[k]=7
        record=self.convert("mft",data)[0]
        data[-1]=4
        with self.assertRaises(ValueError):
            self.convert("mft",data)
        for major,width in ((2,8),(3,16)):
            pos=8+2*width
            buf=bytearray(pos+56)
            struct.pack_into("<IHHQ",buf,0,len(buf),major,0,9<<48)
            struct.pack_into("<Q",buf,pos+8,self.ticks)
            struct.pack_into("<HH",buf,pos+32,14,pos+36)
            buf[pos+36:pos+50]="PRIVATE".encode("utf-16le")
            ev=self.convert("usn",buf)[0]
            if major==2:
                self.assertEqual(ev["resource"],record["resource"])

    def test_exports(self):
        t="1970-01-01T00:00:00.000011Z"
        for kind in ("amcache","shimcache"):
            self.convert(kind,f"Path,LastModifiedUTC\nPRIVATE,{t}\n".encode())
        self.convert("journal",b'{"__REALTIME_TIMESTAMP":"11","_BOOT_ID":"a","_SYSTEMD_UNIT":"PRIVATE"}')
        row=dict(CreateTime=t,PID=10,ImageFileName="PRIVATE")
        rows=self.convert("volatility",json.dumps([dict(row,__children=[dict(row,PID=12)])]).encode())
        self.assertEqual(len(rows),2)
