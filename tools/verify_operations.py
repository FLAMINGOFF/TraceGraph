"""Hardware-independent, synthetic contract checks for optional deployments."""
import argparse
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tracegraph import cli, store, telemetry, federation, service, team_network as net
from tracegraph.analytics_index import Index, walk
from tools import verify_network, release_guard, build_cli


def key_roundtrip(home):
    """Use an ephemeral software credential for API interoperability only."""
    from fido2.cose import EdDSA
    from fido2.webauthn import (AttestedCredentialData, AuthenticatorData, CollectedClientData,
                              AuthenticationResponse, AuthenticatorAssertionResponse)
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key=Ed25519PrivateKey.generate()
    cred=AttestedCredentialData.create(bytes(16),secrets.token_bytes(32),
                                      EdDSA.from_cryptography_key(key.public_key()))
    pub=home/"public.bin"
    pub.write_bytes(cred)
    def approve(options):
        data=CollectedClientData.create("webauthn.get",options["publicKey"]["challenge"],federation.ORIGIN)
        auth=AuthenticatorData.create(sha256(federation.RP.encode()).digest(),
                                      AuthenticatorData.FLAG.UP|AuthenticatorData.FLAG.UV,1)
        response=AuthenticatorAssertionResponse(client_data=data,authenticator_data=auth,
                                              signature=key.sign(bytes(auth)+data.hash))
        return dict(AuthenticationResponse(raw_id=cred.credential_id,response=response))
    opts,check=federation.begin(pub,federation.document(pub))
    answer=approve(opts)
    check(answer)
    print("PASS FIDO2 software credential and detached document confirmation")
    return pub,approve


def tenants(home,pub,approve):
    verify_network._certificates(home)
    base=home/"org"
    pin=net.fingerprint(home/"reader.pem")
    pw=secrets.token_urlsafe(24)
    for tenant,source in (("teamone","01_backward"),("teamtwo","01_backward")):
        root=base/"tenants"/tenant
        service.dispatch(root,"import",dict(kind="replay",case_id="Lab",user="Lead",password=pw,
                         path=ROOT/"fixtures"/source/"events.jsonl",parquet=False))
        service.dispatch(root,"note",dict(case_id="Lab",text=tenant))
    rule=dict(case_id="Lab",user="Lead",sha256=pin,tenant="teamone",methods=["notes"],
              until=int(time.time())+300,credential=str(pub.absolute()))
    path=home/"policy.json"
    def write():
        path.write_text(json.dumps(dict(version=2,members=[rule])))
    write()
    def tls(name):
        return net.tls(home/"ca.pem",home/(name+".pem"),home/(name+".key"),server=name=="server")
    with net.TeamServer(("127.0.0.1",0),base,path,tls("server")) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            with net.connection(*server.server_address,tls("reader"),net.fingerprint(home/"server.pem"),
                                "Lab","Lead",lambda:pw,fido=approve) as query:
                assert query("notes")["notes"][0]["text"]=="teamone"
                with verify_network.denied("REQUEST_DENIED"):
                    query("search")
                rule["tenant"]="teamtwo"
                write()
                with verify_network.denied("NOT_AUTHORIZED"):
                    query("notes")
        finally:
            server.shutdown()
            thread.join(5)
    print("PASS simultaneous tenant names, fresh FIDO2 challenge, policy scoping and revocation")


def observability(home):
    req=BytesIO(json.dumps(dict(protocol=1,request_id=1,method="cases",
                                params={"private":"must-never-be-logged"})).encode()+b"\n")
    res=BytesIO()
    with closing(telemetry.Measurements(home)) as measurements:
        cli.serve(home/"trace",req,res,measurements)
    raw=next(home.glob("metrics-*.json")).read_text()
    assert "tracegraph.duration" in raw and "tracegraph.requests" in raw
    assert "must-never-be-logged" not in raw and str(home) not in raw
    print("PASS OpenTelemetry local counters and identifier exclusion")


def delivery(home):
    from nacl.signing import SigningKey
    feed,target=home/"feed",home/"staging"
    feed.mkdir()
    target.mkdir()
    installer=feed/"TraceGraph_4.0.1_amd64.deb"
    installer.write_bytes(b"synthetic test file")
    signing=SigningKey.generate()
    public=bytes(signing.verify_key).hex()
    manifest=release_guard.sign(installer,"4.0.1",signing,int(time.time())+60)
    (feed/"release.json").write_bytes(manifest)
    assert release_guard.stage(feed,target,public,"4.0.0")["sha256"]==store._file_hash(installer)
    (target/installer.name).unlink()
    for version in ("4.0.1","4.0.0"):
        if version=="4.0.0":
            installer.write_bytes(b"altered sample file")
        try:
            release_guard.stage(feed,target,public,version)
        except ValueError:
            pass
        else:
            raise AssertionError("expected staging to stop")
    release_guard.stamp(installer,home/"test.tsq")
    assert (home/"test.tsq").stat().st_size>0
    build_cli.build(home/"one.pyz")
    build_cli.build(home/"two.pyz")
    assert store._file_hash(home/"one.pyz")==store._file_hash(home/"two.pyz")
    assert len(release_guard.inventory()["components"])>0
    print("PASS signed staging, rollback refusal, RFC3161 request, SBOM and deterministic CLI")


def acceleration(home,binary):
    path=home/"test.csr"
    subprocess.run([binary,"generate",path,"10000"],check=True)
    with closing(Index(path,mapped=True)) as index:
        for seed in [0,1,2345,9997,9999]:
            for strict in [0,1]:
                result=json.loads(subprocess.check_output([binary,"walk",path,str(seed),"6",str(strict)]))
                nodes,links,limited=walk(index,seed,strict=bool(strict))
                assert result==dict(nodes=nodes,links=len(links),limited=limited)
    print("PASS Rust and Python mapped topology parity")


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("Verification requires assertions")
    parser=argparse.ArgumentParser()
    parser.add_argument("--native",type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        home=Path(temp)
        pub,client=key_roundtrip(home)
        tenants(home,pub,client)
        observability(home)
        delivery(home)
        if args.native:
            acceleration(home,args.native.resolve())
