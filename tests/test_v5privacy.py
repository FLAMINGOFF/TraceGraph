"""All sources and key material are created in a temporary private directory."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

try:
    import nacl
except ImportError:
    nacl = None
else:
    from nacl.exceptions import CryptoError
    from tracegraph import privacy as p


@unittest.skipUnless(nacl, "requires PyNaCl")
class Privacy(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.folder/"derivatives.db"
        self.owner = self.folder/"owner.key"
        self.alice = self.folder/"alice.key"
        self.bob = self.folder/"bob.key"
        self.out = self.folder/"fields.jsonl"
        self.source = self.folder/"source.jsonl"
        self.source.write_text('{"label":"red","name":"syntheticName","extra":"privateData"}\n'
                               '{"label":"green","name":null}\n{"label":"red"}\n')
        self.trust = p.keygen(self.owner, "owner")["public"]
        self.a = p.keygen(self.alice, "reader")["public"]
        self.b = p.keygen(self.bob, "reader")["public"]
        self.grants = [("review", self.a, "label"), ("triage", self.b, "label,name")]
        self.assertEqual(p.init(self.db, self.owner, 600)["public"], self.trust)

    def seal(self):
        return p.seal(self.db, self.owner, self.source, self.grants, 1)["id"]

    def count(self, milli=200):
        return p.count(self.db, self.owner, self.source, "label", "red", milli)

    def test_separate_fields_no_ungranted_values_or_disk_plaintext(self):
        artifact = self.seal()
        disk = self.db.read_bytes()
        for value in (b"privateData", b"syntheticName", b"green"):
            self.assertNotIn(value, disk)
        p.reveal(self.db, self.trust, artifact, "review", self.alice, self.out)
        self.assertEqual(list(map(json.loads, self.out.read_text().splitlines())),
                         [{"label": "red"}, {"label": "green"}, {"label": "red"}])
        out2 = self.folder/"triage.jsonl"
        p.reveal(self.db, self.trust, artifact, "triage", self.bob, out2)
        self.assertEqual(list(map(json.loads, out2.read_text().splitlines())),
                         [{"label": "red", "name": "syntheticName"},
                          {"label": "green", "name": None}, {"label": "red"}])
        if os.name == "posix":
            for private in [self.db, self.owner, self.alice, self.bob, out2]:
                self.assertEqual(private.stat().st_mode & 0o777, 0o600)

    def test_role_spoof_and_wrong_trust(self):
        artifact = self.seal()
        for trust, role, path in [(self.trust, "triage", self.alice),
                                  (self.trust, "unknown", self.bob),
                                  (self.a, "review", self.alice),
                                  (self.trust, "review", self.owner)]:
            with self.assertRaises(ValueError):
                p.reveal(self.db, trust, artifact, role, path, self.out)
        self.assertFalse(self.out.exists())

    def test_signed_projection_rejects_tampering_and_swaps(self):
        first, second = self.seal(), self.seal()
        with closing(sqlite3.connect(self.db)) as con, con:
            raw = con.execute("SELECT signed FROM derivatives WHERE id=?", (second,)).fetchone()[0]
            con.execute("UPDATE derivatives SET signed=? WHERE id=?", (raw, first))
            altered = raw[:-1] + bytes([raw[-1] ^ 1])
            con.execute("UPDATE derivatives SET signed=? WHERE id=?", (altered, second))
        with self.assertRaises(ValueError):
            p.reveal(self.db, self.trust, first, "review", self.alice, self.out)
        with self.assertRaises(CryptoError):
            p.reveal(self.db, self.trust, second, "review", self.alice, self.out)
        self.assertFalse(self.out.exists())

    def test_ttl_early_erase_never_targets_source_or_resets_spending(self):
        original = self.source.read_bytes()
        self.count()
        with patch("tracegraph.privacy.time.time", return_value=100):
            first = self.seal()
            self.assertEqual(p.erase(self.db, self.owner)["erased"], 0)
        with patch("tracegraph.privacy.time.time", return_value=3700):
            second = self.seal()
            with self.assertRaisesRegex(ValueError, "EXPIRED"):
                p.reveal(self.db, self.trust, first, "review", self.alice, self.out)
            self.assertEqual(p.erase(self.db, self.owner), {"erased": 1, "remaining_milli": 400})
            with self.assertRaisesRegex(ValueError, "NOT_FOUND"):
                p.reveal(self.db, self.trust, first, "review", self.alice, self.out)
            p.reveal(self.db, self.trust, second, "review", self.alice, self.out)
            with self.assertRaises(ValueError):
                p.erase(self.db, self.owner, str(self.source))
            self.assertEqual(p.erase(self.db, self.owner, second)["erased"], 1)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertTrue(self.out.exists())
        self.assertEqual(self.count()["remaining_milli"], 200)

    def test_existing_output_and_budget_are_never_overwritten(self):
        artifact = self.seal()
        original = self.source.read_bytes()
        with self.assertRaises(FileExistsError):
            p.reveal(self.db, self.trust, artifact, "review", self.alice, self.source)
        self.assertEqual(self.source.read_bytes(), original)
        with self.assertRaises(FileExistsError):
            p.init(self.db, self.owner, 5000)
        with self.assertRaises(FileExistsError):
            p.keygen(self.owner, "owner")
        self.assertEqual(self.count()["remaining_milli"], 400)

    def test_wrong_owner_and_unrelated_database(self):
        another = self.folder/"other.key"
        p.keygen(another, "owner")
        with self.assertRaisesRegex(ValueError, "WRONG_OWNER"):
            p.erase(self.db, another)
        with self.assertRaisesRegex(ValueError, "WRONG_OWNER"):
            p.count(self.db, another, self.source, "label", "red", 10)
        unrelated = self.folder/"other.db"
        unrelated.touch(mode=0o600)
        with self.assertRaisesRegex(ValueError, "WRONG_DATABASE"):
            p.erase(unrelated, self.owner)

    def test_invalid_fields_and_rows(self):
        for grants in ([self.grants[0]] * 2, [("view", self.a, "label,*")],
                       [("a", self.a, "label"), ("b", self.a, "name")],
                       [("x", self.a, "label,label")]):
            with self.assertRaises(ValueError):
                p.seal(self.db, self.owner, self.source, grants, 1)
        for row in ['{"label":{"a":"b"}}', '{"label":"x","label":"y"}',
                    '{"label":Infinity}', 'null']:
            self.source.write_text(row)
            with self.assertRaises(ValueError):
                self.seal()

    @unittest.skipUnless(os.name == "posix", "POSIX mode checks")
    def test_unsafe_files(self):
        link = self.folder/"db-link"
        link.symlink_to(self.db)
        with self.assertRaises(ValueError):
            p.erase(link, self.owner)
        self.owner.chmod(0o640)
        with self.assertRaises(ValueError):
            self.count()

    def test_noise_integer_sampler_and_clipping(self):
        with patch("tracegraph.privacy.secrets.randbelow", side_effect=[999, 0, 1000, 1199]) as draw:
            self.assertEqual(self.count(), {"noisy_count": 4, "unit": "row",
                                            "epsilon_milli": 200, "remaining_milli": 400})
            self.assertEqual(draw.call_args.args, (1200,))
        with patch("tracegraph.privacy._geometric", side_effect=[0, 4]):
            self.assertEqual(self.count()["noisy_count"], 0)

    def test_failed_source_or_invalid_budget_and_fresh_filenames(self):
        for invalid in (-1, 0, 1, 9, 200.5, 1001):
            with self.assertRaises(ValueError):
                self.count(invalid)
        self.source.write_text("[")
        with self.assertRaises(ValueError):
            self.count()
        self.source = self.folder/"renamed.jsonl"
        self.source.write_text("{}")
        self.assertEqual(self.count(600)["remaining_milli"], 0)
        with self.assertRaisesRegex(ValueError, "BUDGET_EXCEEDED"):
            self.count(10)

    def test_concurrent_budget_guard(self):
        def run(_):
            try:
                return self.count()["remaining_milli"]
            except ValueError as err:
                self.assertEqual(str(err), "BUDGET_EXCEEDED")
                return -1
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sorted(pool.map(run, range(6))), [-1, -1, -1, 0, 200, 400])

    def test_command_roundtrip_and_no_plaintext_in_errors(self):
        common = ["--db", str(self.db), "--owner", str(self.owner)]
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(p.main(["seal", *common, "--source", str(self.source), "--ttl-hours",
                                     "24", "--grant", "review", self.a, "name"]), 0)
            artifact = json.loads(output.getvalue())["id"]
            self.assertEqual(p.main(["reveal", "--db", str(self.db), "--trust", self.trust,
                                     "--role", "review", "--id", artifact,
                                     "--reader", str(self.alice), "--out", str(self.out)]), 0)
            self.assertEqual(p.main(["erase", *common, "--id", artifact]), 0)
            self.assertEqual(p.main(["purge", *common]), 0)
        self.assertNotIn("syntheticName", output.getvalue())
        with redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(p.main(["erase", *common, "--id", "syntheticName"]), 1)
        self.assertNotIn("syntheticName", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
