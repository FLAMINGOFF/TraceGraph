"""Local incremental checkpoint storage and authenticated recovery."""
import importlib.util
import json
from hashlib import sha256
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from tracegraph import adapters, incremental, resilience, service, vault


class Incremental(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src, self.dest, self.repo = (self.home / name for name in ("src", "dest", "repo"))
        for path in (self.src, self.dest, self.repo):
            path.mkdir()
        self.archive = "TraceGraph-0123456789abcdef.tgcase"

    def sample(self, suffix=b"tail"):
        # Format-shaped fixtures exercise byte storage without opening a vault.
        files = {self.archive: vault.MAGIC.ljust(incremental.BLOCK, b"x") + suffix,
                 "policy.sqlite": b"SQLite format 3\0" + b"x"*32}
        manifest = dict(version=1, case="Lab", archive=self.archive,
                        files={k: sha256(v).hexdigest() for k, v in files.items()})
        raw = adapters.canonical(manifest).encode()
        receipt = sha256(raw).hexdigest()
        path = self.src / receipt
        path.mkdir()
        (path / "manifest.json").write_bytes(raw)
        for name, data in files.items():
            (path / name).write_bytes(data)
        return receipt

    def save(self, receipt):
        return incremental.pack(self.src, self.repo, "Lab", receipt)

    def restore(self, receipt):
        return incremental.materialize(self.dest, self.repo, "Lab", receipt)

    def test_generations_reuse_and_no_overwrite(self):
        a, b = self.sample(), self.sample(b"new")
        self.assertEqual(self.save(a)["added"], 3)
        repeated = self.save(a)
        self.assertEqual((repeated["added"], repeated["reused"]), (0, 3))
        changed = self.save(b)
        self.assertEqual((changed["added_bytes"], changed["reused"]), (3, 2))
        self.assertEqual(len(list(self.repo.glob("*.chunk"))), 4)
        self.restore(a)
        self.restore(b)
        for receipt in (a, b):
            for src in (self.src / receipt).iterdir():
                self.assertEqual((self.dest / receipt / src.name).read_bytes(), src.read_bytes())
            with self.assertRaises(ValueError):
                self.restore(receipt)

    def test_pinned_manifest_and_chunk_integrity(self):
        receipt = self.sample()
        self.save(receipt)
        index = self.repo / (receipt + ".index")
        original = index.read_bytes()
        for value in ("../file", sha256(b"tail").hexdigest()):
            record = json.loads(original)
            record["chunks"][self.archive][0] = value
            index.write_text(adapters.canonical(record))
            with self.assertRaises(ValueError):
                self.restore(receipt)
            with self.assertRaises(ValueError):
                self.save(receipt)
        index.write_bytes(original.replace(b"Lab", b"Bad"))
        with self.assertRaises(ValueError):
            self.restore(receipt)
        index.write_bytes(original)
        path = self.repo / (sha256(b"tail").hexdigest() + ".chunk")
        path.write_bytes(b"fail")
        with self.assertRaises(ValueError):
            self.save(receipt)
        with self.assertRaises(ValueError):
            self.restore(receipt)
        self.assertEqual(path.read_bytes(), b"fail")
        self.assertFalse((self.dest / receipt).exists())

    def test_substituting_valid_chunks_does_not_change_generation(self):
        first, second = self.sample(), self.sample(b"next")
        self.save(first)
        self.save(second)
        index = self.repo / (first + ".index")
        doc = json.loads(index.read_bytes())
        doc["chunks"][self.archive][-1] = sha256(b"next").hexdigest()
        index.write_text(adapters.canonical(doc))
        with self.assertRaises(ValueError):
            self.restore(first)
        self.assertFalse((self.dest / first).exists())
        self.assertTrue(self.restore(second)["verified"])

    def test_sync_fails_before_destination_is_visible(self):
        receipt = self.sample()
        self.save(receipt)
        with patch.object(incremental.resilience, "_sync", side_effect=OSError("failed sync")):
            with self.assertRaises(OSError):
                self.restore(receipt)
        self.assertFalse((self.dest / receipt).exists())
        self.assertTrue(self.restore(receipt)["verified"])

    def test_reject_wrong_inputs_and_interrupted_pack(self):
        receipt = self.sample()
        with self.assertRaises(ValueError):
            self.save("../escape")
        with self.assertRaises(ValueError):
            incremental.pack(self.src, self.repo, "Wrong", receipt)
        with patch.object(incremental.resilience, "_sync", side_effect=OSError("failed sync")):
            with self.assertRaises(OSError):
                self.save(receipt)
        self.assertFalse(list(self.repo.glob("*.index")))
        self.assertEqual(self.save(receipt)["added"], 0)
        (self.dest / receipt).mkdir()
        with self.assertRaises(ValueError):
            self.restore(receipt)
        (self.src / receipt / self.archive).write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            self.save(receipt)

    def test_symlink_chunk_is_never_followed(self):
        receipt = self.sample()
        self.save(receipt)
        path = next(self.repo.glob("*.chunk"))
        other = self.home / "original"
        path.rename(other)
        try:
            path.symlink_to(other)
        except OSError:
            self.skipTest("Symlinks unavailable")
        with self.assertRaises(ValueError):
            self.restore(receipt)
        with self.assertRaises(ValueError):
            self.save(receipt)

    @unittest.skipUnless(importlib.util.find_spec("nacl"), "needs PyNaCl")
    def test_policy_only_reuse_then_real_drill(self):
        root, target = self.home / "root", self.home / "recovered"
        auth = dict(user="Owner", password=secrets.token_urlsafe(26))

        def call(method, **params):
            return service.dispatch(root, method, dict(case_id="Lab", **params))

        call("import", kind="replay", path=Path("fixtures/01_backward/events.jsonl"),
             parquet=False, **auth)
        call("lock")
        a = resilience.checkpoint(root, "Lab", [self.src])["receipt"]
        self.save(a)
        size = next((self.src / a).glob("*.tgcase")).stat().st_size
        call("unlock", **auth)
        call("lock")
        b = resilience.checkpoint(root, "Lab", [self.src])["receipt"]
        self.assertNotEqual(a, b)
        stats = self.save(b)
        self.assertGreaterEqual(stats["reused_bytes"], size)
        self.assertGreater(stats["added_bytes"], 0)
        self.restore(b)
        result = resilience.recover(target, "Lab", [self.dest], b, auth["user"], auth["password"])
        self.assertTrue(result["verified"])
        self.assertFalse(target.exists())
