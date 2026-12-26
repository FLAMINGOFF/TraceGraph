"""Immutable local research recipes and append-only activation history.

A version is replayed from pinned offline inputs. No pickle, external code,
source paths, label files, graph records or raw model inputs are persisted here.
"""
from contextlib import contextmanager, closing
import json
import re
import sqlite3

from tracegraph.adapters import canonical
from tools.adaptive_study import digest
from tools.dataset_benchmark import check
from tools.research_lab import outside
from .study import POLICY, VERSION, choose, gate, run


@contextmanager
def transaction(path):
    outside(path, None)
    check(not path.is_symlink())
    with closing(sqlite3.connect(path, timeout=3)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS recipes (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS changes (seq INTEGER PRIMARY KEY, "
                       "operation TEXT NOT NULL, target TEXT NOT NULL)")
            yield db


def _get(db, identity):
    check(isinstance(identity, str) and re.fullmatch("[0-9a-f]{64}", identity))
    row = db.execute("SELECT data FROM recipes WHERE id=?", (identity,)).fetchone()
    check(row and len(row[0]) <= 16*1024**2)
    body = json.loads(row[0])
    check(body["version"] == VERSION and digest(body) == identity)
    return body


def record(path, body):
    identity = digest(body)
    with transaction(path) as db:
        text = canonical(body)
        check(len(text) <= 16*1024**2)
        db.execute("INSERT OR IGNORE INTO recipes VALUES (?,?)", (identity, text))
        _get(db, identity)
    return identity


def _stack(db):
    stack = []
    for operation, target in db.execute("SELECT operation,target FROM changes ORDER BY seq"):
        if operation == "activate":
            stack.append(target)
        else:
            check(operation == "rollback" and len(stack) > 1 and stack[-2] == target)
            stack.pop()
    return stack


def switch(path, identity=None):
    with transaction(path) as db:
        stack = _stack(db)
        if identity is None:
            check(len(stack) >= 2)
            operation, identity = "rollback", stack[-2]
        else:
            operation = "activate"
            check(not stack or identity != stack[-1])
        body = _get(db, identity)
        check(body["decision"]["approved"] is True and body["candidate"] in body["cuts"])
        check(body["recipe"]["policy"] == POLICY)
        winner = choose(body["selection"], body["incumbent"])
        check(winner == body["candidate"] and
              set(body["selection"][winner]) == set(body["validation"][winner]) and
              gate(winner, body["incumbent"], body["validation"]) == body["decision"])
        db.execute("INSERT INTO changes(operation,target) VALUES (?,?)", (operation, identity))
        return dict(operation=operation, active=identity, model=body["candidate"])


def inventory(path):
    with transaction(path) as db:
        stack = _stack(db)
        runs = []
        for (identity,) in db.execute("SELECT id FROM recipes ORDER BY rowid"):
            body = _get(db, identity)
            runs.append(dict(id=identity, approved=body["decision"]["approved"], model=body["candidate"],
                             synthetic=body["synthetic"], seed=body["recipe"]["seed"]))
        return dict(active=stack[-1] if stack else None, runs=runs)


def replay(path, manifest=None, identity=None):
    with transaction(path) as db:
        if identity is None:
            stack = _stack(db)
            check(stack)
            identity = stack[-1]
        body = _get(db, identity)
    recipe = body["recipe"]
    result = run(manifest, recipe["names"], recipe["seed"])
    check(digest(result) == identity)
    return result
