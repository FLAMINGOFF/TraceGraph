"""Independent verification of an Ed25519-signed evidence receipt and every exported byte."""
from __future__ import annotations

from hashlib import file_digest, sha256
import json
from pathlib import Path
import re

REQUIRED = {"query.json", "report.md", "evidence.json", "checksums.json"}
OPTIONAL = {"report.pdf", "report.docx", "report.html", "brief.zh.md", "brief.en.md"}
FORMAT = "tracegraph.proof/1"


def digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("INVALID_PACKAGE")
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":")).encode("ascii")


def verify(folder, fingerprint=None, originals=()):
    from nacl.exceptions import BadSignatureError
    from nacl.signing import VerifyKey
    folder = Path(folder)
    try:
        file = folder / "proof.json"
        if (folder.is_symlink() or not folder.is_dir() or file.is_symlink()
                or not file.is_file() or file.stat().st_size > 16*1024**2):
            raise ValueError()
        raw = file.read_bytes()
        obj = json.loads(raw)
        if encode(obj) != raw or set(obj) != {"public", "body", "signature"}:
            raise ValueError()
        body = obj["body"]
        key = VerifyKey(bytes.fromhex(obj["public"]))
        key.verify(encode(body), bytes.fromhex(obj["signature"]))
        name = sha256(bytes(key)).hexdigest()
        files = body["files"]
        if (body["format"] != FORMAT or not isinstance(files, dict)
                or not REQUIRED <= set(files) <= REQUIRED | OPTIONAL
                or set(files) | {"proof.json"} != {p.name for p in folder.iterdir()}):
            raise ValueError()
        if any(digest(folder / f) != expected for f, expected in files.items()):
            raise ValueError()
        if any(digest(Path(p)) not in body["sources"] for p in originals):
            raise ValueError()
    except (ValueError, BadSignatureError, KeyError, TypeError, AttributeError, RecursionError, OSError):
        raise ValueError("INVALID_PACKAGE") from None
    if fingerprint and (not isinstance(fingerprint, str)
            or not re.fullmatch("[0-9a-fA-F]{64}", fingerprint) or fingerprint.lower() != name):
        raise ValueError("SIGNER_MISMATCH")
    return dict(verified=True, trusted=bool(fingerprint), fingerprint=name,
                files=len(files), checked_sources=len(originals), signed_at=body["signed_at"],
                audit_head=body["audit_head"], snapshot_id=body["snapshot_id"], run_id=body["run_id"])
