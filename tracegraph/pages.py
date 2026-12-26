"""Authenticated, replaceable, current-snapshot search projection in the policy transaction.

All per-row strings stay encrypted on disk. The evidence archive remains authoritative.
The search index is never accepted as a substitute for an evidence integrity check.
"""
from contextlib import closing
import json
import re
from hashlib import sha256
from collections import defaultdict
import sqlite3
from zlib import crc32
import zlib

from . import graph, store
from .adapters import canonical

BLOCK = 256
# Every match of >=8 bytes contains a five-byte gram aligned on an offset
# divisible by four. This bitmap is only a prefilter. Always test exact bytes.
MASK = (1 << 18) - 1
GROUP = 128
STRIPES = 256
WIDTH = ((MASK+1)//8)//STRIPES


def _filter(values):
    bits = bytearray((MASK+1)//8)
    for i in range(0, len(values)-4, 4):
        index = crc32(values[i:i+5]) & MASK
        bits[index >> 3] |= 1 << (index & 7)
    return bytes(bits)

DIRECT = {b"ecar", b"sysmon", b"auditd", b"cloudtrail", b"suricata", b"evtx"}
FULL_ID = re.compile(rb"[a-z0-9_-]{1,32}:[a-f0-9]{64}")
VERSION = "tracegraph.search/1"
KEYS = graph.COLUMNS.split(",")
FIELDS = ("id", "host", "actor", "object", "op", "origin_id", "pid", "meta")


def _context(state, page, kind):
    return canonical([VERSION, state["case"], state["snapshot"], page, kind]).encode() + b"\0"


def _seal(box, state, page, kind, data):
    return bytes(box.encrypt(_context(state, page, kind) + (data if kind in ("terms", "filter") else zlib.compress(data, 1))))


def _open(box, state, page, kind, blob):
    from nacl.exceptions import CryptoError
    try:
        body = box.decrypt(blob)
        context = _context(state, page, kind)
        if not body.startswith(context):
            raise ValueError()
        return body[len(context):] if kind in ("terms", "filter") else zlib.decompress(body[len(context):])
    except (CryptoError, zlib.error, TypeError, ValueError):
        raise ValueError("SEARCH_INDEX_CHANGED") from None


def _publish_filters(db, box, state, group, filters):
    # Stripe a group of pages by gram range. A search only decrypts up to
    # four stripes per group, even when the full bitmap occupies many MiB.
    for slot in range(STRIPES):
        pos = group*STRIPES + slot
        data = b"".join(bits[slot*WIDTH:(slot+1)*WIDTH] for bits in filters)
        db.execute("INSERT INTO search_filters VALUES (?,?)",
                   (pos, _seal(box, state, pos, "filter", data)))


def _select_pages(db, box, state, group, length, positions):
    possible = set()
    buckets = defaultdict(list)
    for loc in positions:
        stripe, offset = divmod(loc, WIDTH*8)
        buckets[stripe].append((offset>>3, 1 << (offset & 7)))
    for stripe, probes in buckets.items():
        pos = group*STRIPES + stripe
        row = db.execute("SELECT bitmap FROM search_filters WHERE page=?", (pos,)).fetchone()
        if not row:
            raise ValueError("SEARCH_INDEX_CHANGED")
        bits = _open(box, state, pos, "filter", row[0])
        if len(bits) != length*WIDTH:
            raise ValueError("SEARCH_INDEX_CHANGED")
        for r in range(length):
            if any(bits[r*WIDTH + idx] & mask for idx, mask in probes):
                possible.add(r)
    return possible


def rebuild(policy, root, state, key, cancelled):
    """Build an ordered, snapshot-bound projection. Revocation always selects a new key."""
    from nacl.secret import SecretBox
    box = SecretBox(key)
    policy.execute("CREATE TABLE IF NOT EXISTS search_pages(page INTEGER PRIMARY KEY, data BLOB, terms BLOB)")
    policy.execute("DELETE FROM search_pages")
    policy.execute("CREATE TABLE IF NOT EXISTS event_slots(slot INTEGER PRIMARY KEY, offsets BLOB)")
    policy.execute("DELETE FROM event_slots")
    policy.execute("CREATE TABLE IF NOT EXISTS search_filters(page INTEGER PRIMARY KEY, bitmap BLOB)")
    policy.execute("DELETE FROM search_filters")
    state.pop("filter", None)
    filtered = state["count"] >= 10000
    filters = []
    state.pop("slots", None)
    # Enable direct lookup only after proving an exact ID cannot match another
    # field, including metadata. Otherwise retain the original substring semantics.
    slots = defaultdict(list)
    use_slots = True
    total = 0
    with closing(store.open_snapshot(root, state["case"], state["snapshot"])) as db:
        rows = db.execute("SELECT " + graph.COLUMNS + ",meta FROM events ORDER BY t DESC,id DESC")
        while batch := rows.fetchmany(BLOCK):
            store._check_cancel(cancelled)
            page = total // BLOCK
            payload = json.dumps([list(r)[:-1] for r in batch], separators=(",", ":"),
                                 ensure_ascii=False).encode()
            # SQLite's built-in lower() folds ASCII only. NUL cannot occur in a
            # delimited record; retain the original path for exceptional inputs.
            terms = []
            for row in batch:
                values = [str(row[f]).encode().lower() for f in FIELDS if row[f] not in (None, "")]
                if any(b"\0" in v for v in values):
                    policy.execute("DELETE FROM search_pages")
                    state.pop("search", None)
                    return
                if use_slots:
                    token = values[0]
                    if (not FULL_ID.fullmatch(token) or token.split(b":",1)[0] not in DIRECT
                            or any(FULL_ID.search(v) for v in values[1:] if len(v)>=66 and b":" in v)):
                        use_slots = False
                        slots.clear()
                    else:
                        slots[sha256(token).digest()[0]].append([token.decode(), total + len(terms)])
                terms.append(b"\0".join(values))
            joined = b"\0\0".join(terms)
            if filtered:
                filters.append(_filter(joined))
                if len(filters) == GROUP:
                    _publish_filters(policy, box, state, page//GROUP, filters)
                    filters.clear()
            policy.execute("INSERT INTO search_pages VALUES (?,?,?)", (
                page, _seal(box, state, page, "rows", payload),
                _seal(box, state, page, "terms", joined)))
            total += len(batch)
    if filters:
        _publish_filters(policy, box, state, page//GROUP, filters)
    if total != state["count"]:
        raise ValueError("SNAPSHOT_CHANGED")
    if use_slots:
        policy.executemany("INSERT INTO event_slots VALUES (?,?)",
            ((i, _seal(box, state, i, "locator", canonical(slots[i]).encode())) for i in range(256)))
        state["slots"] = True
    state["filter"] = filtered
    state["search"] = VERSION


def search(db, state, key, params, cancelled):
    from nacl.secret import SecretBox
    box = SecretBox(key)
    offset, limit = params.get("offset", 0), params.get("limit", 100)
    text = params.get("text", "")
    if not isinstance(text, str) or len(text) > 4096:
        raise ValueError("INVALID_FILTER")
    graph.integer(offset, 0, 2**31-1)
    graph.integer(limit, 1, 1000)
    needle = text.encode().lower()
    count = state["count"]
    pages = (count + BLOCK - 1) // BLOCK
    total, events = 0, []

    def read(page, col):
        row = db.execute("SELECT "+col+" FROM search_pages WHERE page=?", (page,)).fetchone()
        if not row:
            raise ValueError("SEARCH_INDEX_CHANGED")
        return _open(box, state, page, "rows" if col == "data" else "terms", row[0])

    try:
        if not needle:
            for page in range(offset // BLOCK, min(pages, (offset + limit + BLOCK - 1) // BLOCK)):
                store._check_cancel(cancelled)
                batch = json.loads(read(page, "data"))
                first = max(0, offset - page * BLOCK)
                events.extend(dict(zip(KEYS, r)) for r in batch[first:first + limit - len(events)])
            return {"total": count, "events": events}
        # Never short-circuit a possible suffix match like "car:…" in "ecar:…".
        if (state.get("slots") and FULL_ID.fullmatch(needle)
                and needle.split(b":",1)[0] in DIRECT):
            bucket = sha256(needle).digest()[0]
            row = db.execute("SELECT offsets FROM event_slots WHERE slot=?", (bucket,)).fetchone()
            if not row:
                raise ValueError("SEARCH_INDEX_CHANGED")
            locators = json.loads(_open(box, state, bucket, "locator", row[0]))
            positions = [pos for word, pos in locators if word == needle.decode()]
            for pos in positions[offset:offset+limit]:
                batch = json.loads(read(pos//BLOCK, "data"))
                entry = dict(zip(KEYS, batch[pos%BLOCK]))
                if entry["id"].encode().lower() != needle:
                    raise ValueError("SEARCH_INDEX_CHANGED")
                events.append(entry)
            return {"total":len(positions), "events":events}
        positions = []
        if state.get("filter") and len(needle) >= 8:
            positions = [crc32(needle[i:i+5]) & MASK for i in range(4)]
        for page in range(pages):
            store._check_cancel(cancelled)
            if positions:
                if page % GROUP == 0:
                    allowed = _select_pages(db, box, state, page//GROUP, min(GROUP, pages-page), positions)
                if page % GROUP not in allowed:
                    continue
            block = read(page, "terms")
            if needle not in block:
                continue
            rows = block.split(b"\0\0")
            if len(rows) != min(BLOCK, count-page*BLOCK):
                raise ValueError("SEARCH_INDEX_CHANGED")
            payload = None
            for i, fields in enumerate(rows):
                if needle in fields:
                    if total >= offset and len(events) < limit:
                        if payload is None:
                            payload = json.loads(read(page, "data"))
                        events.append(dict(zip(KEYS, payload[i])))
                    total += 1
        return {"total": total, "events": events}
    except (sqlite3.Error, IndexError, TypeError):
        raise ValueError("SEARCH_INDEX_CHANGED") from None
