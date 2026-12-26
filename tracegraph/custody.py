"""Local signing key protection and audit-bound evidence package export."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import secrets
import tempfile
import time

from . import cases, locker, proof, report, store


def _key(root, password, user):
    from nacl.exceptions import CryptoError
    from nacl.signing import SigningKey
    keys = Path(root) / ".identities"
    keys.mkdir(mode=0o700, exist_ok=True)
    dest = keys / (sha256(user.encode()).hexdigest() + ".key")
    if keys.is_symlink() or dest.is_symlink():
        raise ValueError("INVALID_KEY")
    if not dest.exists():
        salt = secrets.token_bytes(16)
        box = locker._password_box(password, salt)
        data = salt + bytes(box.encrypt(bytes(SigningKey.generate())))
        with tempfile.TemporaryDirectory(dir=keys) as d:
            tmp = Path(d) / "key"
            with tmp.open("xb") as f:
                os.chmod(tmp, 0o600)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(tmp, dest)
            except FileExistsError:
                pass
    if dest.is_symlink() or not dest.is_file() or dest.stat().st_size != 88:
        raise ValueError("INVALID_KEY")
    blob = dest.read_bytes()
    try:
        return SigningKey(locker._password_box(password, blob[:16]).decrypt(blob[16:]))
    except CryptoError:
        raise ValueError("SIGNING_PASSWORD") from None


def sign(root, identity_root, user, params, record, result, cancelled, brief=None):
    case = record["case_id"]
    sid = record["snapshot_id"]
    folder = Path(params["path"])
    if (not folder.is_dir() or folder.is_symlink() or
            folder.resolve().is_relative_to(Path(identity_root).resolve())):
        raise ValueError("INVALID_EXPORT_LOCATION")
    status = cases.verify(root, case, cancelled)
    source = store.manifest(root, case, sid)
    key = _key(identity_root, params.get("password"), user or "local")
    fingerprint = sha256(bytes(key.verify_key)).hexdigest()
    with tempfile.TemporaryDirectory(dir=folder) as work:
        opt = dict(params, path=work)
        opt.setdefault("formats", ["html", "pdf", "docx"])
        out = report.export(root, opt, record, result, brief=brief)
        sub = Path(work) / out["folder"]
        body = dict(format=proof.FORMAT, run_id=params["run_id"], snapshot_id=sid,
                    signed_at=time.time_ns()//10**6, audit_head=status["head"],
                    manifest_digest=proof.digest(store._snapshot(root, case, sid) / "manifest.json"),
                    sources=sorted({s["sha256"] for s in source["sources"]}),
                    files={p.name: proof.digest(p) for p in sub.iterdir()})
        signature = key.sign(proof.encode(body)).signature
        envelope = dict(public=bytes(key.verify_key).hex(), body=body, signature=signature.hex())
        (sub / "proof.json").write_bytes(proof.encode(envelope))
        proof.verify(sub, fingerprint)
        dest = folder / ("TraceGraph-signed-" + secrets.token_hex(8))
        store._check_cancel(cancelled)
        sub.rename(dest)
    return dict(ok=True, folder=dest.name, fingerprint=fingerprint,
                receipt=proof.digest(dest / "proof.json"))
