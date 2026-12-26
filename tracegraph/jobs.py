"""Engine-scoped watchers for explicitly chosen local files, with bounded job counts."""
from __future__ import annotations

from pathlib import Path
import threading

from . import service


class Monitors:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()
        self.items = {}
        self.next_id = 0

    def list(self):
        with self.lock:
            return {"jobs": [dict(item["info"]) for item in self.items.values()]}

    def start(self, params, cancelled=lambda: False):
        if any(k in params for k in ("user", "password", "sources")):
            raise ValueError("INVALID_PARAMETERS")
        opts = {k: params[k] for k in ("case_id", "path", "kind", "plugin", "offset_us",
                                      "uncertainty_us", "parquet") if k in params}
        interval = params.get("interval", 5)
        if type(interval) is not int or not 1 <= interval <= 3600:
            raise ValueError("INVALID_RANGE")
        with self.lock:
            if len(self.items) >= 8:
                raise ValueError("TOO_MANY_WATCHES")
            if any(r["info"]["case_id"] == opts["case_id"] and r["path"] == opts["path"]
                   for r in self.items.values()):
                raise ValueError("ALREADY_WATCHING")
            self.next_id += 1
            key = self.next_id
            item = dict(path=opts["path"], wake=threading.Event(), stop=threading.Event(),
                        info=dict(id=key, case_id=opts["case_id"], kind=opts["kind"], status="running",
                                  last=dict(added=0, rejected=0, offset=0, bytes=0, snapshot_id=None)))
            self.items[key] = item
            item["thread"] = threading.Thread(target=self._watch, args=(item, opts, interval), daemon=True)
            item["thread"].start()
            return {"id": key}

    def _watch(self, item, opts, interval):
        info, wake, stop = item["info"], item["wake"], item["stop"]
        while not stop.is_set():
            with self.lock:
                active = info["status"] == "running"
                wake.clear()
            if active:
                try:
                    last = service.dispatch(self.root, "poll", opts, stop.is_set)
                    with self.lock:
                        info["last"] = {k: last[k] for k in
                                        ("added", "rejected", "offset", "bytes", "snapshot_id", "state")}
                        info.pop("error", None)
                except Exception as e:
                    from .cli import error_code
                    with self.lock:
                        info.update(status="failed", error=error_code(e))
            if not stop.is_set():
                wake.wait(interval if active else None)

    def control(self, params):
        key = params.get("id")
        action = params.get("action")
        with self.lock:
            if type(key) is not int or key not in self.items:
                raise ValueError("UNKNOWN_WATCH")
            item = self.items[key]
            if action == "stop":
                self.items.pop(key)
                item["stop"].set()
            elif action in ("pause", "resume"):
                item["info"]["status"] = "paused" if action == "pause" else "running"
            else:
                raise ValueError("INVALID_ACTION")
            item["wake"].set()
        if action == "stop":
            item["thread"].join(timeout=15)
        return {"ok": True}

    def close(self, case=None):
        with self.lock:
            keys = [k for k, v in self.items.items()
                    if case is None or v["info"]["case_id"].casefold() == case.casefold()]
        for key in keys:
            try:
                self.control(dict(id=key, action="stop"))
            except ValueError:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
