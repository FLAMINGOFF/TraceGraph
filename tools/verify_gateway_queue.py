"""100 synthetic viewers of a tiny, disposable case through a bounded localhost queue."""
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tracegraph import gateway, service, team_network as net
from tools.verify_network import _certificates


def prepare(home):
    _certificates(home)
    clients=[]
    members=[]
    root=home/"tenants"/"sample"
    root.mkdir(parents=True,mode=0o700)
    service.dispatch(root,"import",dict(case_id="Lab",user="LocalOwner",password=secrets.token_urlsafe(24),
                      path=ROOT/"fixtures/01_backward/events.jsonl",kind="replay",parquet=False))
    def openssl(*args):
        subprocess.run(["openssl",*args],cwd=home,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                       timeout=15,check=True)
    for i in range(100):
        name=f"View{i:03}"
        password=secrets.token_urlsafe(24)
        service.dispatch(root,"grant",dict(case_id="Lab",user=name,password=password,role="viewer"))
        csr=name+".csr"
        cert=name+".pem"
        key=name+".key"
        openssl("req","-new","-newkey","ec","-pkeyopt","ec_paramgen_curve:prime256v1","-noenc",
                "-keyout",key,"-out",csr,"-subj","/CN="+name)
        openssl("x509","-req","-in",csr,"-CA","ca.pem","-CAkey","ca.key","-set_serial",str(i+10),
                "-out",cert,"-days","1","-extfile","usage")
        members.append(dict(case_id="Lab",tenant="sample",user=name,sha256=net.fingerprint(home/cert),
                            until=int(time.time())+1200,methods=["search"]))
        clients.append((home/cert,home/key,password))
    service.dispatch(root,"lock",dict(case_id="Lab"))
    policy=home/"policy.json"
    policy.write_text(json.dumps(dict(version=2,members=members)))
    return policy,clients


def run(home):
    policy,clients=prepare(home)
    ctx=net.tls(home/"ca.pem",home/"server.pem",home/"server.key",server=True)
    with gateway.Gateway(("127.0.0.1",0),home,policy,ctx) as server:
        Thread(target=server.serve_forever,daemon=True).start()
        try:
            queue=[(gateway.SDK(*server.server_address,home/"ca.pem",cert,key),password)
                   for cert,key,password in clients]
            def check(item):
                client,password=item
                current=time.monotonic()
                result=client.call("search",password,limit=2)
                end=time.monotonic()
                if result["total"]!=5 or len(result["events"])!=2:
                    raise RuntimeError("unexpected result")
                return end-current,end-start
            start=time.monotonic()
            with ThreadPoolExecutor(max_workers=6) as pool:
                replies=list(pool.map(check,queue))
            def percentile(index):
                return round(sorted(x[index] for x in replies)[math.ceil(.95*len(replies))-1],3)
            return dict(readers=len(replies),events=5,in_flight_limit=6,service_p95_s=percentile(0),
                        including_queue_p95_s=percentile(1),elapsed_s=round(time.monotonic()-start,3))
        finally:
            server.shutdown()


if __name__=="__main__":
    with TemporaryDirectory() as tmp:
        print(json.dumps(run(Path(tmp))))
