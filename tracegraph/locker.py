"""Per-case, local multi-user storage. Only authenticated ciphertext is durable."""
from __future__ import annotations

from contextlib import closing, contextmanager
from hashlib import sha256, blake2b
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
import threading
import time

from . import cases, demo, store, vault, pages
from .adapters import canonical

_TIMEOUT = 15 * 60
_SESSIONS = {}
_GUARD = threading.Lock()
ROLES = {"admin", "analyst", "viewer"}
APPROVALS={"tasks","request","decision","gate"}
TEAM = APPROVALS | {"unlock", "lock", "grant", "revoke", "members", "note", "notes"}
ADMIN = {"gate", "grant", "revoke", "members"}
WRITES = {"post", "request","decision","import", "poll", "seal", "sign", "transfer", "export", "note", "knowledge", "annotate", "journal_save"}
READ_ONLY = {"board", "tasks","search", "snapshots", "audit", "manifest", "reconcile", "notes", "members", "review", "journal_list"}
ARCHIVE = re.compile(r"TraceGraph-[0-9a-f]{16}\.tgcase")


def _id(root, case):
    return str((Path(root) / case).resolve())


def _session(root, case, value=None, clear=False):
    key = _id(root, case)
    with _GUARD:
        now = time.monotonic()
        for old in list(_SESSIONS):
            if _SESSIONS[old][0] <= now:
                del _SESSIONS[old]
        if clear:
            _SESSIONS.pop(key, None)
        if value is not None:
            _SESSIONS[key] = (now + _TIMEOUT, value)
        return _SESSIONS.get(key, (None, None))[1]


def _folder(root, case):
    store._case(root, case)
    base = Path(root) / ".protected"
    folder = base / case
    if any(p.is_symlink() for p in (base, folder, folder/"policy.sqlite")):
        raise ValueError("INVALID_CASE")
    return folder


def exists(root, case):
    folder = _folder(root, case)
    dbfile = folder / "policy.sqlite"
    if not dbfile.exists():
        return False
    # An interrupted initial transaction has no committed policy. The original
    # working copy must stay usable until an authenticated conversion succeeds.
    with closing(sqlite3.connect(dbfile, timeout=15)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='policy'").fetchone():
            return False
        return bool(db.execute("SELECT 1 FROM policy WHERE id=1").fetchone())


def _user(value):
    if not isinstance(value, str) or not store.CASE.fullmatch(value):
        raise ValueError("INVALID_USER")
    return value


def _password_box(password, salt):
    from nacl.secret import SecretBox
    return SecretBox(vault._derive(vault._deps()[2], password, salt))


def _member(user, password, role, master):
    from nacl.public import PrivateKey, SealedBox
    _user(user)
    if role not in ROLES:
        raise ValueError("INVALID_ROLE")
    salt = secrets.token_bytes(16)
    key = PrivateKey.generate()
    encrypted = _password_box(password, salt).encrypt(bytes(key))
    return dict(role=role, public=bytes(key.public_key).hex(), salt=salt.hex(),
                secret=bytes(encrypted).hex(), wrapped=SealedBox(key.public_key).encrypt(master).hex())


def _auth(root, case, state, login=None):
    from nacl.exceptions import CryptoError
    from nacl.public import PrivateKey, SealedBox
    from nacl.secret import SecretBox
    session = _session(root, case)
    if login is not None:
        user = _user(login.get("user"))
    elif session:
        user, key = session
    else:
        raise ValueError("CASE_LOCKED")
    try:
        member = state["users"][user]
        if login is not None:
            key = PrivateKey(_password_box(login.get("password"), bytes.fromhex(member["salt"])).decrypt(
                bytes.fromhex(member["secret"])))
        if bytes(key.public_key).hex() != member["public"]:
            raise ValueError()
        master = SealedBox(key).decrypt(bytes.fromhex(member["wrapped"]))
        signed = {k: v for k, v in state.items() if k != "tag"}
        proof = SecretBox(blake2b(b"TraceGraph policy v1", key=master, digest_size=32).digest()).decrypt(bytes.fromhex(state["tag"]))
        if (proof != sha256(canonical(signed).encode()).digest() or state["case"] != case
                or state["version"] != 1 or member["role"] not in ROLES
                or not ARCHIVE.fullmatch(state["file"])):
            raise ValueError()
    except (ValueError, KeyError, TypeError, CryptoError):
        _session(root, case, clear=True)
        raise ValueError("AUTH_FAILED") from None
    return dict(user=user, role=member["role"], key=key, master=master)


@contextmanager
def _transaction(folder, create=False):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    dbpath = folder / "policy.sqlite"
    if not create and not dbpath.is_file():
        raise ValueError("CASE_LOCKED")
    with closing(sqlite3.connect(dbpath, timeout=15)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS policy(id INTEGER PRIMARY KEY, data TEXT)")
        row = db.execute("SELECT data FROM policy WHERE id=1").fetchone()
        if create and row:
            raise ValueError("CASE_EXISTS")
        if not create and not row:
            raise ValueError("PROTECTION_INCOMPLETE")
        yield db, json.loads(row[0]) if row else None


def _scratch():
    # A RAM-backed working directory is preferred. Never place these files in the repository.
    configured = os.getenv("TRACEGRAPH_WORKDIR")
    if configured:
        parent = Path(configured)
        if not parent.is_dir() or parent.is_symlink():
            raise ValueError("INVALID_WORKDIR")
    elif os.name == "posix" and Path("/dev/shm").is_dir() and os.access("/dev/shm", os.W_OK):
        parent = Path("/dev/shm")
    else:
        parent = None
    return tempfile.TemporaryDirectory(prefix="tg-open-", dir=parent)


def _write(db, folder, state, temp, master, cancelled):
    case = state["case"]
    sid = store.current(temp, case)
    result = vault.seal(temp, case, sid, {"path": folder}, cancelled, master=master)
    path = folder / result["folder"]
    changed = state.get("snapshot") != sid or state.get("search") != pages.VERSION
    state.update(file=path.name, updated=time.time_ns() // 1_000_000,
                 digest=store._file_hash(path), snapshot=sid,
                 count=store.manifest(temp, case, sid)["counts"]["events"])
    if changed:
        pages.rebuild(db, temp, state, master, cancelled)
    state.pop("access", None)
    _commit_policy(db, folder, state, master)


def _commit_policy(db, folder, state, master):
    from nacl.secret import SecretBox
    state.pop("tag", None)
    state["tag"] = bytes(SecretBox(blake2b(b"TraceGraph policy v1", key=master, digest_size=32).digest()).encrypt(sha256(canonical(state).encode()).digest())).hex()
    if os.name == "posix":
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    db.execute("INSERT OR REPLACE INTO policy VALUES (1,?)", (canonical(state),))


def _access_rows(state, master):
    """Authenticated policy holds a bounded encrypted journal until the next archive write."""
    from nacl.secret import SecretBox
    if "access" not in state:
        return []
    body = SecretBox(master).decrypt(bytes.fromhex(state["access"]))
    stamp, case, sid, rows = json.loads(body)
    if (stamp, case, sid) != ("access/1", state["case"], state["snapshot"]):
        raise ValueError("PROTECTED_CASE_CHANGED")
    return rows


def _access(db, folder, state, actor, method, cancelled):
    from nacl.secret import SecretBox
    path = folder / state["file"]
    if path.is_symlink() or not path.is_file() or store._file_hash(path) != state["digest"]:
        raise ValueError("PROTECTED_CASE_CHANGED")
    store._check_cancel(cancelled)
    rows = _access_rows(state, actor["master"])
    if len(rows) >= 2048:
        return False
    now = time.time_ns() // 10**6
    rows.append([now, method, actor["user"]])
    journal = canonical(["access/1", state["case"], state["snapshot"], rows]).encode()
    state.update(access=bytes(SecretBox(actor["master"]).encrypt(journal)).hex(), updated=now)
    _commit_policy(db, folder, state, actor["master"])
    return True


def _open(temp, folder, state, master, cancelled):
    path = folder / state["file"]
    if path.is_symlink() or not path.is_file() or store._file_hash(path) != state["digest"]:
        raise ValueError("PROTECTED_CASE_CHANGED")
    vault.restore(temp, state["case"], {"path": path}, cancelled, master=master)
    for at, action, user in _access_rows(state, master):
        cases.record(temp, state["case"], action, state["snapshot"], user=user, recorded_at=at)


def _cleanup(folder, old):
    # Remove only the previous object after the SQLite pointer commit is durable.
    if old and ARCHIVE.fullmatch(old):
        try:
            (folder / old).unlink(missing_ok=True)
        except OSError:
            pass


def listings(root):
    base = root / ".protected"
    if not base.is_dir() or base.is_symlink():
        return []
    out = []
    for folder in base.iterdir():
        case = folder.name
        if not store.CASE.fullmatch(case) or folder.is_symlink() or not (folder / "policy.sqlite").is_file():
            continue
        row = dict(case_id=case, snapshot_id="", count=0, updated=0, protected=True, locked=True)
        try:
            if not exists(root, case):
                continue
            with _transaction(_folder(root, case)) as (_, state):
                row["updated"] = state["updated"]
                if _session(root, case):
                    actor = _auth(root, case, state)
                    row.update(locked=False, user=actor["user"], role=actor["role"],
                               snapshot_id=state["snapshot"], count=state["count"])
        except (OSError, KeyError, TypeError, ValueError, sqlite3.Error):
            pass
        out.append(row)
    return out


def _manage(state, actor, method, params):
    from nacl.public import PublicKey, SealedBox
    members = state["users"]
    if method == "members":
        return {"members": [dict(user=k, role=v["role"]) for k, v in sorted(members.items())]}
    who = _user(params.get("user"))
    if method == "grant":
        if who in members or len(members) >= 128:
            raise ValueError("USER_EXISTS")
        members[who] = _member(who, params.get("password"), params.get("role"), actor["master"])
    else:
        if who not in members or who == actor["user"]:
            raise ValueError("INVALID_USER")
        del members[who]
        state.pop("search", None)
        actor["master"] = secrets.token_bytes(32)
        for m in members.values():
            m["wrapped"] = SealedBox(PublicKey(bytes.fromhex(m["public"]))).encrypt(actor["master"]).hex()
    return {"ok": True}


def _notes(temp, state, actor, method, params):
    case = state["case"]
    path = temp / case / "notes.json"
    notes = json.loads(path.read_bytes()) if path.exists() else []
    if method == "notes":
        return {"notes": notes[::-1]}
    text = params.get("text")
    target, event = params.get("assignee") or "", params.get("event_id") or ""
    if (not isinstance(text, str) or not 1 <= len(text.strip()) <= 2000 or len(notes) >= 10000
            or target and target not in state["users"]):
        raise ValueError("INVALID_NOTE")
    sid = params.get("snapshot_id") or store.current(temp, case)
    if event:
        with closing(store.open_snapshot(temp, case, sid)) as db:
            if not db.execute("SELECT 1 FROM events WHERE id=?", (event,)).fetchone():
                raise ValueError("INVALID_NOTE")
    notes.append(dict(user=actor["user"], at=time.time_ns()//1_000_000, assignee=target,
                      text=text.strip(), event_id=event, snapshot_id=sid))
    path.write_text(canonical(notes), encoding="utf-8")
    return {"ok": True}


def create(root, case, params, cancelled, initialize=None):
    """Round-trip and authenticate the encrypted representation before retiring any working copy."""
    if case.lower() == demo.CASE.lower():
        raise ValueError("DEMO_READ_ONLY")
    user = _user(params.get("user"))
    master = secrets.token_bytes(32)
    state = dict(version=1, case=case, users={user: _member(user, params.get("password"), "admin", master)})
    base = store._case(root, case)
    folder = _folder(root, case)
    if initialize:
        if base.exists():
            raise ValueError("CASE_EXISTS")
    else:
        if params.get("confirm") != case:
            raise ValueError("CONFIRM_CASE")
        sid = store.current(root, case)
        if params.get("snapshot_id", sid) != sid:
            raise ValueError("SNAPSHOT_CHANGED")
        # A partial import or unexpected material must never be discarded by conversion.
        committed = {src["sha256"] for s in cases.history(root, case)["snapshots"]
                     for src in store.manifest(root, case, s["snapshot_id"])["sources"]}
        if (any((base/"stage").glob("*")) or any(p.name not in committed for p in (base/"sources").iterdir())
                or any(p.is_symlink() or (p.is_file() and p.name != "writer.sqlite"
                       and not vault.valid_path(p.relative_to(base).as_posix())) for p in base.rglob("*"))):
            raise ValueError("UNKNOWN_CASE_FILE")
    if exists(root, case):
        raise ValueError("CASE_EXISTS")
    with _scratch() as scratch:
        scratch = Path(scratch)
        temp = scratch if initialize else root
        result = initialize(temp, user) if initialize else {"ok": True}
        with _transaction(folder, create=True) as (db, _):
            cases.record(temp, case, "protect", store.current(temp, case), user=user)
            _write(db, folder, state, temp, master, cancelled)
            check = scratch / ".roundtrip"
            check.mkdir()
            _open(check, folder, state, master, cancelled)
            actor = _auth(root, case, state, params)
        if not initialize:
            cases.remove(root, case, dict(snapshot_id=sid, confirm=case))
        else:
            _session(root, case, (actor["user"], actor["key"]))
    return result


@contextmanager
def opened(root, case, params, method, cancelled):
    folder = _folder(root, case)
    previous = None
    with _transaction(folder) as (db, state):
        actor = _auth(root, case, state, params if method == "unlock" else None)
        if method in ("restore", "remove", "protect"):
            raise ValueError("PROTECTED_CASE")
        if (method in ADMIN and actor["role"] != "admin" or
                method in WRITES and actor["role"] == "viewer"):
            raise ValueError("PERMISSION_DENIED")
        if store._case(root, case).exists():
            raise ValueError("PLAINTEXT_CONFLICT")
        if (method == "search" and state.get("search") == pages.VERSION
                and params.get("snapshot_id") in (None, state["snapshot"])
                and "\0" not in str(params.get("text", ""))):
            archive = folder / state["file"]
            if archive.is_symlink() or not archive.is_file():
                raise ValueError("PROTECTED_CASE_CHANGED")
            actor["page_result"] = pages.search(db, state, actor["master"], params, cancelled)
            yield None, state, actor
            _session(root, case, (actor["user"], actor["key"]))
            return
        if (method in {"unlock", "lock"} and state.get("search") == pages.VERSION
                and _access(db, folder, state, actor, method, cancelled)):
            actor["journaled"] = True
            yield None, state, actor
        else:
            with _scratch() as d:
                temp = Path(d)
                _open(temp, folder, state, actor["master"], cancelled)
                if state.get("gate") and method in ("sign","export"):
                    from .approvals import handle
                    handle(temp,state,actor,method,params)
                yield temp, state, actor
                if method not in READ_ONLY and not actor.get("unchanged"):
                    previous = state["file"]
                    _write(db, folder, state, temp, actor["master"], cancelled)
    _cleanup(folder, previous)
    if method not in ("lock", "poll"):
        _session(root, case, (actor["user"], actor["key"]))


def team_call(temp, state, actor, method, params):
    if actor.get("journaled"):
        return {"ok": True}
    if method in APPROVALS:
        from .approvals import handle
        result=handle(temp,state,actor,method,params)
    elif method in ADMIN:
        result = _manage(state, actor, method, params)
    elif method in ("note", "notes"):
        result = _notes(temp, state, actor, method, params)
    else:
        result = {"ok": True}
    if method not in READ_ONLY:
        value = params.get("user", "") if method in ADMIN else ""
        if method in APPROVALS:
            value=sha256(canonical(result).encode()).hexdigest()
        if method == "note":
            value = sha256(canonical(result).encode() + (temp / state["case"] / "notes.json").read_bytes()).hexdigest()
        cases.record(temp, state["case"], method, store.current(temp, state["case"]),
                     detail=value, user=actor["user"])
    return result
