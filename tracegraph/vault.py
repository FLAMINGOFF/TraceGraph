"""Password-protected archives of committed case data only, via libsodium secretstream."""
from __future__ import annotations

import json
import os
import re
import secrets
import struct
import tempfile
from pathlib import Path

from . import cases, store
from .adapters import canonical

MAGIC = b"TGCASE\x01"
CHUNK = 1024 * 1024
MAX_TOTAL = 128 * 1024**3
HASH = r"[0-9a-f]{64}"
PART = r"events/day=\d{4}-\d\d-\d\d/bucket=[0-9a-f]/part-\d+-\d+\.parquet"
SAFE = re.compile(rf"HEAD|(?:rules7|revisions7|board7|memory7|council7)\.json|operations\.json|notes\.json|decisions\.json|labels\.json|notebooks\.json|knowledge\.json|audit\.sqlite|sources/{HASH}|runs/{HASH}\.json|"
                  rf"snapshots/{HASH}/(?:manifest\.json|index\.sqlite|{PART})")


def valid_path(path):
    return bool(SAFE.fullmatch(path))


def _deps():
    try:
        from nacl import bindings, exceptions, pwhash
    except ImportError:
        raise ValueError('INSTALL_PYNACL') from None
    return bindings, exceptions, pwhash.argon2id


def _derive(pwhash, password, salt):
    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        raise ValueError('PASSWORD_LENGTH')
    # Parameters are fixed by file format v1, never supplied by an imported file.
    return pwhash.kdf(32, password.encode(), salt, opslimit=3, memlimit=64*1024**2)


def _stream():
    from nacl.bindings import crypto_secretstream as api
    return api.crypto_secretstream_xchacha20poly1305_state()


def seal(root, case, sid, params, cancelled, *, master=None):
    b, _, kdf = _deps()
    folder = Path(params['path'])
    if not folder.is_dir() or folder.is_symlink() or (master is None and folder.resolve().is_relative_to(root.resolve())):
        raise ValueError('INVALID_EXPORT_LOCATION')
    base = store._case(root, case)
    if store.current(root, case) != sid:
        raise ValueError("ARCHIVE_CURRENT_ONLY")
    salt = secrets.token_bytes(kdf.SALTBYTES)
    key = master if master is not None else _derive(kdf, params.get('password'), salt)
    state = _stream()
    header = b.crypto_secretstream_xchacha20poly1305_init_push(state, key)
    dest = folder / ("TraceGraph-"+secrets.token_hex(8)+".tgcase")
    with store._writer(base), tempfile.TemporaryDirectory(dir=folder) as tmp:
        cases.verify(root, case, cancelled)
        if store.current(root, case) != sid:
            raise ValueError("ARCHIVE_CURRENT_ONLY")
        sources = set()
        for snap in cases.history(root, case)['snapshots']:
            info = store.manifest(root, case, snap['snapshot_id'])
            sources.update(s['sha256'] for s in info['sources'])
        files = []
        total = 0
        for p in sorted(base.rglob("*")):
            rel = p.relative_to(base).as_posix()
            if p.is_symlink():
                raise ValueError('INVALID_CASE')
            if p.parent == base/"sources" and p.name not in sources:
                continue
            if p.is_file() and valid_path(rel):
                total += p.stat().st_size
                files.append((rel,p))
        if total > MAX_TOTAL or len(files)>500_000:
            raise ValueError("ARCHIVE_LIMIT")
        stage = Path(tmp)/"archive"
        with stage.open("xb") as out:
            out.write(MAGIC+salt+header)

            def emit(message, tag=0):
                blob = b.crypto_secretstream_xchacha20poly1305_push(state, message, MAGIC, tag)
                out.write(struct.pack(">I",len(blob)))
                out.write(blob)

            emit(canonical([case, sid, len(files), total]).encode())
            for name, p in files:
                emit(canonical([name,p.stat().st_size]).encode())
                with p.open("rb") as inp:
                    while chunk := inp.read(CHUNK):
                        store._check_cancel(cancelled)
                        emit(chunk)
            emit(b'', b.crypto_secretstream_xchacha20poly1305_TAG_FINAL)
            out.flush()
            os.fsync(out.fileno())
        store._check_cancel(cancelled)
        if dest.exists():
            raise ValueError("EXPORT_EXISTS")
        stage.rename(dest)
    return dict(ok=True, folder=dest.name, files=len(files))


def restore(root, case, params, cancelled, *, master=None):
    b, err, kdf = _deps()
    dest = store._case(root, case)
    src = Path(params['path'])
    if dest.exists():
        raise ValueError('CASE_EXISTS')
    if not src.is_file() or src.is_symlink():
        raise ValueError('INVALID_SOURCE')
    with tempfile.TemporaryDirectory(dir=root) as tmp, src.open('rb') as inp:
        root_tmp = Path(tmp)
        base = root_tmp / case
        base.mkdir(mode=0o700)
        def read(n):
            data = inp.read(n)
            if len(data) != n:
                raise ValueError("ARCHIVE_INVALID")
            return data

        if read(len(MAGIC)) != MAGIC:
            raise ValueError("ARCHIVE_INVALID")
        salt = read(kdf.SALTBYTES)
        key = master if master is not None else _derive(kdf, params.get('password'), salt)
        state = _stream()
        header = read(b.crypto_secretstream_xchacha20poly1305_HEADERBYTES)
        b.crypto_secretstream_xchacha20poly1305_init_pull(state, header, key)

        def take(final=False):
            store._check_cancel(cancelled)
            n, = struct.unpack(">I", read(4))
            overhead = b.crypto_secretstream_xchacha20poly1305_ABYTES
            if not overhead <= n <= CHUNK + overhead:
                raise ValueError('ARCHIVE_INVALID')
            try:
                data, tag = b.crypto_secretstream_xchacha20poly1305_pull(state, read(n), MAGIC)
            except err.CryptoError:
                raise ValueError("ARCHIVE_AUTH_FAILED") from None
            if tag != (b.crypto_secretstream_xchacha20poly1305_TAG_FINAL if final else 0):
                raise ValueError("ARCHIVE_INVALID")
            return data

        name, sid, count, size = json.loads(take())
        if name != case:
            raise ValueError('CASE_NAME_MISMATCH')
        if type(count) is not int or type(size) is not int or not 1<=count<=500_000 or not 0<size<=MAX_TOTAL:
            raise ValueError('ARCHIVE_LIMIT')
        for _ in range(count):
            rel, length = json.loads(take())
            if not valid_path(rel) or type(length) is not int or not 0<=length<=size:
                raise ValueError("ARCHIVE_INVALID")
            dst = base / rel
            size -= length
            dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with dst.open("xb") as stream:
                while length:
                    chunk = take()
                    if not 0 < len(chunk) <= length:
                        raise ValueError("ARCHIVE_INVALID")
                    stream.write(chunk)
                    length -= len(chunk)
        if take(final=True) or inp.read(1) or size or store.current(root_tmp, case) != sid:
            raise ValueError("ARCHIVE_INVALID")
        cases.verify(root_tmp, case, cancelled)
        store._check_cancel(cancelled)
        if dest.exists():
            raise ValueError("CASE_EXISTS")
        base.rename(dest)
    return dict(ok=True, case_id=case, snapshot_id=sid)
