"""Bounded 10,000-event check for a dedicated loopback Kafka broker with mTLS.
Creates a unique two-partition topic and a group. Use a disposable test broker only.
"""
from pathlib import Path
from contextlib import closing
import json, secrets, socket, ssl
import argparse
import sys
import tempfile
from time import perf_counter

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tracegraph import stream, service
from confluent_kafka import Consumer, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic

def run(port,certs,work):
    assert 0<port<65536
    assert certs.is_dir() and not certs.is_symlink()
    for f in ("ca.pem","client.pem","client.key"):
        assert (certs/f).is_file() and not (certs/f).is_symlink()

    tls=ssl.create_default_context(cafile=str(certs/"ca.pem"))
    tls.load_cert_chain(certs/'client.pem',certs/'client.key')
    with socket.create_connection(("127.0.0.1",port),timeout=2) as s:
        with tls.wrap_socket(s,server_hostname="127.0.0.1") as sock:
            version=sock.version()

    base={"bootstrap.servers":f"127.0.0.1:{port}","ssl.ca.location":str(certs/"ca.pem"),
        "ssl.certificate.location":str(certs/"client.pem"),"ssl.key.location":str(certs/"client.key")}
    cfg={**base,"security.protocol":"ssl","enable.ssl.certificate.verification":True,
         "ssl.endpoint.identification.algorithm":"https"}
    topic="synthetic-"+secrets.token_hex(5)
    group=topic+"-group"
    admin=AdminClient(cfg)
    metadata=admin.list_topics(timeout=8)
    assert len(metadata.brokers)==1 and all(b.host=="127.0.0.1" and b.port==port for b in metadata.brokers.values())
    admin.create_topics([NewTopic(topic,2,1)],request_timeout=15)[topic].result()
    N=10_000
    def make(i):
        h=i%16
        actor=(i//16)%4
        return json.dumps(dict(id=f'row{i:05d}',t=1770000000+i,host=f'LabHost-{h:02d}',actor=f'proc-{actor}',
            pid=2000+100*h+actor,object=f'file-{h:02d}-{i//64%19:02d}.txt',op=('replace','read','partial','read')[actor]),
            separators=(',',':')).encode()
    rows=[make(i) for i in range(N)]
    assert len(set(rows))==N
    acks=[]
    started=perf_counter()
    producer=Producer({**cfg,"acks":"all"})
    for i,raw in enumerate(rows):
        producer.produce(topic,value=raw,partition=i%2,on_delivery=lambda err,m:acks.append(err))
    assert producer.flush(30)==0 and len(acks)==N and not any(acks)
    consuming=perf_counter()
    root=work/topic/"root"
    with closing(stream.Window(work/topic/"spool",topic,"Demo","replay",capacity=N,late_us=0)) as q:
        result=stream.consume(q,{**base,"group.id":group},seconds=145)
        consumed=perf_counter()
        assert result["paused"] and result["pending"]==N,result
        assert result["candidate_links"]==N-64,result
        assert result["late"]==0,result
        assert result["bytes"]==sum(map(len,rows))
        output=q.publish(root,drain=True)
        published=perf_counter()
        assert output["published"]==N
        search=service.dispatch(root,"search",dict(case_id="Demo"))
        queried=perf_counter()
        assert search["total"]==N,search["total"]
        assert search["events"][0]["origin_id"]=="row09999"
        assert not q.status()["pending"]
    with closing(Consumer({**cfg,"group.id":group,"enable.auto.commit":False})) as c:
        parts=c.committed([TopicPartition(topic,i) for i in range(2)],timeout=10)
        committed=[p.offset for p in parts]
        assert committed==[N//2,N//2],committed
    actual={r["origin_id"] for first in range(0,N,1000) for r in service.dispatch(root,"search",dict(case_id="Demo",limit=1000,offset=first))['events']}
    assert actual=={f'row{i:05d}' for i in range(N)},len(actual)
    def secs(a,b):
        return round(b-a,6)
    def speed(a,b):
        return round(N/(b-a),2)
    print(json.dumps(dict(broker="Kafka protocol",mtls=version,loopback=True,synthetic_acks=len(acks),
        hosts=16,host_actor_pairs=64,partitions=2,bytes=result["bytes"],candidate_links=result["candidate_links"],
        partitions_next_offsets=committed,unique_published_ids_verified=len(actual),spool_pending_at_end=0,
        producer_to_all_acks_seconds=secs(started,consuming),
        spool_open_through_consumer_close_including_commits_seconds=secs(consuming,consumed),
        ingestion_eps=speed(consuming,consumed),publication_seconds=secs(consumed,published),
        first_search_seconds=secs(published,queried),receive_through_search_seconds=secs(consuming,queried),
        receive_through_search_eps=speed(consuming,queried),produce_through_search_seconds=secs(started,queried),
        produce_through_search_eps=speed(started,queried))))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port",type=int,required=True)
    p.add_argument("--certs",type=Path,required=True)
    p.add_argument("--disposable",action="store_true",required=True)
    a=p.parse_args()
    if not __debug__:
        raise SystemExit("Run without -O")
    with tempfile.TemporaryDirectory() as tmp:
        run(a.port,a.certs,Path(tmp))
