"""Local, custodian-operated field projections and budgeted event counts."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import sys
import time

from nacl.exceptions import CryptoError
from nacl.public import PrivateKey, PublicKey, SealedBox
from nacl.signing import SigningKey, VerifyKey

from .adapters import canonical
from .store import _strict_object


def _validate(ok, code="INVALID_INPUT"):
    if not ok:
        raise ValueError(code)


def _private(path, *, directory=False):
    st = Path(path).lstat()
    _validate(stat.S_ISDIR(st.st_mode) if directory else
              stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "UNSAFE_PATH")
    if os.name == "posix":
        _validate(st.st_uid == os.geteuid() and not st.st_mode & 0o077, "PRIVATE_MODE_REQUIRED")


def _create(path, content):
    path = Path(path)
    _private(path.parent, directory=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(content)
        out.flush()
        os.fsync(out.fileno())


def _key(path, kind):
    _private(path)
    with open(path, "rb") as fp:
        blob = fp.read(64)
    prefix = b"TG5:" + kind.encode() + b"\n"
    _validate(blob.startswith(prefix) and len(blob) == len(prefix) + 32, "INVALID_KEY")
    return (SigningKey if kind == "owner" else PrivateKey)(blob[len(prefix):])


def keygen(path, kind):
    _validate(kind in ("owner", "reader"))
    key = SigningKey.generate() if kind == "owner" else PrivateKey.generate()
    _create(path, b"TG5:" + kind.encode() + b"\n" + bytes(key))
    public = key.verify_key if kind == "owner" else key.public_key
    return {"kind": kind, "public": bytes(public).hex()}


def _public(value):
    _validate(re.fullmatch("[0-9a-f]{64}", value), "INVALID_PUBLIC_KEY")
    return bytes.fromhex(value)


def _rows(source):
    _validate(stat.S_ISREG(Path(source).lstat().st_mode), "REGULAR_FILE_REQUIRED")
    with open(source, "rb") as fp:
        data = fp.read(8_388_609)
    _validate(len(data) <= 8_388_608, "SOURCE_LIMIT")
    for line in data.splitlines():
        if line.strip():
            row = json.loads(line.decode("utf-8"), object_pairs_hook=_strict_object)
            _validate(isinstance(row, dict))
            canonical(row).encode()
            yield row


def _open(path):
    path = Path(path)
    _private(path.parent, directory=True)
    _private(path)
    for suffix in ("-journal", "-wal", "-shm"):
        _validate(not Path(str(path) + suffix).is_symlink(), "UNSAFE_PATH")
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, timeout=15)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA secure_delete=ON")
    db.execute("PRAGMA synchronous=FULL")
    return db


def init(db, owner, budget):
    _validate(type(budget) is int and 10 <= budget <= 10000)
    public = bytes(_key(owner, "owner").verify_key)
    _create(db, b"")
    with closing(_open(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("PRAGMA application_id=0x54474635")
        con.execute("CREATE TABLE budget(owner BLOB, cap INTEGER, spent INTEGER)")
        con.execute("INSERT INTO budget VALUES (?,?,0)", (public, budget))
        con.execute("CREATE TABLE derivatives(id TEXT PRIMARY KEY, expires INTEGER, signed BLOB)")
    return {"public": public.hex(), "remaining_milli": budget}


@contextmanager
def _transaction(db, public):
    with closing(_open(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        _validate(con.execute("PRAGMA application_id").fetchone()[0] == 0x54474635, "WRONG_DATABASE")
        row = con.execute("SELECT owner,cap,spent FROM budget").fetchall()
        _validate(len(row) == 1 and row[0][0] == public, "WRONG_OWNER")
        yield con, row[0][1] - row[0][2]


def _roles(grants):
    _validate(1 <= len(grants) <= 16)
    roles = {}
    for name, public, fields in grants:
        _validate(re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,31}", name) and name not in roles)
        fields = fields.split(",")
        _validate(1 <= len(fields) <= 64 and len(set(fields)) == len(fields))
        _validate(all(re.fullmatch("[A-Za-z0-9_.-]{1,128}", f) for f in fields))
        _validate(all(existing["public"] != public for existing in roles.values()))
        _public(public)
        roles[name] = {"public": public, "fields": fields}
    return roles


def seal(db, owner, source, grants, ttl_hours):
    """Only selected scalar cells are copied. The signed document binds their positions."""
    _validate(type(ttl_hours) is int and 1 <= ttl_hours <= 8760)
    signer = _key(owner, "owner")
    roles = _roles(grants)
    boxes = {name: SealedBox(PublicKey(_public(r["public"]))) for name, r in roles.items()}
    artifact = secrets.token_hex(16)
    rows, cells, size = [], 0, 0
    for row in _rows(source):
        _validate(len(rows) < 20000, "PROJECTION_LIMIT")
        projected = {}
        for role, policy in roles.items():
            fields = {}
            for field in policy["fields"]:
                if field not in row:
                    continue
                value = row[field]
                _validate(not isinstance(value, (list, dict)), "SCALAR_REQUIRED")
                raw = canonical(value).encode()
                size += len(raw)
                cells += 1
                _validate(cells <= 40000 and size <= 8_388_608, "PROJECTION_LIMIT")
                fields[field] = boxes[role].encrypt(raw).hex()
            projected[role] = fields
        rows.append(projected)
    _validate(cells, "EMPTY_PROJECTION")
    expires = int(time.time()) + ttl_hours * 3600
    body = {"schema": "tg.fields/1", "id": artifact, "expires": expires,
            "roles": roles, "rows": rows}
    signed = bytes(signer.sign(canonical(body).encode()))
    with _transaction(db, bytes(signer.verify_key)) as (con, _):
        con.execute("INSERT INTO derivatives VALUES(?,?,?)", (artifact, expires, signed))
    return {"id": artifact, "expires": expires}


def reveal(db, trust, artifact, role, reader, out):
    """Verify a pinned owner and role key before writing a fresh private JSONL file."""
    _validate(re.fullmatch("[0-9a-f]{32}", artifact))
    _validate(Path(out).suffix == ".jsonl", "JSONL_OUTPUT_REQUIRED")
    key = _key(reader, "reader")
    public = _public(trust)
    with _transaction(db, public) as (con, _):
        record = con.execute("SELECT signed FROM derivatives WHERE id=?", (artifact,)).fetchone()
        _validate(record, "NOT_FOUND")
        body = json.loads(VerifyKey(public).verify(record[0]))
        _validate(body["schema"] == "tg.fields/1" and body["id"] == artifact)
        policy = body["roles"].get(role)
        _validate(policy and policy["public"] == bytes(key.public_key).hex(), "WRONG_READER")
        box = SealedBox(key)
        lines = []
        for row in body["rows"]:
            fields = row[role]
            _validate(fields.keys() <= set(policy["fields"]))
            data = {k: json.loads(box.decrypt(bytes.fromhex(v))) for k, v in fields.items()}
            lines.append(canonical(data).encode() + b"\n")
        _validate(time.time() < body["expires"], "EXPIRED")
        _create(out, b"".join(lines))
    return {"id": artifact, "role": role, "rows": len(lines)}


def erase(db, owner, artifact=None):
    """Delete only generated projections, never source files or the budget."""
    public = bytes(_key(owner, "owner").verify_key)
    with _transaction(db, public) as (con, remaining):
        if artifact is None:
            cur = con.execute("DELETE FROM derivatives WHERE expires<=?", (int(time.time()),))
        else:
            _validate(re.fullmatch("[0-9a-f]{32}", artifact))
            cur = con.execute("DELETE FROM derivatives WHERE id=?", (artifact,))
        return {"erased": cur.rowcount, "remaining_milli": remaining}


def _geometric(milli):
    # Exact integer sampler. P(G>=k) = (1000 / (1000 + milli)) ** k.
    n = 0
    while secrets.randbelow(1000 + milli) < 1000:
        n += 1
    return n


def count(db, owner, source, field, value, milli):
    """One add/remove-one-row equality count with a single shared spending cap."""
    _validate(type(milli) is int and 10 <= milli <= 1000)
    _validate(isinstance(value, str) and isinstance(field, str) and field)
    public = bytes(_key(owner, "owner").verify_key)
    with _transaction(db, public) as (con, remaining):
        _validate(remaining >= milli, "BUDGET_EXCEEDED")
        total = sum(row.get(field) == value for row in _rows(source))
        noisy = max(0, total + _geometric(milli) - _geometric(milli))
        con.execute("UPDATE budget SET spent=spent+?", (milli,))
    return {"noisy_count": noisy, "unit": "row", "epsilon_milli": milli,
            "remaining_milli": remaining - milli}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("keygen", "init", "seal", "reveal", "count", "erase", "purge"):
        sub = actions.add_parser(action)
        if action == "keygen":
            sub.add_argument("--kind", choices=("owner", "reader"), required=True)
            sub.add_argument("--key", required=True)
            continue
        sub.add_argument("--db", required=True)
        if action == "reveal":
            for name in ("trust", "reader", "role", "out"):
                sub.add_argument("--" + name, required=True)
        else:
            sub.add_argument("--owner", required=True)
        if action in ("reveal", "erase"):
            sub.add_argument("--id", dest="artifact", required=True)
        if action in ("seal", "count"):
            sub.add_argument("--source", required=True)
        if action == "init":
            sub.add_argument("--budget", required=True, type=int, help="total milli-epsilon")
        if action == "seal":
            sub.add_argument("--grant", dest="grants", nargs=3, action="append",
                             metavar=("ROLE", "PUBLIC_HEX", "FIELDS"), required=True)
            sub.add_argument("--ttl-hours", type=int, required=True)
        if action == "count":
            sub.add_argument("--field", required=True)
            sub.add_argument("--value", required=True)
            sub.add_argument("--milli", type=int, required=True)
    args = vars(parser.parse_args(argv))
    action = args.pop("action")
    try:
        if action == "keygen":
            response = keygen(args["key"], args["kind"])
        else:
            handler = {"init": init, "seal": seal, "reveal": reveal, "count": count,
                       "erase": erase, "purge": erase}[action]
            response = handler(**args)
        print(canonical(response))
        return 0
    except (CryptoError, sqlite3.Error, OSError, ValueError, TypeError, KeyError, RecursionError):
        print("Operation rejected. Check private paths, keys, policy, TTL and budget.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
