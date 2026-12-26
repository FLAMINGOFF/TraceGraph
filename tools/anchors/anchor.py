"""Detached countersignature for a verified TraceGraph custody receipt."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from tracegraph import proof


def check(ok):
    if not ok:
        raise ValueError("invalid anchor")


def read(path, limit=8192):
    path = Path(path)
    st = path.lstat()
    check(stat.S_ISREG(st.st_mode) and 0 < st.st_size <= limit)
    with path.open("rb") as f:
        data = f.read(limit + 1)
    check(len(data) == st.st_size)
    return data


def save(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def execute(work, *args):
    # Only system tools and the bundled helper. All tool paths below are fixed.
    subprocess.run(args, check=True, timeout=90, cwd=work, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C"})


def tpm_public(work, handle):
    check(re.fullmatch("0x81[0-9A-Fa-f]{6}", handle))
    execute(work, "/usr/bin/tpm2_readpublic", "-T", "device:/dev/tpmrm0", "-c", handle,
            "-f", "pem", "-o", "key.pem")
    execute(work, "/usr/bin/openssl", "pkey", "-pubin", "-in", "key.pem",
            "-outform", "DER", "-out", "public.der")
    return read(work/"public.der")


def message(package, signer, receipt):
    check(re.fullmatch("[a-f0-9]{64}", signer) and re.fullmatch("[a-f0-9]{64}", receipt))
    package = Path(package)
    check(proof.digest(package/"proof.json") == receipt)
    proof.verify(package, signer)
    check(proof.digest(package/"proof.json") == receipt)
    return b"TraceGraph custody receipt v1\n" + receipt.encode("ascii") + b"\n"


def verify(work):
    # Normalize the supplied SubjectPublicKeyInfo to PEM for LibreSSL compatibility.
    execute(work, "/usr/bin/openssl", "pkey", "-pubin", "-inform", "DER", "-in",
            "public.der", "-out", "key.pem")
    execute(work, "/usr/bin/openssl", "dgst", "-sha256", "-verify", "key.pem",
            "-signature", "signature.bin", "payload")


def run(args):
    with tempfile.TemporaryDirectory() as d:
        work = Path(d)
        if args.mode == "tpm-public":
            pub = tpm_public(work, args.handle)
            save(args.public, pub)
            return sha256(pub).hexdigest()
        payload = message(args.package, args.signer, args.receipt)
        check(not Path(args.signature).resolve().is_relative_to(Path(args.package).resolve()))
        save(work/"payload", payload)
        if args.mode == "tpm":
            pub = tpm_public(work, args.handle)
        else:
            pub = read(args.public)
            save(work/"public.der", pub)
        check(sha256(pub).hexdigest() == args.pin)
        if args.mode == "tpm":
            execute(work, "/usr/bin/tpm2_sign", "-T", "device:/dev/tpmrm0", "-c", args.handle,
                    "-g", "sha256", "-s", "rsassa", "-f", "plain",
                    "-o", "signature.bin", "payload")
        elif args.mode == "enclave":
            # Pass a validated reference path, never shell code or a path derived from a receipt.
            st = Path(args.key).lstat()
            check(sys.platform == "darwin" and stat.S_ISREG(st.st_mode)
                  and st.st_uid == os.geteuid() and not st.st_mode & 0o077
                  and st.st_nlink == 1 and 0 < st.st_size < 16384)
            execute(work, "/usr/bin/swift", str(HERE/"Enclave.swift"), "sign",
                    str(Path(args.key).resolve()), args.pin, args.receipt)
        else:
            check(args.mode == "verify")
            save(work/"signature.bin", read(args.signature))
        verify(work)
        if args.mode != "verify":
            save(args.signature, read(work/"signature.bin"))
        return "Verified receipt and detached signature"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    for name in ("tpm-public", "tpm", "enclave", "verify"):
        cmd = commands.add_parser(name)
        if name.startswith("tpm"):
            cmd.add_argument("--handle", required=True)
        if name != "tpm":
            cmd.add_argument("--public", required=True)
        if name == "enclave":
            cmd.add_argument("--key", required=True)
        if name != "tpm-public":
            for flag in ("package", "signer", "receipt", "pin", "signature"):
                cmd.add_argument("--" + flag, required=True)
    try:
        print(run(parser.parse_args()))
        return 0
    except (ValueError, OSError, subprocess.SubprocessError, TypeError, RecursionError):
        print("No verified anchor. Check hardware, key pins, package, tool paths and files.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
