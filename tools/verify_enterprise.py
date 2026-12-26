"""Test a real, temporary mTLS listener. Set TG_TEST_DSN only for an isolated test database."""
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools.verify_network import _certificates, denied
from tracegraph import gateway, service, team_network as net, organization, cluster


def assertions(home):

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    import jwt
    from lxml import etree
    from signxml import XMLSigner
    now=int(time.time())
    nonce=secrets.token_hex(24)
    cfg=dict(provider="oidc",subject="Analyst",issuer="https://issuer.invalid",
             audience="TraceGraph",key=str(home/"pub.pem"))
    private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    (home/"pub.pem").write_bytes(private.public_key().public_bytes(
        serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
    pin=net.fingerprint(home/"analyst.pem")
    token=jwt.encode(dict(sub="Analyst",iss=cfg["issuer"],aud=cfg["audience"],iat=now,exp=now+90,
                   nonce=nonce,amr=["mfa"],cnf={"x5t#S256":jwt.utils.base64url_encode(bytes.fromhex(pin)).decode()}),
                   private,algorithm="RS256")
    assert organization.confirm(token,cfg,pin,nonce)==now+90
    with denied("NOT_AUTHORIZED"):
        organization.confirm(token,cfg,pin,"0"*48)
    oidc_config=dict(cfg)
    cfg.update(key=str(home/"analyst.pem"),provider="saml",mfa_context="urn:local:mfa",
               recipient="https://recipient.invalid")
    ts=lambda v: datetime.fromtimestamp(now+v,timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    body=f"""<s:Assertion xmlns:s="urn:oasis:names:tc:SAML:2.0:assertion" Version="2.0" IssueInstant="{ts(-1)}" ID="_local">
    <s:Issuer>{cfg["issuer"]}</s:Issuer>
    <s:Subject><s:NameID>Analyst</s:NameID><s:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">
    <s:SubjectConfirmationData Recipient="{cfg["recipient"]}" InResponseTo="{nonce}" NotOnOrAfter="{ts(90)}"/>
    </s:SubjectConfirmation></s:Subject>
    <s:Conditions NotBefore="{ts(-5)}" NotOnOrAfter="{ts(90)}">
    <s:AudienceRestriction><s:Audience>TraceGraph</s:Audience></s:AudienceRestriction></s:Conditions>
    <s:AuthnStatement AuthnInstant="{ts(-5)}"><s:AuthnContext><s:AuthnContextClassRef>urn:local:mfa</s:AuthnContextClassRef></s:AuthnContext></s:AuthnStatement>
    <s:AttributeStatement><s:Attribute Name="urn:tracegraph:client-certificate-sha256"><s:AttributeValue>{pin}</s:AttributeValue></s:Attribute></s:AttributeStatement>
    </s:Assertion>"""
    signed=XMLSigner(signature_algorithm="ecdsa-sha256").sign(etree.fromstring(body.encode()),
          key=(home/"analyst.key").read_bytes(),cert=(home/"analyst.pem").read_bytes(),reference_uri="#_local")
    data=base64.b64encode(etree.tostring(signed)).decode()
    assert organization.confirm(data,cfg,pin,nonce)==now+90
    with denied("NOT_AUTHORIZED"):
        organization.confirm(data,dict(cfg,audience="Other"),pin,nonce)
    print("PASS signed OIDC and SAML assertion profiles, wrong nonce and audience rejected")
    def issue(cert,challenge):
        return jwt.encode(dict(sub="Analyst",iss=oidc_config["issuer"],aud=oidc_config["audience"],
            iat=now,exp=now+90,nonce=challenge,amr=["mfa"],
            cnf={"x5t#S256":jwt.utils.base64url_encode(bytes.fromhex(cert)).decode()}),
            private,algorithm="RS256")
    return oidc_config,issue


def database(dsn):
    db=cluster.Cluster(dsn)
    assert db.migrate()==db.migrate()==2
    pin=secrets.token_hex(32)
    nonce=db.issue(pin)
    assert not db.consume("0"*64,nonce)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(lambda _:db.consume(pin,nonce),range(4)))==1
    item=secrets.token_hex(16)
    db.schedule(item)
    assert db.claim("primary",1)==(item,1)
    assert db.claim("standby") is None
    time.sleep(1.1)
    assert db.claim("standby")== (item,2)
    assert not db.finish(item,"primary",1)
    assert db.finish(item,"standby",2)
    db.log(pin,"review","ok")
    import psycopg
    try:
        with db.connect() as conn:
            conn.execute("UPDATE tg_receipt SET outcome='test' WHERE actor=%s",(pin,))
    except psycopg.errors.RaiseException:
        pass
    else:
        raise RuntimeError("receipt not protected")
    print("PASS PostgreSQL migrations, atomic challenges, standby job recovery and late writer rejection")
    return db


def check(home,db):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    _certificates(home)
    broker,issue=assertions(home)
    root=home/"tenants"/"org"
    root.mkdir(parents=True,mode=0o700)
    case="Example"
    password=secrets.token_urlsafe(30)
    service.dispatch(root,"import",dict(case_id=case,user="Admin",password=password,parquet=False,
                         path=ROOT/"fixtures/01_backward/events.jsonl",kind="replay"))
    path=home/"policy.json"
    pin=net.fingerprint(home/"reader.pem")
    path.write_text(json.dumps(dict(version=2,members=[dict(sha256=pin,tenant="org",case_id=case,
                       user="Admin",until=int(time.time())+300,methods=["search","trace"])])))
    tls=net.tls(home/"ca.pem",home/"server.pem",home/"server.key",server=True)
    collector=InMemorySpanExporter()
    telemetry=gateway.Telemetry(collector)
    with gateway.Gateway(("127.0.0.1",0),home,path,tls,db=db,telemetry=telemetry) as server:
        t=threading.Thread(target=server.serve_forever,daemon=True)
        t.start()
        try:
            sdk=gateway.SDK(*server.server_address,home/"ca.pem",home/"reader.pem",home/"reader.key")
            assert sdk.request("/health")["ok"]
            assert sdk.request("/v1/session")["methods"]==["search","trace"]
            from contextlib import closing
            with closing(gateway.HTTPSConnection(*server.server_address,context=sdk.context)) as client:
                client.request("GET","/")
                response=client.getresponse()
                assert response.status==200 and "nonce-" in response.getheader("Content-Security-Policy")
                body=response.read()
                assert b"/v1/session" in body and password.encode() not in body
            print("PASS private console via authenticated TLS")
            assert "/v1/trace" in sdk.request("/v1/openapi.json")["paths"]
            assert sdk.call("search",password)["total"]==5
            assert len(sdk.call("trace",password,seed="e5")["events"])==3
            with denied("NOT_AUTHORIZED"):
                sdk.call("note",password,text="Not allowed")
            with denied("NOT_AUTHORIZED"):
                sdk.call("search",password,case_id="Example")
            if db:
                server.providers={pin:broker}
                with denied("NOT_AUTHORIZED"):
                    sdk.call("search",password)
                nonce=sdk.request("/v1/challenge",{})["nonce"]
                ticket=issue(pin,nonce)
                assert sdk.call("search",password,assertion=ticket,nonce=nonce)["total"]==5
                with denied("NOT_AUTHORIZED"):
                    sdk.call("search",password,assertion=ticket,nonce=nonce)
                print("PASS end-to-end broker, pinned certificate, one-time challenge and required assertion")
            path.write_text('{"version":2,"members":[]}')
            with denied("NOT_AUTHORIZED"):
                sdk.call("search",password)
        finally:
            server.shutdown()
            t.join()
            telemetry.provider.shutdown()
    metrics=telemetry.scrape()
    assert b"tracegraph_call_seconds_count" in metrics and password.encode() not in metrics
    assert [s.name for s in collector.get_finished_spans()]==["search","trace"]+(["search"] if db else [])
    print("PASS live mTLS REST, client, OpenAPI, policy reload, Prometheus and OpenTelemetry spans")


if __name__=="__main__":
    os.environ["OTEL_TRACES_SAMPLER"]="always_on"
    dsn=os.getenv("TG_TEST_DSN")
    with tempfile.TemporaryDirectory() as temp:
        check(Path(temp),database(dsn) if dsn else None)
