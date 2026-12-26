"""Columnar projection tests use compact generated rows and local files only."""
from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
import unittest


@unittest.skipUnless(find_spec("pyarrow"), "Install pyarrow for columnar event tests")
class Lake(unittest.TestCase):
    def setUp(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        from tools import event_lake
        self.api = event_lake
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.index = self.home / "index"
        self.files = []
        for num, stamps in enumerate(([8, 2, 10, 5], [3, 7, 2, 2])):
            path = self.home / f"batch-{num}.parquet"
            rows = [dict(t=t, host=f"node-{num}", actor="p", object="o", op="read",
                         id=f"{num}.{pos}") for pos,t in enumerate(stamps)]
            pq.write_table(pa.Table.from_pylist(rows),path,row_group_size=2)
            self.files.append(path)

    def test_overlapping_unsorted_groups_limit_and_coordinates(self):
        digest = self.api.publish(self.index,self.files + self.files)
        db = self.api.open_lake(self.index,digest)
        self.assertEqual(db.rows,8)
        events = db.query(2,8,limit=6)
        self.assertFalse(events['truncated'])
        self.assertEqual([e["t"] for e in events["events"]],[2,2,2,3,5,7])
        self.assertEqual([e["row_number"] for e in db.query(2,8,host="node-0")["events"]],[2,4])
        limited = db.query(2,8,limit=2)
        self.assertTrue(limited["truncated"])
        self.assertEqual(limited["events"],events["events"][:2])
        self.assertEqual(db.query(10,11)['events'][0]['id'],'0.2')
        self.assertEqual(db.query(-3,2)['events'],[])
        with self.assertRaisesRegex(ValueError,"INVALID_QUERY"):
            db.query(3,1)

    def test_catalog_and_source_checks(self):
        digest = self.api.publish(self.index,self.files)
        db = self.api.open_lake(self.index,digest)
        with self.assertRaisesRegex(ValueError,"INVALID_DESTINATION"):
            self.api.publish(self.index,self.files)
        with self.assertRaisesRegex(ValueError,"INDEX_CHANGED"):
            self.api.open_lake(self.index,'0'*64)
        next(self.index.glob("*.parquet")).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"SOURCE_CHANGED"):
            db.query(0,11)
        with self.assertRaisesRegex(ValueError,"SOURCE_CHANGED"):
            self.api.open_lake(self.index,digest)

    def test_store_parquet_files_can_be_reopened_directly(self):
        from tracegraph import service
        root = self.home/"cases"
        src = Path("fixtures/01_backward/events.jsonl")
        s = service.dispatch(root, "import",dict(case_id="Trial",path=src,kind="replay",parquet=True))
        case = root / "Trial" / "snapshots" / s["snapshot_id"]
        digest = self.api.publish(self.index,sorted(case.rglob("*.parquet")))
        db = self.api.open_lake(self.index,digest)
        actual = db.query(0,20_000_000)
        self.assertEqual([e['id'] for e in actual['events']],['e1','e2','e3','e4','e5'])
        self.assertEqual(db.rows,5)
        for row in actual['events']:
            self.assertIn(row["source"], json.loads((self.index / "catalog.json").read_bytes())["parts"])

    def test_bad_schema_leaves_no_visible_index(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        bad = self.home / "bad.parquet"
        pq.write_table(pa.Table.from_pylist([{"secret":"omitted"}]),bad)
        with self.assertRaisesRegex(ValueError,"INVALID_SCHEMA"):
            self.api.publish(self.index,[self.files[0],bad])
        self.assertFalse(self.index.exists())
