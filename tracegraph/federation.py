"""Optional organization policy, certificate-bound identity assertions and FIDO2 user verification."""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import warnings

from . import store

RP="tracegraph.invalid"
ORIGIN="https://"+RP


def require(ok):
    if not ok:
        raise ValueError("NOT_AUTHORIZED")


def rule(row, methods):
    """Validate a version 2 member. All locations come from the trusted server policy."""
    fields={"sha256","case_id","user","tenant","until","methods"}
    require(fields<=row.keys()<=fields|{"sso","credential"})
    require(isinstance(row["tenant"],str) and re.fullmatch("[a-z][a-z0-9_-]{0,39}",row["tenant"])
            and not store.RESERVED.fullmatch(row["tenant"]))
    require(type(row["until"]) is int and row["until"]>0 and isinstance(row["methods"],list)
            and row["methods"] and set(row["methods"])<=set(methods))
    if "sso" in row:
        opts=row["sso"]
        require(isinstance(opts,dict) and set(opts)=={"issuer","audience","subject","key"}
                and all(isinstance(v,str) and v and len(v)<1024 for v in opts.values())
                and opts["issuer"].startswith("https://") and Path(opts["key"]).is_absolute())
    if "credential" in row:
        require(isinstance(row["credential"],str) and Path(row["credential"]).is_absolute())
    return row


def tenant_root(base,name):
    require(re.fullmatch("[a-z][a-z0-9_-]{0,39}",name) and not store.RESERVED.fullmatch(name))
    base=Path(base).resolve(strict=True)
    parent=base/"tenants"
    root=parent/name
    require(not parent.is_symlink() and not root.is_symlink() and root.is_dir()
            and root.resolve()==root)
    return root


def _local(path):
    path=Path(path)
    require(path.is_file() and not path.is_symlink() and 0<path.stat().st_size<=32768)
    return path.read_bytes()


def token_expiry(token, cfg, pin):
    """Accept only preconfigured IdP assertions with an mTLS certificate confirmation."""
    try:
        import jwt
        from jwt.utils import base64url_encode
        require(isinstance(token,str) and 0<len(token)<=12000)
        claims=jwt.decode(token, _local(cfg["key"]), algorithms=["RS256"],
                          audience=cfg["audience"], issuer=cfg["issuer"], subject=cfg["subject"],
                          options=dict(require=["exp","iat","nbf","sub","aud","iss","cnf","amr"],
                                       strict_aud=True))
        require(isinstance(claims["amr"],list) and "mfa" in claims["amr"])
        require(claims["cnf"]["x5t#S256"]==base64url_encode(bytes.fromhex(pin)).decode("ascii"))
        require(type(claims["exp"]) is int and type(claims["iat"]) is int
                and 0<claims["exp"]-claims["iat"]<=3600)
        return claims["exp"]
    except Exception:
        raise ValueError("NOT_AUTHORIZED") from None


def server():
    from fido2.server import Fido2Server, reject_cross_origin
    from fido2.webauthn import PublicKeyCredentialRpEntity
    return Fido2Server(PublicKeyCredentialRpEntity(id=RP,name="TraceGraph"),
                       verify_origin=lambda origin:origin==ORIGIN, verify_top_origin=reject_cross_origin)


@contextmanager
def key_client():
    from fido2.hid import CtapHidDevice
    from fido2.client import Fido2Client, DefaultClientDataCollector, UserInteraction
    class Prompt(UserInteraction):
        def request_pin(self,permissions,rp_id):
            require(rp_id in (RP,None))
            with warnings.catch_warnings():
                warnings.simplefilter("error",getpass.GetPassWarning)
                return getpass.getpass("Security key PIN: ")

        def prompt_up(self):
            print("Touch the selected security key.",file=sys.stderr)
    device=next(CtapHidDevice.list_devices(),None)
    if device is None:
        raise ValueError("NO_FIDO_DEVICE")
    with device:
        yield Fido2Client(device,DefaultClientDataCollector(ORIGIN),user_interaction=Prompt())


def enroll():
    from fido2.webauthn import PublicKeyCredentialUserEntity
    srv=server()
    start,state=srv.register_begin(PublicKeyCredentialUserEntity(
        id=os.urandom(32),name="TraceGraph",display_name="TraceGraph"),user_verification="required")
    with key_client() as client:
        created=client.make_credential(start.public_key)
    data=srv.register_complete(state,created)
    return bytes(data.credential_data)


def begin(path,challenge=None):
    from fido2.webauthn import AttestedCredentialData
    srv=server()
    credential=AttestedCredentialData(_local(path))
    opts,state=srv.authenticate_begin([credential],user_verification="required",challenge=challenge)
    def verify(answer):
        try:
            srv.authenticate_complete(state,[credential],answer)
        except Exception:
            raise ValueError("NOT_AUTHORIZED") from None
    return dict(opts),verify


def respond(request):
    from fido2.webauthn import CredentialRequestOptions
    opts=CredentialRequestOptions.from_dict(request).public_key
    require(opts.rp_id==RP and opts.user_verification=="required")
    with key_client() as client:
        return dict(client.get_assertion(opts).get_response(0))


def document(path):
    h=hashlib.sha256(b"TraceGraph evidence approval v1\0")
    with Path(path).open("rb") as f:
        while block:=f.read(1024*1024):
            h.update(block)
    return h.digest()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=["enroll","endorse","verify"])
    p.add_argument("--public",type=Path,required=True)
    p.add_argument("--document",type=Path)
    p.add_argument("--assertion",type=Path)
    args=p.parse_args()
    if args.command=="enroll":
        raw=enroll()
        with args.public.open("xb") as f:
            f.write(raw)
    else:
        require(args.document and args.assertion)
        before=document(args.document)
        opts,verify=begin(args.public,before)
        response=respond(opts) if args.command=="endorse" else json.loads(_local(args.assertion))
        verify(response)
        require(document(args.document)==before)
        if args.command=="endorse":
            with args.assertion.open("x",encoding="utf8") as f:
                json.dump(response,f)
    print(json.dumps(dict(ok=True,public_sha256=store._file_hash(args.public))))


if __name__=="__main__":
    main()
