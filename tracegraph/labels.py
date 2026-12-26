"""Two-reviewer ledger. No model output can cast a vote."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile

from . import store
from .adapters import canonical

VOTES = {"normal": False, "anomaly": True, "unknown": None}


def validate(vote, reason):
    if (not isinstance(vote, str) or vote not in VOTES or not isinstance(reason, str)
            or not 1 <= len(reason.strip()) <= 300 or len(reason) > 300):
        raise ValueError("INVALID_REVIEW")


def reconcile(a, b):
    """Unknown or disagreement never supplies a negative class."""
    return VOTES[a] if a == b else None


def review(root, case, sid, user, method, params):
    """Called under a protected case transaction with a verified operator."""
    if not user or method not in ("review", "annotate"):
        raise ValueError("PROTECTED_REVIEW_REQUIRED")
    event_id = params.get("event_id")
    if not isinstance(event_id, str):
        raise ValueError("INVALID_EVENT")
    with closing(store.open_snapshot(root, case, sid)) as db:
        if not db.execute("SELECT 1 FROM events WHERE id=?", (event_id,)).fetchone():
            raise ValueError("INVALID_EVENT")
    path = store._case(root, case) / "labels.json"
    if path.is_symlink():
        raise ValueError("INVALID_REVIEW")
    ledger = json.loads(path.read_bytes()) if path.is_file() else {}
    key = sha256(canonical([sid, event_id]).encode()).hexdigest()
    votes = ledger.setdefault(key, {})
    actor = user.casefold()
    if method == "annotate":
        if len(votes) >= 2 or actor in votes:
            raise ValueError("REVIEW_FINAL")
        if len(ledger) > 10_000:
            raise ValueError("REVIEW_LIMIT")
        vote, reason = params.get("vote"), params.get("reason")
        validate(vote, reason)
        votes[actor] = dict(vote=vote, reason=reason.strip())
        with tempfile.TemporaryDirectory(dir=path.parent) as d:
            tmp = Path(d) / "ledger"
            tmp.write_text(canonical(ledger), encoding="utf-8")
            os.replace(tmp, path)
    consensus = None
    status = "waiting" if actor in votes else "pending"
    if len(votes) == 2:
        consensus = reconcile(*(x["vote"] for x in votes.values()))
        status = "unresolved" if consensus is None else "agreed"
    # Do not reveal whose review is pending or any other reviewer's reason.
    return dict(own=votes.get(actor), votes=len(votes), status=status, label=consensus)
