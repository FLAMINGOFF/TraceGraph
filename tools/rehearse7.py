"""Read-only, two-endpoint continuity measurements for dedicated synthetic test deployments."""
import argparse
from contextlib import ExitStack
import getpass
import json
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tracegraph import gateway, service, team_network
from tools.verify_network import _certificates

CASE="Fixture"
TENANT="lab"


class Meter(gateway.SDK):
    """Run the actual SDK retry policy, recording only which endpoint returned."""
    active=None

    def _request(self,host,port,path,body):
        result=super()._request(host,port,path,body)
        self.active=(host,port)
        return result


def require(ok):
    if not ok:
        raise RuntimeError("LAB_CHECK_FAILED")


def exercise(primary,secondary,home,password,rounds,step=None):
    require(1<=rounds<=100 and primary!=secondary)
    certs=home/"ca.pem",home/"reader.pem",home/"reader.key"
    sessions=[]
    for endpoint in (primary,secondary):
        client=Meter(*endpoint,*certs,timeout=5)
        session=client.request("/v1/session")
        require(session["tenant"]==TENANT and session["case_id"]==CASE
                and session["methods"]==["search"] and not session["sso"])
        sessions.append(session["user"])
    require(sessions[0]==sessions[1])
    a=Meter(*primary,*certs,timeout=5,standby=secondary)
    b=Meter(*secondary,*certs,timeout=5)
    total=switched=restored=0
    longest=0
    expected=b.call("search",password,limit=5)
    require(expected["total"]==5 and [r["id"] for r in expected["events"]]==["e5","e4","e3","e2","e1"])
    require(a.call("search",password,limit=5)==expected and a.active==primary)
    for i in range(rounds):
        if step is not None:
            step(i)
        else:
            time.sleep(2)
        before=time.monotonic()
        # Abort on mismatched results, authentication failure or simultaneous outage.
        require(a.call("search",password,limit=5)==expected)
        longest=max(longest,time.monotonic()-before)
        total+=1
        if a.active==secondary:
            switched+=1
        elif switched:
            restored+=1
    return dict(consistent=total+2,standby_reads=switched,primary_reads_after_switch=restored,
                max_read_ms=round(longest*1000,2),observed_switch=bool(switched))


def local():
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        folder=Path(tmp)
        _certificates(folder)
        ctx=team_network.tls(folder/"ca.pem",folder/"server.pem",folder/"server.key",server=True)
        password=secrets.token_urlsafe(24)
        policy=folder/"policy.json"
        policy.write_text(json.dumps(dict(version=2,members=[dict(
            tenant=TENANT,case_id=CASE,user="LocalOwner",methods=["search"],until=int(time.time())+120,
            sha256=team_network.fingerprint(folder/"reader.pem"))])))

        def start(address):
            srv=stack.enter_context(gateway.Gateway(address,folder,policy,ctx))
            threading.Thread(target=srv.serve_forever,daemon=True).start()
            stack.callback(srv.shutdown)
            return srv

        service.dispatch(folder/"tenants"/TENANT,"import",
                         dict(user="LocalOwner",password=password,case_id=CASE,kind="replay",parquet=False,
                              path=ROOT/"fixtures/01_backward/events.jsonl"))
        primary=start(("127.0.0.1",0))
        standby=start(("127.0.0.1",0))

        def switch(i):
            if i==0:
                primary.shutdown()
                primary.server_close()
            elif i==1:
                start(primary.server_address)

        info=exercise(primary.server_address,standby.server_address,folder,password,2,switch)
        require(info["observed_switch"] and info["primary_reads_after_switch"]==1)
        return dict(info,mode="temporary_loopback")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lab",action="store_true",help="Use provisioned synthetic gateways instead of loopback")
    p.add_argument("--primary")
    p.add_argument("--secondary")
    p.add_argument("--certs",type=Path)
    p.add_argument("--port",type=int,default=8443)
    p.add_argument("--rounds",type=int,default=30)
    args=p.parse_args()
    if args.lab:
        require(args.primary and args.secondary and args.certs and 1<=args.port<65536)
        password=getpass.getpass("Temporary Fixture lab password: ")
        result=exercise((args.primary,args.port),(args.secondary,args.port),args.certs,password,args.rounds)
        result["mode"]="operator_managed_lab"
    else:
        require(not any((args.primary,args.secondary,args.certs)))
        result=local()
    print(json.dumps(result))


if __name__=="__main__":
    main()
