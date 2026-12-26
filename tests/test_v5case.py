"""Local tests. Only synthesized artifacts and mocked model responses."""
from __future__ import annotations

import binascii
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tracegraph import forensics, insight_machine, insight_plan, service, store


def record(n, t, op="replace", **fields):
    return dict(id=f"r{n}", t=t, host="system-X", actor="worker", object="shop", op=op, **fields)


class Sample(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home/"cases"
        self.case = "Lab"

    def call(self, method, **params):
        return service.dispatch(self.root, method, dict(case_id=self.case, **params))

    def put(self, items, kind="replay", **params):
        source = self.home/"data.jsonl"
        source.write_bytes(b"".join(json.dumps(row).encode()+b"\n" for row in items))
        return self.call("import", path=source, kind=kind, parquet=False, **params)

    def choose(self, seed=None, **params):
        if not seed:
            seed = self.call("search")["events"][0]["id"]
        self.run = self.call("trace", seed=seed, **params)
        self.ref = dict(snapshot_id=self.run["snapshot_id"], run_id=self.run["run_id"])

    def demo(self):
        info = service.dispatch(self.root, "demo", {})
        self.case = info["case_id"]
        self.choose(info["seed"], max_hops=7)

    def inspect(self, section, **params):
        return self.call("insight", **self.ref, section=section, **params)[section]


class Planning(Sample):
    def test_joint_entropy_and_exact_cover(self):
        weights = (.5,.5)
        self.assertAlmostEqual(insight_plan.gain(weights, [(1.,0.)]),1.)
        self.assertAlmostEqual(insight_plan.gain(weights, [(1.,0.),(1.,0.)]),1.)
        self.assertAlmostEqual(insight_plan.gain(weights, [(.3,.3)]),0.)
        choices = dict(a=({"x"}, (.95,.04)), b=({"y"}, (.75,.2)),
                       c=({"x","y"}, (.5,.5)), d=({"x","y"}, (.8,.25)))
        score, selection = insight_plan.minimum({"x","y"}, choices, weights, lambda:False)
        self.assertEqual(selection,("d",))
        self.assertGreater(score,0)
        with self.assertRaisesRegex(ValueError,"CANCELLED"):
            insight_plan.minimum({"x"}, choices, weights, lambda:True)

    def test_witness_minimum_and_replay(self):
        self.demo()
        answer = self.inspect("plan")
        self.assertEqual(answer, self.inspect("plan"))
        self.assertTrue(answer["optimal"])
        self.assertEqual(len(answer["selected"]),2)
        self.assertIn("source", answer["selected"])
        self.assertGreater(answer["candidates"],0)
        self.assertAlmostEqual(sum(item["weight"] for item in answer["hypotheses"]),1.,places=5)
        self.assertLessEqual(answer["joint_gain"], answer["entropy"])
        path = answer["witness"]
        self.assertTrue(all(any(a==y and b==x for a,b,_ in self.run["links"]) for x,y in zip(path,path[1:])))
        self.assertEqual(self.call("rerun", **self.ref)["links"],self.run["links"])

    def test_missing_version_triggers_evidence_request(self):
        self.put([record(1,1,"read")])
        self.choose("r1")
        result = self.inspect("plan",language="en")
        self.assertTrue(any("version" in v["covers"] for v in result["checks"]))
        self.assertEqual(result["witness"],["r1"])
        self.assertNotEqual(self.inspect("plan", prior=.2)["hypotheses"],result["hypotheses"])
        with self.assertRaisesRegex(ValueError,"INVALID_RANGE"):
            self.inspect("plan",prior=True)


class Playback(Sample):
    def test_coherent_host_alias_file_versions_and_time_window(self):
        self.demo()
        playback = self.inspect("machine")
        self.assertNotIn("stock.csv",json.dumps(playback))
        self.assertEqual(playback["events"],11)
        self.assertEqual(playback["frames"][-1]["events"],11)
        self.assertEqual(len(playback["frames"]),11)
        current = next(r for r in playback["tracks"] if r["kind"]=="file" and "v2" in r["after"])
        self.assertIn("v1",current["before"])
        first = self.inspect("machine",at=playback["frames"][0]["t"])
        early = next(r for r in first["tracks"] if r["id"]==current["id"])
        self.assertEqual((early["host"],early["label"]),(current["host"],current["label"]))
        self.assertEqual(early["total"],1)
        self.assertNotIn("v2", early["after"])
        self.assertEqual(self.inspect("machine",at=early["changes"][0]["t"]-1)["tracks"],[])
        with self.assertRaisesRegex(ValueError,"INVALID_RANGE"):
            self.inspect("machine",compare_at=33,at=22)

    def test_minimum_interval(self):
        first = -(2**63)
        item = (dict(lo=first, hi=first, id="one"), "replaced", False)
        status, unknown, changes = insight_machine._track([item], "file", first, False, first-1)
        self.assertEqual(status, "Replacement · v1")
        self.assertFalse(unknown)
        self.assertEqual(changes[0]["t"], first)

    def test_unknown_overlap_conflicts_and_scope(self):
        self.put([record(1,1), record(2,2,"read"), record(3,4,uncertainty_us=1_000_000),
                  record(4,6), record(4,7), record(5,9,"read")])
        self.choose("r1")
        at=self.inspect("machine",at=3_500_000,language="en")
        self.assertEqual(at["boundary"],1)
        self.assertNotIn("r3",json.dumps(at))
        self.assertTrue(all(t["uncertain"] for t in at["tracks"]))
        final=self.inspect("machine")
        file, = [v for v in final["tracks"] if v["kind"]=="file"]
        self.assertTrue(file["uncertain"])
        self.choose("r5",start=8_000_000)
        self.assertEqual(self.inspect("machine")["events"],1)

    def test_permission_records_show_observation_only(self):
        def row(seq, code):
            return dict(System=dict(Channel="Security",Computer="Host",EventID=code,EventRecordID=seq,
                                    TimeCreated=f"2026-01-01T00:00:0{seq}Z",Provider="Microsoft-Windows-Security-Auditing"),
                        EventData=dict(SubjectUserSid="S-1-5-21-7-8-9-41",TargetSid="S-1-5-21-7-8-9-42"))
        self.put([row(1,4728),row(2,4729)],kind="ad")
        self.choose()
        data=self.inspect("machine",language="en")
        members=[k for k in data["tracks"] if k["kind"]=="permission"]
        self.assertEqual(len(members),1)
        self.assertTrue(members[0]["uncertain"])
        self.assertEqual(members[0]["total"],2)
        self.assertEqual(members[0]["before"],"Group addition logged")
        self.assertEqual(members[0]["after"],"Group removal logged")
        self.assertNotIn("S-1-5-21",json.dumps(data))

    def test_lifecycle_registry_and_frame_cap(self):
        def project(i, obj, action, actor, target):
            return dict(hostname="machine",id=str(i),timestamp_ms=1000*i,
                        actorID=actor,objectID=target,object=obj,action=action)
        self.put([project(1,"PROCESS","CREATE","maker","child"),
                  project(2,"REGISTRY","WRITE","child","private-value"),
                  project(3,"PROCESS","EXIT","maker","child")],kind="ecar")
        self.choose()
        with patch.object(insight_machine, "FRAMES", 2):
            out = self.inspect("machine",language="en")
        self.assertEqual([v["t"] for v in out["frames"]],[1_000_000,3_000_000])
        self.assertTrue(out["limited"])
        self.assertNotIn("private-value",json.dumps(out))
        self.assertIn("registry", {v["kind"] for v in out["tracks"]})
        self.assertTrue(any(v["before"]=="Created" and v["after"]=="Exited" for v in out["tracks"]))


class Roles(Sample):
    def test_consensus_scoping_and_privacy(self):
        self.demo()
        with patch.dict(os.environ,TRACEGRAPH_AGENT_MODELS="glm:g,deepseek:d,mlx:m"), \
                patch("http.client.HTTPConnection") as http:
            response = http.return_value.getresponse.return_value
            response.status = 200
            data = dict(topic="timeline",priority="latest")
            response.read.return_value = json.dumps({"choices":[{"message":{"content":json.dumps(data)}}]}).encode()
            out=self.inspect("panel",question="timeline host=OPS-02",model=True,masked=False,
                             draft="alice@example.invalid [missing] proves transfer")
            self.assertEqual(len(out["agents"]),9)
            self.assertEqual(len({a["role"] for a in out["agents"]}),9)
            self.assertEqual(out["priority"],"latest")
            self.assertEqual(http.call_count,3)
            self.assertEqual({args.args[0] for args in http.call_args_list},{"127.0.0.1"})
            body=str(http.return_value.request.call_args_list)
            for value in ("OPS-02","stock.csv","alice@example.invalid","host="):
                self.assertNotIn(value,body)
            self.assertNotIn("alice@example.invalid",json.dumps(out))
            self.assertGreater(out["verified"],0)
            self.assertIn("unknown",{v["code"] for v in out["review"]})
            allowed={r["id"] for r in self.run["events"] if r["host"]=="OPS-02"}
            self.assertTrue(all(set(a["refs"])<=allowed for a in out["agents"]))

    def test_no_tool_execution_or_free_model_text(self):
        self.demo()
        with patch.dict(os.environ,TRACEGRAPH_AGENT_MODELS="mlx:m"), patch("http.client.HTTPConnection") as http:
            response=http.return_value.getresponse.return_value
            response.status=200
            response.read.return_value=b'{"choices":[{"message":{"content":"{\\"action\\":\\"UNEXPECTED\\"}"}}]}'
            closed=self.inspect("panel",question="host=absent")
            self.assertEqual(closed["verified"],0)
            self.assertFalse(http.called)
            with self.assertRaisesRegex(ValueError,"INVALID_MODEL"):
                self.inspect("panel",model=True)
            reply=self.inspect("panel",masked=False,model=True)
            self.assertNotIn("UNEXPECTED",json.dumps(reply))
            self.assertEqual(reply["checks"][-1]["status"],"unavailable")
            self.assertEqual(reply["priority"],"chronological")

    def test_priorities_must_agree_and_context_budget_is_enforced(self):
        self.demo()
        with patch.dict(os.environ,TRACEGRAPH_AGENT_MODELS="mlx:one,glm:two"), patch(
                "tracegraph.insight_agent._compatible") as model:
            with patch.dict(os.environ,TRACEGRAPH_AGENT_BYTES="10"):
                local=self.inspect("panel",masked=False,model=True)
                self.assertEqual(local["checks"][-1]["status"],"unavailable")
                self.assertFalse(model.called)
            model.side_effect=[("timeline","latest",None),("timeline","flagged",None)]
            result=self.inspect("panel",question="timeline",masked=False,model=True)
            self.assertEqual(result["priority"],"chronological")
            checks={item["role"]:item["status"] for item in result["agents"]}
            self.assertEqual(checks["critic"],"review")

    def test_source_verification_and_query_pinning(self):
        self.put([record(1,1),record(2,2)])
        self.choose("r2")
        data=self.inspect("panel")
        self.put([record(3,3)])
        self.assertEqual(self.inspect("panel")["audit"],data["audit"])
        sid=self.ref["snapshot_id"]
        digest=store.manifest(self.root,self.case,sid)["sources"][0]["sha256"]
        store._source_path(store._case(self.root,self.case),digest).write_bytes(b"replaced")
        with self.assertRaisesRegex(ValueError,"SNAPSHOT_CHANGED"):
            self.inspect("panel")


class Metadata(Sample):
    def test_disk_and_vm_image_diff(self):
        image=bytearray(32*512)
        image[510:512]=b"\x55\xaa"
        image[450]=7
        struct.pack_into("<II",image,454,1,31)
        first=self.home/"first.dd"
        second=self.home/"second.dd"
        first.write_bytes(image)
        image[5800]=1
        image[-1]=2
        second.write_bytes(image)
        out=forensics.inspect("vm",second,first,block=4096)
        self.assertEqual(out["sha256"],sha256(image).hexdigest())
        self.assertEqual(out["different_blocks"],2)
        self.assertEqual(out["image"]["layout"],"MBR")
        self.assertEqual(out["changes"][0]["start_byte"],4096)
        self.assertEqual([c["start_byte"] for c in out["changes"]],[4096,12288])
        image[10000]=1
        second.write_bytes(image)
        contiguous=forensics.inspect("vm",second,first,block=4096)["changes"]
        self.assertEqual(len(contiguous),1)
        self.assertEqual(contiguous[0]["blocks"],3)
        self.assertEqual(second.read_bytes(),image)
        with self.assertRaises(ValueError):
            forensics.inspect("vm",first)
        with self.assertRaises(ValueError):
            forensics.inspect("disk",self.home)

    def test_primary_gpt_and_bad_crc(self):
        image=bytearray(128*512)
        image[510:512]=b"\x55\xaa"
        image[450]=0xee
        image[512:520]=b"EFI PART"
        struct.pack_into("<I",image,524,92)
        struct.pack_into("<Q",image,536,1)
        struct.pack_into("<QQ",image,552,34,91)
        struct.pack_into("<QII",image,584,2,128,128)
        image[1024]=1
        struct.pack_into("<QQ",image,1056,34,82)
        struct.pack_into("<I",image,600,binascii.crc32(image[1024:34*512]))
        struct.pack_into("<I",image,528,binascii.crc32(image[512:604]))
        path=self.home/"image.dd"
        path.write_bytes(image)
        self.assertEqual(forensics.inspect("disk",path)["image"]["entries"][0]["sectors"],49)
        for pos in (550,1054):
            broken=image.copy()
            broken[pos]=1
            path.write_bytes(broken)
            with self.assertRaises(ValueError):
                forensics.inspect("disk",path)

    @staticmethod
    def hive(ticks):
        hive=bytearray(8192)
        hive[:4]=b"regf"
        struct.pack_into("<II",hive,20,1,5)
        struct.pack_into("<II",hive,36,32,4096)
        hive[4096:4100]=b"hbin"
        struct.pack_into("<I",hive,4104,4096)
        def nk(at,name,parent,count):
            pos=4096+at
            struct.pack_into("<i",hive,pos,-96)
            struct.pack_into("<2sHQ",hive,pos+4,b"nk",32,ticks if parent else 0)
            struct.pack_into("<II",hive,pos+20,parent,count)
            struct.pack_into("<I",hive,pos+32,128)
            struct.pack_into("<H",hive,pos+76,len(name))
            hive[pos+80:pos+80+len(name)]=name
        nk(32,b"Root",0,1)
        struct.pack_into("<i2sHI",hive,4096+128,-16,b"li",1,144)
        nk(144,b"Private-key",32,0)
        struct.pack_into("<i",hive,4096+240,4096-240)
        return hive

    def test_hive_bounds_differences_and_no_key_names(self):
        old=self.home/"old.regf"
        new=self.home/"new.regf"
        old.write_bytes(self.hive(3))
        new.write_bytes(self.hive(4))
        out=forensics.inspect("hive",new,old)
        self.assertEqual(out["records"],2)
        self.assertEqual(out["total_changes"],1)
        self.assertEqual(out["changes"][0]["after"]["last_write_100ns"],4)
        self.assertNotIn("Private-key",json.dumps(out))
        bad=self.hive(44)
        struct.pack_into("<I",bad,4096+128+8,32)
        new.write_bytes(bad)
        with self.assertRaises(ValueError):
            forensics.inspect("hive",new)

    def test_memory_pid_reuse_mapping_and_history_projection(self):
        def process(hour):
            return dict(PID=40,ImageFileName="private-example",CreateTime=f"2026-01-02T{hour:02d}:00:00Z")
        earlier=self.home/"old.json"
        later=self.home/"new.json"
        earlier.write_text(json.dumps([process(1)]))
        later.write_text(json.dumps([process(3)]))
        out=forensics.inspect("memory",later,earlier)
        self.assertNotIn("private-example",json.dumps(out))
        self.assertEqual(out["total_changes"],2)
        observations=list(forensics.observations(out,"host","guest-1",99))
        self.put(observations,kind="plugin",plugin=forensics.MAP)
        self.choose()
        data=self.inspect("machine")
        self.assertEqual(data["events"],3)
        self.assertEqual({v["kind"] for v in data["tracks"]},{"memory"})
        later.write_text(json.dumps([dict(PID=40,ImageFileName="test")]))
        with self.assertRaises(ValueError):
            forensics.inspect("memory",later)

    def test_rebuild_only_explicit_revisions_with_verified_results(self):
        source=self.home/"history.json"
        recovery=self.home/"v2.bin"
        rows=[dict(offset=0,remove=0,insert_b64="YWJj",sha256=sha256(b"abc").hexdigest()),
              dict(offset=1,remove=1,insert_b64="WA==",sha256=sha256(b"aXc").hexdigest())]
        source.write_text(json.dumps(rows))
        first=forensics.rebuild(source,1)
        self.assertEqual(first["content_sha256"],rows[0]["sha256"])
        rebuilt=forensics.rebuild(source,2,recovery)
        self.assertEqual(rebuilt["content_sha256"],rows[1]["sha256"])
        self.assertEqual(recovery.read_bytes(),b"aXc")
        with self.assertRaises(ValueError):
            forensics.rebuild(source,1,recovery)
        rows[1]["sha256"]=rows[0]["sha256"]
        source.write_text(json.dumps(rows))
        bad=self.home/"bad.bin"
        with self.assertRaises(ValueError):
            forensics.rebuild(source,1,bad)
        self.assertFalse(bad.exists())

    def test_invalid_cli_inputs_do_not_echo(self):
        source=self.home/"inventory.json"
        source.write_bytes(b'not an inventory')
        result=subprocess.run([sys.executable,"-m","tracegraph.forensics","memory",str(source)],
                              capture_output=True,text=True)
        self.assertEqual(result.returncode,1)
        self.assertFalse(result.stdout)
        self.assertEqual(result.stderr.strip(),"INVALID_FORENSIC_INPUT")
