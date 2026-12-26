"""Synthetic local evidence only. No network, Git repository or private input required."""
import gzip
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from tracegraph import adapters, graph, store


def ecar(i=1, **overrides):
    row = dict(id=f"log{i}", hostname="A", actorID="proc1", objectID="file1",
               timestamp_ms=1_700_000_000_000 + i, object="FILE", action="READ")
    return {**row, **overrides}


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp) / "cases"
        self.source = Path(self.tmp) / "input 记录.jsonl"

    def write(self, *items):
        data = b"".join(item if isinstance(item, bytes) else json.dumps(item).encode() + b"\n"
                        for item in items)
        self.source.write_bytes(data)
        return self.source

    def put(self, case="Demo", *, build_graph=lambda db: None, parquet=False, **kw):
        return store.ingest(self.root, case, [("ecar", self.source)], build_graph=build_graph,
                            parquet=parquet, **kw)

    def db(self, snapshot=None, case="Demo"):
        return self.enterContext(closing(store.open_snapshot(self.root, case, snapshot)))

    @unittest.skipUnless(find_spec("pyarrow") and find_spec("duckdb"), "Parquet extras")
    def test_over_one_thousand_sparse_partitions(self):
        self.write(*(ecar(i, timestamp_ms=86400000*i) for i in range(1025)))
        info = self.put(parquet=True)
        self.assertEqual(len(info["artifacts"]), 1025)
        self.assertEqual(store.scan_parquet(self.root, "Demo"), {"read": 1025})

    def test_quarantine_counts_and_locations(self):
        self.write(ecar(), ecar(), b"{bad}\n", b"\xff\n", b'{"id":1,"id":2}\n',
                   ecar(2, timestamp=2), ecar(3, timestamp="2023-11-14T22:13:20.003Z"),
                   ecar(4, timestamp_ms="2023-11-14T22:13:20"), ecar(5, action="FUTURE"))
        meta = self.put()
        self.assertEqual(meta["counts"], dict(rows=9, added=3, duplicates=1, conflicts=0,
                                              rejected=5, bridges=0, events=3))
        self.assertEqual(meta["operations"], {"read": 2, "other": 1})
        self.assertEqual(meta["errors"]["TIME_CONFLICT"], 1)
        self.assertEqual(len(list(self.db().execute("SELECT * FROM observations"))), 9)

    def test_versions_and_path_aliases(self):
        self.write(ecar(1, actorID=adapters.ZERO_ID, pid=0, action="WRITE",
                        properties={"file_path": "C:/archive/f"}),
                   ecar(2, action="WRITE", properties={"full_replace": True, "file_path": "/device/C/f"}),
                   ecar(3, action="READ", objectID=adapters.ZERO_ID, properties={"file_path": "C:/archive/f"}),
                   ecar(4, id=None, pid=-1))
        self.put()
        a, b, c, d = self.db().execute("SELECT * FROM events ORDER BY t")
        self.assertIsNone(a["actor"])
        self.assertIsNone(a["pid"])
        self.assertIsNone(d["pid"])
        self.assertEqual(a["op"], "partial")
        self.assertEqual(b["op"], "replace")
        self.assertEqual(a["object"], b["object"])
        self.assertIsNone(c["object"])
        self.assertTrue(d["origin_id"].startswith("@"))

    def test_timestamp_utc_and_bounds(self):
        self.write(ecar(1, timestamp_ms="2026-01-01T11:00:00.000123+11:00", offset_us=-30, uncertainty_us=70))
        self.put()
        event = self.db().execute("SELECT t,lo,hi FROM events").fetchone()
        self.assertEqual(tuple(event), (1767225600000093, 1767225600000023, 1767225600000163))

    def test_idempotence_append_and_conflict_removal(self):
        self.write(ecar(1), ecar(2))
        original = self.put()
        self.assertEqual(original, self.put())
        self.write(ecar(1, action="WRITE"), ecar(1), ecar(3))
        updated = self.put()
        self.assertEqual(updated["counts"]["events"], 2)
        self.assertEqual(updated["counts"]["conflicts"], 3)
        self.assertEqual([r[0] for r in self.db().execute("SELECT origin_id FROM events ORDER BY t")],
                         ["log2", "log3"])
        old = self.db(original["snapshot_id"])
        self.assertEqual(old.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)
        with self.assertRaises(sqlite3.OperationalError):
            old.execute("DELETE FROM events")

    def test_no_cross_case_and_fail_closed_on_changed_source(self):
        self.write(*(ecar(i) for i in range(1, 51)))
        m = self.put()
        alt = self.put("Other")
        self.assertNotEqual(alt["snapshot_id"], m["snapshot_id"])
        with self.assertRaises(ValueError):
            self.db(m["snapshot_id"], "Other")
        ids = [adapters.event_id("ecar", "A", f"log{i}") for i in range(1, 51)]
        args = self.root, "Demo", m["snapshot_id"]
        records = store.evidence_many(*args, ids)
        for i, key in enumerate(ids, 1):
            self.assertTrue(records[key]["verified"])
            self.assertEqual(records[key]["line_no"], i)
            self.assertEqual(json.loads(records[key]["raw"]), ecar(i))
        self.source.unlink()
        self.assertTrue(store.evidence(*args, ids[0])["verified"])
        (self.root / "Demo" / "sources" / m["sources"][0]["sha256"]).write_bytes(b"unexpected")
        result = store.evidence(*args, ids[0])
        self.assertFalse(result["verified"])
        self.assertIsNone(result["raw"])

    def test_gzip_and_expansion_limit(self):
        self.write(*(ecar(i) for i in range(100)))
        self.source.write_bytes(gzip.compress(self.source.read_bytes()))
        with self.assertRaisesRegex(ValueError, "SOURCE_BUDGET"):
            self.put(max_bytes=self.source.stat().st_size + 1)
        m = self.put()
        record = store.evidence(self.root, "Demo", m["snapshot_id"], adapters.event_id("ecar", "A", "log83"))
        self.assertEqual(json.loads(record["raw"]), ecar(83))

    def test_roll_back_and_resume(self):
        self.write(ecar())
        sid = self.put()["snapshot_id"]
        self.write(ecar(2), ecar(3))

        def broken_graph(conn):
            conn.executescript("CREATE TABLE partial_graph(x INTEGER)")
            raise RuntimeError("Simulated crash")

        with self.assertRaises(RuntimeError):
            self.put(build_graph=broken_graph)
        self.assertEqual(store.current(self.root, "Demo"), sid)
        with patch.object(store, "_parse", side_effect=AssertionError("checkpoint ignored")):
            self.assertEqual(self.put()["counts"]["events"], 3)

    def test_checkpoint_batches_and_cancellation(self):
        self.write(ecar(1), ecar(2), ecar(3))
        with patch.object(store, "BATCH", 1):
            with self.assertRaisesRegex(ValueError, "CANCELLED"):
                self.put(cancelled=iter([False, False, True]).__next__)
            with patch.object(store, "_parse", wraps=store._parse) as parser:
                self.assertEqual(self.put()["counts"]["events"], 3)
                self.assertEqual(parser.call_count, 2)

    def test_flow_bridge_is_not_an_extra_event(self):
        self.write(ecar(1, action="OPEN", object="FLOW", properties={"src_port": "80"}))
        bridge = self.source.with_suffix(".link")
        bridge.write_text(json.dumps({"id": "log1", "hostname": "A", "bro-id": "uid1", "sensor": "S"}))
        bro = self.source.with_suffix(".bro")
        bro.write_text(json.dumps({"uid": "uid1", "ts": 1700000000.001, "sensor": "S",
                                   "id.orig_p": 80, "id.resp_h": "192.0.2.8", "proto": "TCP"}))
        result = store.ingest(self.root, "Demo", [("ecar", self.source), ("ecar-bro", bridge), ("bro", bro)],
                              build_graph=lambda c: None, parquet=False)
        self.assertEqual(result["counts"]["events"], 2)
        self.assertEqual(result["counts"]["bridges"], 1)
        db = self.db()
        row = db.execute("SELECT * FROM events WHERE op='bro'").fetchone()
        self.assertEqual(row["t"], 1700000000001000)
        self.assertEqual(json.loads(row["meta"])["proto"], "tcp")
        self.assertEqual(tuple(db.execute("SELECT * FROM bridges").fetchone()),
                         (adapters.event_id("ecar", "A", "log1"), "uid1", "S"))

        key = adapters.event_id("ecar", "A", "log1")
        info = store.evidence(self.root, "Demo", result["snapshot_id"], key)
        self.assertTrue(info["verified"])
        self.assertEqual(len(info["bridges"]), 1)
        self.assertNotIn("raw", info["bridges"][0])
        ref = info["bridges"][0]["sha256"]
        (self.root / "Demo" / "sources" / ref).write_bytes(b"changed bridge")
        check = store.evidence(self.root, "Demo", result["snapshot_id"], key)
        self.assertFalse(check["verified"])
        self.assertFalse(check["bridges"][0]["verified"])
        self.assertIsNone(check["raw"])

    def test_conflicting_writes_remain_barriers(self):
        self.write(ecar(1, action="REPLACE"), ecar(2, action="REPLACE"),
                   ecar(3, id="log2", action="WRITE", objectID="file2"),
                   ecar(4, id="log2", action="WRITE"), ecar(5))
        result = self.put()
        self.assertEqual(result["counts"]["conflicts"], 3)
        db = self.db()
        self.assertEqual([r[0] for r in db.execute("SELECT object FROM conflicted_writes ORDER BY lo")],
                         ["file1", "file2", "file1"])
        self.write(ecar(6))
        self.put()
        self.assertEqual(self.db().execute("SELECT count(*) FROM conflicted_writes").fetchone()[0], 3)

    def test_contested_writer_prevents_false_version_recovery(self):
        self.write(ecar(1, action="REPLACE"), ecar(2, action="REPLACE"), ecar(3),
                   ecar(4, action="REPLACE"), ecar(5))
        self.put(build_graph=graph.build_graph)
        self.write(ecar(2, action="WRITE"))
        self.put(build_graph=graph.build_graph)
        db = self.db()
        blocked = adapters.event_id("ecar", "A", "log3")
        known = adapters.event_id("ecar", "A", "log5")
        self.assertEqual(graph.trace(db, blocked, strict=True)["links"], [])
        self.assertIn(f"partial_version:{blocked}", graph.trace(db, blocked)["issues"])
        self.assertEqual(graph.trace(db, known, strict=True)["links"],
                         [[adapters.event_id("ecar", "A", "log4"), known, "version"]])

    def test_input_boundaries(self):
        self.write(ecar())
        for case in ("..", "case/sub", "", "CON", "NUL"):
            with self.assertRaisesRegex(ValueError, "INVALID_CASE"):
                self.put(case)
        with patch.object(store, "LINE_LIMIT", 15):
            with self.assertRaisesRegex(ValueError, "LINE_LIMIT"):
                self.put()
        self.source.write_bytes(b"PK\x03\x04test")
        with self.assertRaisesRegex(ValueError, "UNSUPPORTED_ARCHIVE"):
            self.put()
        self.assertFalse((self.root / "Demo" / "HEAD").exists())

    def test_no_symlink_input(self):
        self.write(ecar())
        link = self.source.with_suffix(".symlink")
        try:
            link.symlink_to(self.source)
        except OSError:
            self.skipTest("Host disallows test symlink")
        self.source = link
        with self.assertRaisesRegex(ValueError, "INVALID_SOURCE"):
            self.put()

    @unittest.skipUnless(find_spec("pyarrow") and find_spec("duckdb"), "Optional columnar extras")
    def test_columnar_reconciliation(self):
        self.write(ecar(1), ecar(2, action="WRITE"), ecar(3, hostname="B"))
        m = self.put(parquet=True)
        self.assertTrue(m["artifacts"])
        self.assertEqual(store.scan_parquet(self.root, "Demo"), m["operations"])
        artifact = next(iter(m["artifacts"]))
        (self.root / "Demo" / "snapshots" / m["snapshot_id"] / artifact).write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "ARTIFACT_CHANGED"):
            store.scan_parquet(self.root, "Demo")
