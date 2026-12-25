"""Optional index construction tests. Reader and traversal use the standard library."""
from __future__ import annotations

from contextlib import closing
import importlib.util
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

from tracegraph import analytics_index as ix, demo, store

HAS_NUMPY = importlib.util.find_spec("numpy") is not None
PROJECT = Path(__file__).resolve().parents[1]


class Corrupt(unittest.TestCase):
    def test_truncated_file(self):
        with tempfile.TemporaryDirectory() as base:
            path = Path(base) / "bad.csr"
            path.write_bytes(b"TGCSR")
            with self.assertRaisesRegex(ValueError, "INVALID_INDEX"):
                ix.Index(path)


@unittest.skipUnless(HAS_NUMPY, "Optional compressed-index builder needs NumPy")
class Adjacency(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.folder / "cases"
        self.root.mkdir()
        self.info = demo.create(self.root)
        self.dest = self.folder / "local"

    def test_both_directions_every_edge_and_node(self):
        with closing(store.open_snapshot(self.root, self.info["case_id"])) as db:
            meta = ix.snapshot_index(db, self.dest, batch=2)
            self.assertEqual(meta["snapshot_id"], self.info["snapshot_id"])
            self.assertEqual(meta["forward"]["nodes"], 11)
            nodes = [r[0] for r in db.execute("SELECT id FROM events ORDER BY t,id")]
            expected = list(map(tuple, db.execute("SELECT src,dst,kind FROM edges")))
            self.assertTrue(expected)
            for direction in ("forward", "backward"):
                with closing(ix.Index(self.dest / (direction+".csr"))) as reader:
                    self.assertEqual(reader.count, len(nodes))
                    self.assertEqual(reader.edges, len(expected))
                    actual = []
                    for ordinal, name in enumerate(nodes):
                        for x, label in reader.neighbors(ordinal):
                            actual.append((nodes[x], name, label) if reader.backward else (name, nodes[x], label))
                    self.assertCountEqual(expected, actual)
            with self.assertRaisesRegex(ValueError, "INDEX_EXISTS"):
                ix.snapshot_index(db, self.dest)

    def test_randomized_distances_tags_and_empty_rows(self):
        rng = random.Random(62)
        count = 600000
        triples = sorted((i, rng.randrange(i+1, count), rng.randrange(4)) for i in range(0, 500000, 7919))
        triples += [(500000, 500001, 0), (500000, 500002, 1), (500000, 500002, 3)]
        src, dst, tags = zip(*triples)
        ix.write_index(self.dest, count, [(count, src, dst, tags)])
        with closing(ix.Index(self.dest)) as reader:
            self.assertEqual(list(reader.neighbors(1)), [])
            self.assertEqual(list(reader.neighbors(count-1)), [])
            for row in set(src):
                self.assertEqual(list(reader.neighbors(row)), [(j, ix.TYPES[t]) for i, j, t in triples if i == row])
            self.assertTrue(ix.walk(reader, 500000, max_edges=1)[2])
            self.assertEqual(ix.walk(reader, 500000, hi=500002, strict=True), ([500000], [], False))
            self.assertEqual(ix.walk(reader, 500000, max_hops=0), ([500000], [], True))
        with self.assertRaisesRegex(ValueError, "INVALID_TIME_ORDER"):
            ix.write_index(self.dest.with_suffix(".bad"), 3, [(3, [2], [0], [0])])

    def test_cli_pinned_manifest_tamper_and_preview(self):
        base = [sys.executable, str(PROJECT / "tools/graph_index.py")]
        params = ["--root", str(self.root), "--case", self.info["case_id"], "--index", str(self.dest)]
        built = json.loads(subprocess.check_output([*base, "build", *params]))
        args = [*base, "walk", *params, "--digest", built["digest"], "--seed", self.info["seed"], "--max-hops", "7"]
        preview = json.loads(subprocess.check_output(args))
        self.assertEqual(len(preview["events"]), 10)
        self.assertEqual(len(preview["links"]), 9)
        self.assertEqual(preview["identifiers"], "ordinal")
        strict = json.loads(subprocess.check_output([*args, "--strict", "--show-ids"]))
        self.assertEqual(strict["events"], [self.info["seed"]])
        with (self.dest / "forward.csr").open("ab") as stream:
            stream.write(b"x")
        check = subprocess.run(args, capture_output=True)
        self.assertEqual(check.returncode, 2)
        self.assertEqual(check.stdout, b"")
        self.assertEqual(check.stderr.strip(), b"INDEX_CHANGED")
