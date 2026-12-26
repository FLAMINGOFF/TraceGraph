"""Open-loop producer vs rotating full imports on a dedicated loopback mTLS test broker."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import secrets
import shutil
import socket
import ssl
import sys
import tempfile
import threading
from time import monotonic

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tracegraph import service, stream, store


def require(ok, reason="BENCHMARK_FAILED"):
    if not ok:
        raise ValueError(reason)


def message(i):
    proc=(i//16)%4
    return json.dumps(dict(id=f"row{i:09d}",t=1770000000+i,host=f"LabHost-{i%16:02d}",
                       actor=f"proc-{proc}",pid=2000+100*(i%16)+proc,
                       object=f"file-{i%16:02d}-{i//64%19:02d}.txt",
                       op=("replace","read","partial","read")[proc]),separators=(",",":")).encode()


def check_window(queue, root, sid, offsets, n):
    """Every body, broker coordinate and indexed id, including partition skew."""
    expected=set()
    for part,off,digest in queue.db.execute("SELECT part,off,digest FROM messages ORDER BY part,off"):
        require(part in (0,1) and offsets[part]==off,"BROKER_GAP")
        offsets[part]+=1
        i=off*2+part
        require(sha256(message(i)).hexdigest()==digest,"WRONG_PAYLOAD")
        expected.add(f"row{i:09d}")
    require(len(expected)==n)
    with closing(store.open_snapshot(root,queue.case,sid)) as db:
        require({row[0] for row in db.execute("SELECT id FROM events")}==expected,"INDEX_INCOMPLETE")


def preflight(port,certs,seconds,rate,batch,drain,goal):
    require(0<port<65536 and 1<=seconds<=86400 and 1<=rate<=200000
            and 1<=batch<=100000 and 0<=drain<=3600 and 1<=goal<=200000
            and seconds*rate<=999_999_999, "INVALID_BENCHMARK")
    require(certs.is_dir() and not certs.is_symlink())
    for f in ("ca.pem","client.pem","client.key"):
        require((certs/f).is_file() and not (certs/f).is_symlink())
    require(shutil.disk_usage(tempfile.gettempdir()).free > 200*seconds*rate + batch*5000 + 256*1024**2,
            "INSUFFICIENT_BENCHMARK_STORAGE")
    tls=ssl.create_default_context(cafile=str(certs/"ca.pem"))
    tls.load_cert_chain(certs/"client.pem",certs/"client.key")
    with socket.create_connection(("127.0.0.1",port),timeout=3) as s:
        with tls.wrap_socket(s,server_hostname="127.0.0.1") as secure:
            return secure.version()


def run(port,certs,seconds,rate,batch,drain,goal):
    version=preflight(port,certs,seconds,rate,batch,drain,goal)
    from confluent_kafka import Consumer, Producer, TopicPartition
    from confluent_kafka.admin import AdminClient, NewTopic
    topic="synthetic7-"+secrets.token_hex(8)
    group=topic+"-group"
    base={"bootstrap.servers":f"127.0.0.1:{port}","ssl.ca.location":str(certs/"ca.pem"),
          "ssl.certificate.location":str(certs/"client.pem"),"ssl.key.location":str(certs/"client.key")}
    cfg={**base,"security.protocol":"ssl","enable.ssl.certificate.verification":True,
         "ssl.endpoint.identification.algorithm":"https"}
    admin=AdminClient(cfg)
    brokers=admin.list_topics(timeout=8).brokers
    require(len(brokers)==1 and all(b.host=="127.0.0.1" and b.port==port for b in brokers.values()))
    admin.create_topics([NewTopic(topic,2,1)],request_timeout=15)[topic].result()
    producer=Producer({**cfg,"acks":"all","enable.idempotence":True,"message.timeout.ms":20000})
    stop=threading.Event()
    count=rate*seconds
    acks=failures=0

    def ack(error,_m):
        nonlocal acks,failures
        if error:
            failures+=1
        else:
            acks+=1

    def produce():
        # The schedule is independent of publication. Never reward a slow consumer
        # by waiting for it to catch up before offering the next batch.
        i=0
        while i<count and not stop.is_set():
            due=min(count,int((monotonic()-start)*rate)+1)
            while i<due and not stop.is_set():
                try:
                    producer.produce(topic,partition=i%2,value=message(i),on_delivery=ack)
                    i+=1
                except BufferError:
                    producer.poll(.02)
            producer.poll(0)
            if i<count:
                stop.wait(.002)
        require(producer.flush(25)==0 and not failures and acks==i,"BROKER_ACKS")
        return round(monotonic()-start,4),i

    offsets=[0,0]
    queried=on_time=windows=0
    minute=[0]*((seconds+59)//60)
    longest=0
    start=monotonic()
    end=start+seconds
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(produce)
        try:
            while queried<count and monotonic()<end+drain:
                if future.done():
                    future.result()
                n=min(batch,count-queried)
                window_start=monotonic()
                with tempfile.TemporaryDirectory() as tmp:
                    root=Path(tmp)/"cases"
                    with closing(stream.Window(Path(tmp)/"queue",topic,"Rotation","replay",
                                              capacity=n,late_us=0)) as q:
                        span=min(86400,max(1,int(end+drain-monotonic())))
                        status=stream.consume(q,{**base,"group.id":group},seconds=span)
                        received=status["pending"]
                        if not received:
                            break
                        result=q.publish(root,drain=True)
                        reply=service.dispatch(root,"search",dict(case_id=q.case,limit=1))
                        done=monotonic()
                        require(result["published"]==reply["total"]==received and not q.status()["pending"])
                        check_window(q,root,result["snapshot_id"],offsets,received)
                        longest=max(longest,done-window_start)
                        queried+=received
                        windows+=1
                        if done<=end:
                            on_time+=received
                            minute[min(len(minute)-1,int((done-start)//60))]+=received
            elapsed=monotonic()-start
        finally:
            stop.set()
        sent_seconds,sent=future.result()
    if windows:
        with closing(Consumer({**cfg,"group.id":group,"enable.auto.commit":False})) as consumer:
            parts=consumer.committed([TopicPartition(topic,i) for i in range(2)],timeout=10)
            require(all(not p.error for p in parts) and [p.offset for p in parts]==offsets,"WRONG_COMMIT")
    ok=(seconds>=1800 and sent==count==queried and
        all(n>=goal*min(60,seconds-i*60) for i,n in enumerate(minute)))
    return dict(tls=version,workload="rotating_disposable_cases",seconds=seconds,
                offered_eps=rate,goal_eps=goal,planned=count,acknowledged=sent,
                producer_seconds=sent_seconds,windows=windows,max_window_s=round(longest,4),
                committed_offsets=offsets,searchable_in_time=on_time,verified=queried,
                backlog_at_deadline=sent-on_time if sent_seconds<=seconds else None,
                remaining_after_drain=sent-queried,elapsed_s=round(elapsed,4),
                searchable_eps=round(on_time/seconds,2),events_per_minute=minute,
                target_passed=ok)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port",type=int,required=True)
    p.add_argument("--certs",type=Path,required=True)
    p.add_argument("--seconds",type=int,default=30)
    p.add_argument("--rate",type=int,default=2000)
    p.add_argument("--goal",type=int,default=50000)
    p.add_argument("--batch",type=int,default=10000)
    p.add_argument("--drain",type=int,default=60)
    p.add_argument("--disposable",action="store_true",required=True)
    opts=vars(p.parse_args())
    opts.pop("disposable")
    print(json.dumps(run(**opts)))


if __name__=="__main__":
    main()
