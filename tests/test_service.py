"""End-to-end behavior from an empty case directory. No live telemetry."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from tracegraph import cli, demo, service, store


class Investigation(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / 'cases'
        self.out = self.home / 'reports'
        self.out.mkdir()
        self.case = self.request("demo")
        self.ref = {k: self.case[k] for k in ('case_id','snapshot_id')}

    def request(self, method, **params):
        return service.dispatch(self.root, method, params)

    def test_full_investigation(self):
        self.assertEqual(self.request("cases")["cases"][0]["count"], 11)
        seed = self.request("search", **self.ref, text="SUMMARY.pdf")["events"][0]
        self.assertEqual(seed["id"], self.case["seed"])
        short = self.request("trace", **self.case, max_events=2)
        self.assertEqual(short["reason"], "max_events")
        result = self.request("continue", **self.ref, run_id=short["continuation"], max_events=50, max_hops=20)
        self.assertFalse(result["truncated"])
        self.assertNotIn("next-version", [e["origin_id"] for e in result["events"]])
        self.assertEqual(len(result["events"]), 10)
        self.assertEqual(sum(k == 'network' for _, _, k in result["links"]), 2)
        self.assertEqual(len(self.request("trace", **self.case, strict=True)["events"]), 1)
        first = next(e for e in result['events'] if e['origin_id'] == 'inventory')
        forward = self.request("trace", **self.ref, seed=first["id"], direction='forward', max_hops=20)
        self.assertIn(seed['id'], [e['id'] for e in forward['events']])
        for e in result["events"]:
            source = self.request("evidence", **self.ref, event_id=e["id"])
            self.assertTrue(source["verified"])
            self.assertEqual(json.loads(source["raw"])["id"], e["origin_id"])
        args = dict(**self.ref, run_id=result["run_id"])
        bundle = self.request("export", path=self.out, **args)
        folder = self.out / bundle["folder"]
        for name, digest in json.loads((folder / "checksums.json").read_text()).items():
            payload = (folder / name).read_bytes()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), digest)
            for private in [b"LAB-01", b"OPS-02", b"report.exe", b"summary.pdf", b"192.0.2."]:
                self.assertNotIn(private, payload)
        self.assertEqual(service.dispatch(Path(self.root), "rerun", args), result)
        with self.assertRaisesRegex(ValueError, 'EXPORT_EXISTS'):
            self.request("export", path=self.out, **args)

    def test_tampered_evidence_blocks_export(self):
        result = self.request('trace', **self.case)
        source = self.request('evidence', **self.ref, event_id=self.case["seed"])
        (self.root / demo.CASE / 'sources' / source['sha256']).write_bytes(b"replaced\n")
        with self.assertRaisesRegex(ValueError, 'EVIDENCE_CHANGED'):
            self.request('export', path=self.out, run_id=result["run_id"], **self.ref)
        self.assertFalse(list(self.out.iterdir()))

    def test_modified_index_blocks_recheck_and_export(self):
        run = self.request('trace', **self.case)
        index = self.root / self.ref['case_id'] / 'snapshots' / self.ref['snapshot_id'] / 'index.sqlite'
        with index.open('ab') as fh:
            fh.write(b'changed')
        for method in ('rerun', 'continue', 'export'):
            with self.assertRaisesRegex(ValueError, 'SNAPSHOT_CHANGED'):
                self.request(method, **self.ref, run_id=run['run_id'], path=self.out)
        self.assertFalse(list(self.out.iterdir()))

    def test_previous_snapshot_replays_after_append(self):
        path = Path("fixtures/01_backward/events.jsonl")
        opts = dict(case_id="History", kind="replay", parquet=False)
        first = self.request('import', **opts, path=path)
        trace = self.request('trace', case_id="History", seed="e5")
        extra = self.home / 'extra.jsonl'
        row = dict(json.loads(path.read_text().splitlines()[0]), id="new-obs", t=99)
        extra.write_text(json.dumps(row), encoding="utf-8")
        second = self.request('import', **opts, path=extra)
        self.assertNotEqual(first["snapshot_id"], second["snapshot_id"])
        with self.assertRaisesRegex(ValueError, 'SNAPSHOT_CHANGED'):
            self.request("rerun", case_id="History", run_id=trace["run_id"])
        replay = self.request("rerun", case_id="History", run_id=trace["run_id"],
                              snapshot_id=first["snapshot_id"])
        self.assertEqual(trace, replay)

    def test_isolation_and_cancel(self):
        ids = []
        for case in ['one', 'two']:
            self.request('import', case_id=case, kind="replay", parquet=False,
                         path=Path("fixtures/01_backward/events.jsonl"))
            ids.append(store.current(self.root, case))
        self.assertNotEqual(*ids)
        with self.assertRaisesRegex(ValueError, "NO_SNAPSHOT"):
            self.request("trace", case_id="one", snapshot_id=ids[1], seed="e5")
        with self.assertRaisesRegex(ValueError, "CANCELLED"):
            service.dispatch(self.root, "trace", self.case, lambda: True)
        with self.assertRaises(ValueError):
            self.request('search', case_id='../one')
        with self.assertRaisesRegex(ValueError, 'DEMO_READ_ONLY'):
            self.request("import", case_id=demo.CASE)

    def test_ipc_errors_and_parallel_frames(self):
        def msg(i, method, **fields):
            return json.dumps(dict(request_id=i,method=method,params=fields,protocol=1)).encode()+b"\n"
        source = io.BytesIO(msg(4,"cases") + msg(3,"trace",**self.case) + msg(6,"evidence",**self.ref,
                            event_id="no") + msg(7,"import", sources=[]) + b"broken\n")
        sink = io.BytesIO()
        cli.serve(self.root, source, sink)
        answers = {o["request_id"]:o for o in map(json.loads,sink.getvalue().splitlines())}
        self.assertEqual(answers[4]["result"]["cases"][0]["case_id"], demo.CASE)
        self.assertTrue(answers[3]["result"]["links"])
        self.assertEqual(answers[6]["error"], 'NO_EVIDENCE')
        self.assertEqual(answers[7]["error"], 'INVALID_FRAME')
        self.assertIn('error', answers[None])
