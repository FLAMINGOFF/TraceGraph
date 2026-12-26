"""Opt-in mTLS REST gateway and Python client. Never starts via desktop IPC."""
from __future__ import annotations
import argparse
from contextlib import closing
from hashlib import sha256
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import ssl
import threading
import time

from . import federation, locker, organization, team_network as net
from .cluster import Cluster
from .federation import require

READS={"board","search","timeline","history","identities","hypotheses","notes","tasks","review","trace"}
COMMANDS=READS|{"post","note","annotate","decision","request"}


def config(path, pin):
    rule=net.policy(path).get(pin)
    require(isinstance(rule,dict) and rule["until"]>time.time())
    # Security keys require the interactive team protocol. Never downgrade that policy.
    require("credential" not in rule)
    return rule


def schema():
    paths={"/v1/challenge":{"post":{"responses":{"200":{"description":"Short lived broker nonce"}}}}}
    for method in sorted(COMMANDS):
        fields={}
        for key in net.FIELDS[method]:
            if key=="exclude":
                fields[key]=dict(type="array",items=dict(type="string"),maxItems=32)
            elif key=="strict":
                fields[key]=dict(type="boolean")
            elif key in {"limit","start","end","at","max_events","max_edges","max_hops","offset","bins","compare_at"}:
                fields[key]=dict(type="integer")
            else:
                fields[key]=dict(type="string",maxLength=4096)
        content={"application/json":{"schema":dict(type="object",required=["password","params"],
                 properties=dict(password=dict(type="string",writeOnly=True),nonce=dict(type="string"),
                      assertion=dict(type="string",writeOnly=True),
                      params=dict(type="object",additionalProperties=False,properties=fields)))}}
        paths["/v1/"+method]={"post":dict(operationId=method,requestBody=dict(required=True,content=content),
            responses={"200":{"description":"Bounded engine result"},"403":{"description":"Request unavailable"}})}
    return dict(openapi="3.1.0",info=dict(title="TraceGraph local investigations",version="7.0.0"),
        components=dict(securitySchemes={"certificate":dict(type="mutualTLS")}),
        security=[dict(certificate=[])],paths=paths)


class Gateway(ThreadingHTTPServer):
    daemon_threads=True
    request_queue_size=32

    def __init__(self,address,root,policy,context,*,db=None,providers=None,telemetry=None,rpm=120):
        self.root,self.policy,self.ctx=Path(root),Path(policy),context
        self.db,self.providers,self.telemetry=db,providers or {},telemetry
        if self.providers:
            require(db and all(isinstance(cfg,dict) and cfg.get("provider") in {"oidc","saml"}
                               for cfg in self.providers.values()))
        require(type(rpm) is int and 1<=rpm<=60000)
        self.rpm,self.windows,self.mutex=rpm,{},threading.Lock()
        self.slots=threading.BoundedSemaphore(8)
        super().__init__(address,Handler)

    def admit(self,tenant):
        minute=int(time.monotonic()//60)
        with self.mutex:
            if self.windows.get(None)!=minute:
                self.windows={None:minute}
            if self.windows.get(tenant,0)>=self.rpm:
                return False
            self.windows[tenant]=self.windows.get(tenant,0)+1
            return True

    def process_request(self,request,client_address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request,client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self,request,client_address):
        try:
            request.settimeout(15)
            with self.ctx.wrap_socket(request,server_side=True) as channel:
                self.finish_request(channel,client_address)
        except Exception:
            pass
        finally:
            request.close()
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def reply(self,payload,code=200,kind="application/json",csp=None):
        data=payload if isinstance(payload,bytes) else net._encode(payload,net.REPLY)
        self.send_response(code)
        self.send_header("Content-Type",kind)
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy",csp or "default-src 'none'; frame-ancestors 'none'")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Connection","close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection=True

    def identity(self):
        pin=sha256(self.connection.getpeercert(binary_form=True)).hexdigest()
        require(not self.server.providers or pin in self.server.providers)
        return pin,config(self.server.policy,pin)

    def do_GET(self):
        try:
            pin,rule=self.identity()
            if self.path=="/":
                from .gateway_ui import page
                body,csp=page()
                return self.reply(body,kind="text/html; charset=utf-8",csp=csp)
            if self.path=="/v1/session":
                return self.reply(dict(tenant=rule["tenant"],user=rule["user"],case_id=rule["case_id"],
                    methods=sorted(READS.intersection(rule["methods"])),rpm=self.server.rpm,
                    broker=pin in self.server.providers,sso=pin in self.server.providers or "sso" in rule))
            if self.path=="/v1/openapi.json":
                return self.reply(schema())
            if self.path=="/health":
                if self.server.db:
                    with self.server.db.connect() as db:
                        db.execute("SELECT 1 FROM tg_schema")
                return self.reply({"ok":True})
            if self.path=="/metrics" and self.server.telemetry:
                return self.reply(self.server.telemetry.scrape(),kind="text/plain; version=0.0.4")
        except Exception:
            pass
        self.reply({"error":"DENIED"},403)

    def do_POST(self):
        try:
            pin,rule=self.identity()
            require(self.headers.get_content_type()=="application/json" and
                    len(self.headers.get_all("Content-Length",[]))==1 and not self.headers.get("Transfer-Encoding"))
            if not self.server.admit(rule["tenant"]):
                return self.reply({"error":"QUOTA"},429)
            n=int(self.headers["Content-Length"])
            require(1<n<=65536)
            data=net._json(self.rfile.read(n))
            auth=self.server.providers.get(pin)
            db=self.server.db
            if self.path=="/v1/challenge" and auth and db and not data:
                return self.reply({"nonce":db.issue(pin)})
            method=self.path.removeprefix("/v1/")
            require(self.path=="/v1/"+method and method in COMMANDS and method in rule["methods"])
            if auth:
                # A supplemental broker policy must never replace a mandatory base SSO check.
                require(db and not rule.get("sso") and isinstance(data["nonce"],str) and len(data["nonce"])==48)
                organization.confirm(data.pop("assertion"),auth,pin,data["nonce"])
                require(db.consume(pin,data.pop("nonce")))
            elif "sso" in rule:
                federation.token_expiry(data.pop("assertion"),rule["sso"],pin)
            require(set(data)=={"password","params"} and isinstance(data["password"],str)
                    and 12<=len(data["password"])<=1024)
            method,params=net.validate(dict(method=method,params=data["params"]))
            if db:
                db.log(pin,method,"started")
            from contextlib import nullcontext
            metrics=self.server.telemetry
            with metrics.measure(method,self.headers.get("Traceparent")) if metrics else nullcontext():
                root=federation.tenant_root(self.server.root,rule["tenant"])
                require(locker.exists(root,rule["case_id"]))
                with closing(net.Worker(root,rule["case_id"])) as engine:
                    result=engine.call("unlock",dict(user=rule["user"],password=data.pop("password")))
                    require(result.get("result",{}).get("ok") is True and config(self.server.policy,pin)==rule)
                    response=engine.call(method,params)
                    require("result" in response)
            if db:
                db.log(pin,method,"completed")
            self.reply(response)
        except Exception:
            self.reply({"error":"REQUEST_DENIED"},403)


class SDK:
    def __init__(self,host,port,ca,cert,key,timeout=150,*,standby=None):
        self.standby=standby
        self.host,self.port,self.timeout=host,port,timeout
        self.context=net.tls(ca,cert,key,server=False)

    def request(self,path,body=None):
        try:
            return self._request(self.host,self.port,path,body)
        except ssl.SSLError:
            raise
        except (ConnectionError,TimeoutError):
            if not self.standby or (body is not None and (
                    path not in {"/v1/"+k for k in READS-{"trace"}} or "nonce" in body or "assertion" in body)):
                raise
            return self._request(*self.standby,path,body)

    def _request(self,host,port,path,body):
        with closing(HTTPSConnection(host,port,context=self.context,timeout=self.timeout)) as client:
            client.request("GET" if body is None else "POST",path,
                body=None if body is None else net._encode(body,65536),headers={"Content-Type":"application/json"})
            res=client.getresponse()
            require(res.status==200)
            data=res.read(net.REPLY+1)
            require(len(data)<=net.REPLY)
            return net._json(data)

    def call(self,method,password,*,assertion=None,nonce=None,**params):
        require(method in COMMANDS)
        packet=dict(params=params,password=password)
        if nonce:
            packet["nonce"]=nonce
        if assertion:
            packet["assertion"]=assertion
        return self.request("/v1/"+method,packet)["result"]


class Telemetry:
    def __init__(self,exporter=None):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.resources import Resource
        from prometheus_client import CollectorRegistry,Histogram
        self.registry=CollectorRegistry()
        self.requests=Histogram("tracegraph_call_seconds","Authenticated engine latency",["operation","outcome"],
                                registry=self.registry)
        self.provider=TracerProvider(resource=Resource({"service.name":"tracegraph-gateway"}))
        if exporter:
            self.provider.add_span_processor(BatchSpanProcessor(exporter))
        self.tracer=self.provider.get_tracer("tracegraph")
    def scrape(self):
        from prometheus_client import generate_latest
        return generate_latest(self.registry)
    from contextlib import contextmanager
    @contextmanager
    def measure(self,method,traceparent):
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
        ctx=TraceContextTextMapPropagator().extract({"traceparent":traceparent} if traceparent else {})
        start=time.monotonic()
        status="error"
        try:
            with self.tracer.start_as_current_span(method,context=ctx,record_exception=False,
                                                   set_status_on_exception=False):
                yield
                status="ok"
        finally:
            self.requests.labels(method,status).observe(time.monotonic()-start)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=["serve","schema","worker","migrate"])
    p.add_argument("--config",type=Path,default=Path("/run/tracegraph"))
    p.add_argument("--root",type=Path,default=Path("/cases"))
    p.add_argument("--host",default="127.0.0.1")
    p.add_argument("--port",default=8443,type=int)
    p.add_argument("--tenant-rpm",default=120,type=int)
    args=p.parse_args()
    if args.mode=="schema":
        print(json.dumps(schema(),indent=2))
        return
    home=args.config
    dsn=home/"postgres.dsn"
    db=Cluster(dsn.read_text().strip()) if dsn.is_file() else None
    if db:
        db.migrate()
    if args.mode=="migrate":
        require(db)
        return
    if args.mode=="worker":
        from .cluster import worker
        require(db)
        plan=net._json((home/"backup.json").read_bytes())
        return worker(db,args.root,[Path(s) for s in plan["volumes"]],plan["schedule"])
    providers=home/"providers.json"
    require(providers.is_file() and not providers.is_symlink() and providers.stat().st_size<=262144)
    rules=net._json(providers.read_bytes())
    require(isinstance(rules,dict))
    if rules:
        require(db)
    exporter=None
    if os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        exporter=OTLPSpanExporter()
    telemetry=Telemetry(exporter)
    tls=net.tls(home/"ca.pem",home/"server.pem",home/"server.key",server=True)
    with Gateway((args.host,args.port),args.root,home/"policy.json",tls,db=db,providers=rules,
                 telemetry=telemetry,rpm=args.tenant_rpm) as server:
        server.serve_forever()


if __name__=="__main__":
    main()
