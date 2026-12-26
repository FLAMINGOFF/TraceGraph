"""Differential checks against the complete, unchanged graph and synthetic broker input."""
from contextlib import closing
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from tracegraph import stream, graph, store, service


def row(n, t=None, host="a", actor="p", op="read", obj="x"):
    return json.dumps(dict(id=str(n), t=n if t is None else t,
                           host=host, actor=actor, object=obj, op=op)).encode()


class Streaming(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home/"cases"

    def open(self, name="spool", capacity=10000):
        return self.enterContext(closing(stream.Window(self.home/name,"events","Lab","replay",
                                                     capacity=capacity,late_us=0)))

    def check_graph(self, sid):
        with closing(store.open_snapshot(self.root,"Lab",sid)) as src, closing(sqlite3.connect(":memory:")) as db:
            db.row_factory=sqlite3.Row
            db.executescript(store.SCHEMA)
            for name in ("events", "conflicted_writes", "bridges"):
                for record in src.execute(f"SELECT * FROM {name}"):
                    db.execute(f"INSERT INTO {name} VALUES ({','.join('?'*len(record))})",record)
            graph.build_graph(db)
            for name in ("edges","versions","issues"):
                def all_rows(connection):
                    return {tuple(r) for r in connection.execute(f"SELECT * FROM {name}")}
                self.assertEqual(all_rows(src),all_rows(db),name)
            return all_rows(src)

    def test_component_copy_and_conflicts(self):
        q=self.open()
        first=[row(1,op="replace"),row(4),row(5,host="b"),row(6,host="b")]
        q.push((0,i,v) for i,v in enumerate(first))
        old=q.publish(self.root)
        self.assertEqual(old["projection"]["mode"],"full")
        q.push([(0,4,row(3,op="partial"))])
        new=q.publish(self.root)
        self.assertEqual(new["projection"]["reused_events"],2)
        self.assertEqual(new["projection"]["recomputed_events"],3)
        self.assertIn(("4","partial_version"),self.check_graph(new["snapshot_id"]))
        self.assertNotIn(("4","partial_version"),self.check_graph(old["snapshot_id"]))
        # A changed payload invalidates the earlier ID and the writer barrier stays.
        q.push([(0,5,row(3,host="c",op="replace"))])
        new=q.publish(self.root)
        self.check_graph(new["snapshot_id"])
        self.assertGreaterEqual(new["projection"]["dirty_domains"],2)
        self.assertEqual(q.status()["published"],6)
        q.push([(0,6,row(5,host="b"))])
        self.assertEqual(q.publish(self.root)["projection"]["recomputed_events"],0)

    def test_randomized_late_and_overlap(self):
        q=self.open()
        rng=random.Random(5542)
        for block in range(9):
            group=[(0,i,row(i,t=rng.randrange(35),host=rng.choice("abc"),actor=rng.choice("pq"),
                           op=rng.choice(("read","partial","replace")),obj=rng.choice("xyz")))
                   for i in range(block*18,block*18+18)]
            q.push(group)
            check={}
            for seq,scope,lo,hi in q.db.execute("SELECT seq,scope,lo,hi FROM messages ORDER BY lo,seq"):
                check.setdefault(scope,[]).append((seq,lo,hi))
            expected=set()
            for rows in check.values():
                prior=pending=bound=None
                for seq,lo,hi in rows:
                    if bound is not None and lo<=bound:
                        prior=pending=None
                        bound=max(bound,hi)
                    else:
                        if prior is not None and pending is not None:
                            expected.add((prior,pending))
                        prior,pending,bound=pending,seq,hi
                if prior is not None and pending is not None:
                    expected.add((prior,pending))
            self.assertEqual(expected,set(q.db.execute("SELECT src,dst FROM candidates")))
            self.check_graph(q.publish(self.root)["snapshot_id"])
        self.assertGreater(q.status()["reindexed_scopes"],0)
        self.assertGreater(q.status()["late_total"],0)

    def test_ecar_creation_and_network_recompute(self):
        q=self.enterContext(closing(stream.Window(self.home/"spool","events","Lab","ecar",late_us=0)))
        def event(i, actor, obj, action, target):
            return (0,i,json.dumps(dict(id=str(i),hostname="H",actorID=actor,object=obj,
                        action=action,objectID=target,timestamp_ms=i*1000)).encode())
        q.push([event(1,"creator","PROCESS","CREATE","child")])
        q.publish(self.root)
        q.push([event(2,"child","FILE","READ","x")])
        changed=q.publish(self.root)
        self.assertEqual(changed["projection"]["mode"],"incremental")
        self.check_graph(changed["snapshot_id"])
        q.push([event(3,"child","FLOW","SEND","x")])
        changed=q.publish(self.root)
        self.assertEqual(changed["projection"]["reason"],"cross_host")
        self.check_graph(changed["snapshot_id"])

    def test_large_actor_retraction_on_chunk_boundary(self):
        q=self.open()
        q.push([(0,i,row(i)) for i in range(4097)]+[(0,4097,row(4097,t=4096))])
        self.assertEqual(q.status()["candidate_links"],4095)
        self.assertEqual(q.status()["overlap_retractions"],1)
        newer=q.push([(0,4098,row(4098,t=-9))])
        self.assertEqual(newer["candidate_links"],4096)
        self.assertEqual(newer["reindexed_scopes"],1)

    def test_retract_overlap_after_restart(self):
        q=self.open()
        self.assertEqual(q.push([(0,0,row(1)),(0,1,row(2))])["candidate_links"],1)
        q.close()
        q=self.open()
        result=q.push([(0,2,row(3,t=2)),(0,3,row(4)),(0,4,row(5))])
        self.assertEqual(result["overlap_retractions"],1)
        self.assertEqual(list(q.db.execute("SELECT src,dst FROM candidates")),[(4,5)])
        q.push([(0,5,row(6,t=0))])
        self.assertEqual(set(q.db.execute("SELECT src,dst FROM candidates")),{(4,5),(6,1)})
        self.assertEqual(q.status()["reindexed_scopes"],1)

    def test_recover_same_batch_after_an_interrupted_publish(self):
        q=self.open()
        q.push([(0,0,row(1))])
        actual=service.dispatch
        def interrupted(*args):
            actual(*args)
            raise RuntimeError("lost acknowledgement")
        with patch.object(service,"dispatch",interrupted),self.assertRaises(RuntimeError):
            q.publish(self.root)
        existing=store.current(self.root,"Lab")
        q.close()
        q=self.open()
        self.assertTrue(q.status()["in_flight"])
        q.push([(0,1,row(2,t=0))])
        with self.assertRaisesRegex(ValueError,"STREAM_DESTINATION_CHANGED"):
            q.publish(self.home/"other")
        result=q.publish(self.root,drain=True)
        self.assertEqual(result["snapshot_id"],existing)
        self.assertEqual(result["published"],1)
        self.assertTrue(result["resumed"])
        self.assertEqual(q.status()["pending"],1)
        self.assertEqual(q.publish(self.root)["published"],1)
        self.assertEqual(store.manifest(self.root,"Lab")["counts"]["duplicates"],0)
        self.assertEqual(q.status()["resumed"],1)

    def test_backpressure_never_acks_an_unstored_suffix(self):
        q=self.open()
        client=Mock()
        items=[]
        for i in (1,2):
            item=Mock()
            item.error.return_value=None
            item.topic.return_value="events"
            item.partition.return_value=i
            item.offset.return_value=0
            item.value.return_value=row(i)
            items.append(item)
        client.consume.return_value=items
        client.commit.return_value=[]
        cfg={"bootstrap.servers":"example.invalid","group.id":"bench","ssl.ca.location":"unused"}
        with patch.object(stream,"BYTE_CAP",len(row(1))+1):
            result=stream.consume(q,cfg,1,factory=Mock(return_value=client))
            self.assertEqual(result["stop_reason"],"byte_limit")
            self.assertEqual(result["pending"],1)
            client.commit.assert_called_once_with(message=items[0],asynchronous=False)
        self.assertEqual(q.push([(1,0,row(1)),(2,0,row(2))])["duplicates"],1)
        self.assertEqual(q.status()["pending"],2)

    def test_failed_commit_replay_idempotent(self):
        q=self.open(capacity=3)
        m,client=Mock(),Mock()
        m.topic.return_value="events"
        m.partition.return_value=4
        m.offset.return_value=7
        m.error.return_value=None
        m.value.return_value=row(1)
        client.consume.return_value=[m]
        client.commit.side_effect=RuntimeError("simulated")
        cfg={"bootstrap.servers":"example.invalid","group.id":"bench","ssl.ca.location":"unused"}
        with self.assertRaises(RuntimeError):
            stream.consume(q,cfg,1,factory=Mock(return_value=client))
        client.close.assert_called_once()
        self.assertEqual(q.push([(4,7,row(1))])["added"],0)
        self.assertEqual(q.status()["pending"],1)

    def test_blocked_watermark_and_dashboard(self):
        from tools import stream_dashboard as dash
        q=self.enterContext(closing(stream.Window(self.home/"spool","SecretTopic","Lab","replay",
                                                 capacity=1,late_us=100)))
        q.push([(0,0,row(1,actor="sensitive<svg>"))])
        factory=Mock()
        stat=stream.pump(q,self.root,{},seconds=1,factory=factory)
        self.assertEqual(stat["stop_reason"],"watermark_blocked")
        factory.assert_not_called()
        output=self.home/"stream.html"
        with patch.object(dash.time,"sleep"):
            dash.watch(q.home,output,capacity=1,updates=2)
        html=output.read_text("utf-8")
        for secret in ("sensitive","SecretTopic","Lab","<script"):
            self.assertNotIn(secret,html)
        self.assertIn("队列已满",html)
        self.assertNotIn("refresh",html)
        with self.assertRaises(FileExistsError):
            dash.watch(q.home,output)
        q.publish(self.root,drain=True)
        self.assertEqual(dash.sample(q.home,1)["pending"],0)

    def test_pump_resumes_then_stages_next(self):
        q=self.open(capacity=1)
        q.push([(0,0,row(1))])
        with patch.object(service,"dispatch",side_effect=RuntimeError), self.assertRaises(RuntimeError):
            q.publish(self.root)
        def batch(queue, *_args, **_kwargs):
            self.assertFalse(queue.status()["in_flight"])
            self.assertEqual(queue.status()["published"],1)
            queue.push([(0,1,row(2))])
            return dict(paused=True,commit_batches=1)
        with patch.object(stream,"consume",batch),patch.object(
                stream.time,"monotonic",side_effect=[0,0,0,11]):
            result=stream.pump(q,self.root,{},seconds=10,interval=1)
        self.assertEqual((result["windows"],result["published"],result["resumed"]),(1,2,1))

    def test_migration_of_legacy_window(self):
        q=self.open()
        q.push([(0,0,row(1)),(0,1,row(3))])
        q.publish(self.root)
        q.push([(0,2,row(2))])
        for table in ("metrics","tail","delivery"):
            q.db.execute(f"DROP TABLE {table}")
        q.close()
        q=self.open()
        status=q.push([(0,3,row(4))])
        self.assertEqual((status["published"],status["pending"],status["late"]),(2,2,1))
        self.assertEqual(status["candidate_links"],3)
        self.assertEqual(q.publish(self.root)["published"],2)

    def test_delivery_fingerprint_fails_closed(self):
        q=self.open()
        q.push([(0,0,row(1))])
        with patch.object(service,"dispatch",side_effect=RuntimeError), self.assertRaises(RuntimeError):
            q.publish(self.root)
        with q.db:
            q.db.execute("UPDATE messages SET body=?",(row(5),))
        with self.assertRaisesRegex(ValueError,"STREAM_CONFLICT"):
            q.publish(self.root)
        self.assertTrue(q.status()["in_flight"])
        self.assertFalse((self.root/"Lab"/"HEAD").exists())


class RoutedQueries(unittest.TestCase):
    def setUp(self):
        from hashlib import sha256
        from tracegraph import stream_cluster as sc
        import ssl
        self.sc=sc
        self.context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.minimum_version=ssl.TLSVersion.TLSv1_3
        self.context.hostname_checks_common_name=False
        temp=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manifest=temp/"manifest.json"
        parts=[dict(start=0,rows=8191),dict(start=8191,rows=5),dict(start=8196,rows=200)]
        self.manifest.write_text(json.dumps(dict(version=1,rows=8396,parts=parts)))
        self.pin=sha256(self.manifest.read_bytes()).hexdigest()
        self.catalog=sc.Manifest(self.manifest,self.pin)
        self.nodes=[("127.0.0.1",1000+i,"0"*64) for i in range(2)]

    def test_partial_page_append_routes_by_start(self):
        def exchange(ctx,node,request):
            index=node[1]-1000
            self.sc.validate(request,self.catalog,index,2)
            response={8198:[8193,8194],8193:[1],8194:[1],1:[]}
            rows=[[i,response[i]] for i in request["ids"]]
            return dict(pin=self.pin,node=index,items=rows,hits=len(rows),cold=0,misses=0)
        with patch.object(self.sc,"exchange",exchange):
            result=self.sc.trace(self.catalog,self.nodes,self.context,8198,4)
        self.assertEqual(result["ordinals"],[1,8193,8194,8198])
        self.assertEqual(result["owners"],[0,1])
        self.assertEqual(result["levels"],[1,2,1])

    def test_wrong_pin_partial_and_bad_results_rejected(self):
        with self.assertRaises(ValueError):
            self.sc.Manifest(self.manifest,"0"*64)
        expected=dict(pin=self.pin,node=1,items=[[8198,[8197]]],hits=1,misses=0,cold=0)
        for wrong in [dict(pin="0"*64),dict(node=0),dict(items=[]),dict(hits=True),
                      dict(items=[[8198,[8198]]]),dict(items=[[8198,[2,1]]]),
                      dict(items=[[8197,[2]]]),dict(items=[[8198,[False]]])]:
            with self.subTest(wrong=wrong),patch.object(self.sc,"exchange",return_value={**expected,**wrong}):
                with self.assertRaises(ValueError):
                    self.sc.trace(self.catalog,self.nodes,self.context,8198,1,strict=True)
        with patch.object(self.sc,"exchange",side_effect=EOFError), self.assertRaises(EOFError):
            self.sc.trace(self.catalog,self.nodes,self.context,8198,1)
        with patch.object(self.sc,"exchange") as network, self.assertRaises(ValueError):
            self.sc.trace(self.catalog,[("203.0.113.12",1024,self.pin)],self.context,8198,1)
        network.assert_not_called()
