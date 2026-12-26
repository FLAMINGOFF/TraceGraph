"""Offline release inventory, signed staging, and detached RFC 3161 timestamp verification."""
from pathlib import Path
from hashlib import sha256
import argparse
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from urllib.parse import quote

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tracegraph import __version__, proof, custody
from tracegraph.updates import stage, require, version


def inventory():
    records={}
    def add(ecosystem,name,version,checksum=None):
        if name and version:
            if ecosystem=="pypi":
                name=re.sub('[-_.]+','-',name).lower()
            key=f"pkg:{ecosystem}/{quote(name,safe='/')}@{quote(version,safe='.')}"
            item=dict(type="library",name=name,version=version,purl=key)
            if checksum:
                item["hashes"]=[dict(alg="SHA-256",content=checksum)]
            records[key]=item
    for f in sorted(ROOT.glob("requirements*.txt")):
        for line in f.read_text().splitlines():
            if "==" in line:
                name,version=line.strip().split("==")
                add("pypi",name.split("[")[0],version)
    npm=json.loads((ROOT/"desktop/package-lock.json").read_bytes())
    for path,spec in npm["packages"].items():
        if path:
            add("npm",spec.get("name",path.rsplit("node_modules/",1)[-1]),spec.get("version"))
    for lock in ("desktop/src-tauri/Cargo.lock","native/segments/Cargo.lock"):
        for lib in tomllib.loads((ROOT/lock).read_text())["package"]:
            if "source" in lib:
                add("cargo",lib["name"],lib["version"],lib.get("checksum"))
    return dict(bomFormat="CycloneDX",specVersion="1.5",version=1,
                metadata=dict(component=dict(type="application",name="TraceGraph",version=__version__)),
                components=[records[k] for k in sorted(records)])


def sign(installer,release,key,valid_until):
    version(release)
    require(installer.stat().st_size<=512*1024**2)
    body=dict(format="TraceGraph.release/1",release=release,expires=valid_until,
              file=installer.name,sha256=proof.digest(installer),size=installer.stat().st_size)
    return proof.encode(dict(body=body,signature=key.sign(proof.encode(body)).signature.hex()))


def stamp(file,token,ca=None):
    """No network. Send only the request to the organization's time service separately."""
    if ca:
        subprocess.run(["openssl","ts","-verify","-in",str(token),"-data",str(file),"-CAfile",str(ca)],
                       stdout=subprocess.DEVNULL,check=True,timeout=60)
    else:
        result=subprocess.run(["openssl","ts","-query","-data",str(file),"-sha256","-cert"],
                              check=True,capture_output=True,timeout=60)
        with token.open("xb") as f:
            f.write(result.stdout)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    sub.add_parser("sbom")
    for k in ("timestamp-request","timestamp-verify"):
        t=sub.add_parser(k)
        t.add_argument("file",type=Path)
        t.add_argument("token",type=Path)
        if k=="timestamp-verify":
            t.add_argument("--ca",type=Path,required=True)
    a=sub.add_parser("sign")
    a.add_argument("--keys",type=Path,required=True)
    a.add_argument("--installer",type=Path,required=True)
    a.add_argument("--release",required=True)
    a.add_argument("--expires",type=int,required=True)
    b=sub.add_parser("stage")
    b.add_argument("--feed",type=Path,required=True)
    b.add_argument("--target",type=Path,required=True)
    b.add_argument("--public",required=True)
    args=p.parse_args()
    if args.command=="sbom":
        print(json.dumps(inventory(),indent=2,sort_keys=True))
    elif args.command=="stage":
        print(json.dumps(stage(args.feed,args.target,args.public,__version__)))
    elif args.command=="sign":
        require(not args.keys.resolve().is_relative_to(ROOT))
        pwd=getpass.getpass("Release key passphrase: ")
        require(pwd==getpass.getpass("Repeat passphrase: "))
        key=custody._key(args.keys,pwd,"release-publisher")
        manifest=sign(args.installer,args.release,key,args.expires)
        with (args.installer.parent/"release.json").open("xb") as f:
            f.write(manifest)
        print("Pin this public key separately",bytes(key.verify_key).hex())
    else:
        stamp(args.file,args.token,getattr(args,"ca",None))


if __name__=="__main__":
    main()
