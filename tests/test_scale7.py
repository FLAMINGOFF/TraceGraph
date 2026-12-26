import json
from io import StringIO
from unittest.mock import patch
from contextlib import closing
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest

from tracegraph import graph, store, stream, tiers7
from tools import sustain7, view7, rehearse7
from tools.gpu import frontier


def event(n,t=None,host="A",op="read",spread=0):
    return dict(id=f"e{n}",t=n if t is None else t,op=op,host=host,actor="P",
                object="F",uncertainty_us=spread)


class Scale7(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root=self.home/"cases"
        self.views=self.home/"views"
        self.serial=0

    def add(self,*rows):
        self.serial+=1
        f=self.home/f"events{self.serial}"
        f.write_text("".join(json.dumps(r)+"\n" for r in rows))
        return store.ingest(self.root,"Lab",[("replay",f)],build_graph=graph.build_graph,
                            rules=graph.RULESET,parquet=False)["snapshot_id"]

    def build(self,parent=None,sid=None):
        return tiers7.build(self.root,"Lab",self.views,parent=parent,sid=sid,width=1000_000)

    def test_reuse_fold_unpack(self):
        a=self.add(event(0,op="replace"),event(2),event(5,host="B"))
        first=self.build()
        pin=first["pin"]
        result=tiers7.summary(self.views,pin,verify=True)
        self.assertEqual(result["outgoing"],{"actor":1,"version":1})
        self.assertEqual(result["nodes"],3)
        tier=tiers7.tier(self.views,pin,cutoff=3000_000)
        self.assertEqual((tier["cold"],tier["hot"]),(2,1))
        self.assertEqual(tiers7.tier(self.views,pin,cutoff=3000_000)["moved"],0)
        self.add(event(1,op="partial"))
        second=self.build(pin)
        self.assertEqual((second["rebuilt"],second["reused"]),(2,2))
        self.assertEqual(tiers7.summary(self.views,second["pin"])["outgoing"],{"actor":2})
        self.assertEqual(self.build()["pin"],second["pin"])
        self.assertEqual(self.build(sid=a)["pin"],pin)
        self.assertEqual(tiers7.summary(self.views,pin,verify=True),result)
        self.assertEqual(tiers7.tier(self.views,pin,cutoff=0)["moved"],2)
        self.assertEqual(tiers7.summary(self.views,pin,start=0,end=1000_000)["operations"],{"replace":1})
        with self.assertRaisesRegex(ValueError,"UNALIGNED"):
            tiers7.summary(self.views,pin,start=2)

    def test_tools_frontier_and_no_switch(self):
        self.add(event(1,op="replace"),event(2))
        pin=self.build()["pin"]
        argv=["view7","frontier",str(self.views),"--pin",pin,"--seed","0",
              "--start","0","--end","3000000","--hops","1"]
        with patch("sys.argv",argv), patch("sys.stdout",new_callable=StringIO) as out:
            view7.main()
            self.assertEqual(json.loads(out.getvalue())["at_depth"],[1,1])
        a,b=("primary",8443),("backup",8443)
        session=dict(tenant="lab",case_id="Fixture",methods=["search"],sso=False,user="Synthetic")
        reply=dict(total=5,events=[dict(id=f"e{i}") for i in reversed(range(1,6))])
        with patch.object(rehearse7,"Meter") as sdk:
            sdk.return_value.request.return_value=session
            sdk.return_value.active=a
            sdk.return_value.call.return_value=reply
            result=rehearse7.exercise(a,b,self.home,"test",1,step=lambda _:None)
            self.assertFalse(result["observed_switch"])
            self.assertEqual(result["consistent"],3)
            session["tenant"]="other"
            with self.assertRaisesRegex(RuntimeError,"LAB_CHECK_FAILED"):
                rehearse7.exercise(a,b,self.home,"test",1,step=lambda _:None)

    def test_removal_and_reverse(self):
        self.add(event(1),event(2,spread=10),event(3))
        pin=self.build()["pin"]
        def steps(backward, strict=False,end=4000_000):
            off,targets=tiers7.topology(self.views,pin,start=0,end=end,strict=strict,backward=backward)
            return frontier.compare("cpu",off,targets,0,3)["at_depth"]
        self.assertEqual(steps(False),[1,1,1,0])
        self.assertEqual(steps(True),[1,0,0,0])
        self.assertEqual(steps(False,True),[1,0,0,0])
        self.assertEqual(steps(False,end=2000_010),[1,0,0,0])
        self.add(event(2,host="different"))
        result=self.build(pin)
        self.assertEqual(result["nodes"],2)
        self.assertEqual(result["pin"],self.build()["pin"])

    def test_tampered_cache_and_untrusted_parent(self):
        self.add(event(0,t=-1,op="replace"),event(1))
        pin=self.build()["pin"]
        self.assertEqual(tiers7.summary(self.views,pin,end=0)["nodes"],1)
        with self.assertRaisesRegex(ValueError,"INCOMPATIBLE"):
            tiers7.build(self.root,"Lab",self.views,parent=pin,width=88)
        with self.assertRaises(ValueError):
            tiers7.summary(self.views,"0"*64)
        with closing(sqlite3.connect(self.views/"tiers7.sqlite")) as db, db:
            db.execute("UPDATE blocks SET cold=1,body=X'1234'")
        with self.assertRaisesRegex(ValueError,"VIEW_CHANGED"):
            tiers7.summary(self.views,pin,verify=True)
        with self.assertRaisesRegex(ValueError,"VIEW_CHANGED"):
            self.build(pin)

    def test_incremental_equivalence_randomized(self):
        rng=random.Random(6680)
        pin=None
        for n in range(0,120,20):
            self.add(*(event(i,t=rng.randrange(-30,30),host=rng.choice("ABC"),
                             op=rng.choice(["read","partial","replace"])) for i in range(n,n+20)))
            view=self.build(pin)
            pin=view["pin"]
            full=tiers7.build(self.root,"Lab",self.home/f"expected{n}",width=1000_000)
            self.assertEqual(pin,full["pin"])
            self.assertEqual(tiers7.summary(self.views,pin,verify=True)["nodes"],n+20)
            tiers7.tier(self.views,pin,cutoff=rng.randrange(-20,20)*1000_000)

    def test_same_batch_replay_and_rollback(self):
        q=self.enterContext(closing(stream.Window(self.home/"queue","events","Lab","replay")))
        row=sustain7.message(0)
        self.assertRaisesRegex(ValueError,"STREAM_CONFLICT",q.push,[(0,0,row),(0,0,sustain7.message(2))])
        self.assertEqual(q.status()["pending"],0)
        r=q.push([(0,0,row),(1,0,sustain7.message(1)),(0,0,row)])
        self.assertEqual((r["pending"],r["duplicates"]),(2,1))
        q.push([(0,0,row),(0,1,sustain7.message(2))])
        sid=q.publish(self.root,drain=True)["snapshot_id"]
        offsets=[0,0]
        sustain7.check_window(q,self.root,sid,offsets,3)
        self.assertEqual(offsets,[2,1])
        self.assertRaisesRegex(ValueError,"BROKER_GAP",sustain7.check_window,q,self.root,sid,offsets,3)


if __name__=="__main__":
    unittest.main()
