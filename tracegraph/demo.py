"""Small deterministic offline case: two files feed a local report investigation."""
import tempfile
from pathlib import Path

from . import adapters, graph, store

CASE = "Demo-01"
SEED = adapters.event_id("ecar", "OPS-02", "final")


def sources(folder):
    base = 1773828000000
    net = {"sensor": "probe-1", "src_ip": "192.0.2.14", "dest_ip": "192.0.2.20",
           "src_port": 49152, "dest_port": 443, "proto": "tcp"}
    events = []
    def event(name, offset, host, actor, pid, obj, action="READ", kind="FILE"):
        events.append(dict(id=name, timestamp_ms=base + offset, hostname=host, actorID=actor,
                           objectID=obj, object=kind, action=action, pid=pid,
                           properties=net if kind == "FLOW" else {}))
    a, b = "LAB-01", "OPS-02"
    event("inventory", 0, a, "stock.exe", 840, "stock.csv", "REPLACE")
    event("open", 1700, a, "sync.exe", 2012, "stock.csv")
    event("next-version", 2000, a, "stock.exe", 840, "stock.csv", "REPLACE")
    event("send", 3000, a, "sync.exe", 2012, "batch-04", "SEND", "FLOW")
    event("receive", 3250, b, "report.exe", 4120, "batch-04", "RECEIVE", "FLOW")
    event("template", 1100, b, "editor.exe", 876, "report.tpl", "REPLACE")
    event("pricing", 1800, b, "ledger.exe", 770, "rates.csv", "REPLACE")
    event("view-template", 5100, b, "report.exe", 4120, "report.tpl")
    event("view-pricing", 6600, b, "report.exe", 4120, "rates.csv")
    event("final", 8500, b, "report.exe", 4120, "summary.pdf", "REPLACE")
    bridges = [dict(row, bro_id="TX-45") for row in events if row["object"] == "FLOW"]
    bro = [dict(net, id="link-04", uid="TX-45", ts=(base + 3100) / 1000)]
    result = []
    for kind, values in (("ecar", events), ("ecar-bro", bridges), ("bro", bro)):
        path = folder / (kind + ".jsonl")
        path.write_text("".join(adapters.canonical(v) + "\n" for v in values), encoding="utf-8")
        result.append((kind, path))
    return result


def create(root):
    with tempfile.TemporaryDirectory() as d:
        info = store.ingest(root, CASE, sources(Path(d)), build_graph=graph.build_graph,
                            rules=graph.RULESET, parquet=False)
    return dict(case_id=CASE, snapshot_id=info["snapshot_id"], seed=SEED)
