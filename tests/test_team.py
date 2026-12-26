"""Team access, rollback and reproducible investigation on synthetic evidence."""
from contextlib import closing
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tracegraph import service, locker, store


class Session(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.temp / "cases"
        self.path = self.temp / "training.jsonl"
        self.path.write_bytes(Path("fixtures/01_backward/events.jsonl").read_bytes())
        self.admin = dict(user="Operator", password="a demonstration passphrase")
        self.review = dict(user="Observer", password="another demonstration passphrase")
        self.base = dict(kind="replay", path=self.path, parquet=False)

    def call(self, action, **params):
        params.setdefault("case_id", "Training")
        return service.dispatch(self.root, action, params)

    def files(self):
        for p in self.root.rglob("*"):
            if p.is_file() and not p.is_symlink():
                yield p.read_bytes()


@unittest.skipUnless(importlib.util.find_spec("nacl"), "requires PyNaCl")
class Protected(Session):
    def test_ownership_viewer_revocation_and_rotation(self):
        self.call("import", **self.base, **self.admin)
        run = self.call("trace", seed="e5")
        self.call("grant", role="viewer", **self.review)
        self.call("note", assignee="Observer", text="Synthetic private finding", event_id="e2")
        self.call("lock")
        self.assertFalse((self.root / "Training").exists())
        for data in self.files():
            self.assertNotIn(b"Synthetic private finding", data)
            self.assertNotIn(self.path.read_bytes()[:30], data)
            self.assertNotIn(self.admin["password"].encode(), data)
        self.assertTrue(self.call("cases")["cases"][0]["locked"])
        with self.assertRaisesRegex(ValueError,"CASE_LOCKED"):
            self.call("search")
        with self.assertRaisesRegex(ValueError,"AUTH_FAILED"):
            self.call("unlock", user="Operator",password=self.review["password"])
        self.call("unlock", **self.review)
        self.assertEqual(self.call("notes")["notes"][0]["assignee"],"Observer")
        self.assertEqual(self.call("rerun",run_id=run["run_id"]),run)
        self.assertNotIn("raw", self.call("evidence",event_id="e5"))
        for action in ("import","grant","revoke","note","seal","sign","export","transfer","members"):
            with self.assertRaisesRegex(ValueError,"PERMISSION_DENIED"):
                self.call(action,path=self.temp)
        self.call("lock")
        self.call("unlock", **self.admin)
        self.call("revoke", user="Observer")
        self.assertEqual(len(self.call("members")["members"]), 1)
        with self.assertRaisesRegex(ValueError,"AUTH_FAILED"):
            self.call("unlock",**self.review)
        self.call("unlock", **self.admin)
        self.assertTrue(self.call("attest")["verified"])
        self.assertTrue(any("Observer" in a["detail"] for a in self.call("audit")["entries"]))

    def test_existing_case_and_fail_before_commit(self):
        info = self.call("import", **self.base)
        run = self.call("trace", seed="e5")
        with self.assertRaisesRegex(ValueError,"CONFIRM_CASE"):
            self.call("protect", **self.admin, confirm="wrong")
        self.call("protect", **self.admin, confirm="Training", snapshot_id=info["snapshot_id"])
        self.assertTrue(self.path.exists())
        self.assertFalse((self.root/"Training").exists())
        self.call("unlock", **self.admin)
        with patch.object(locker, "_write", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                self.call("note", text="not persisted")
        self.assertEqual(self.call("notes")["notes"], [])
        self.assertEqual(self.call("rerun",run_id=run["run_id"]),run)
        self.assertTrue(self.call("attest")["verified"])

    def test_policy_tamper_detected(self):
        self.call("import", **self.base, **self.admin)
        policy = self.root/".protected"/"Training"/"policy.sqlite"
        with closing(sqlite3.connect(policy)) as db, db:
            data = json.loads(db.execute("SELECT data FROM policy").fetchone()[0])
            data["count"] = 0
            db.execute("UPDATE policy SET data=?", (json.dumps(data),))
        with self.assertRaisesRegex(ValueError, "AUTH_FAILED"):
            self.call("search")

    def test_session_expiry_and_cross_case_rights(self):
        self.call("import", **self.base)
        self.call("import",case_id="Peer", **self.admin, **self.base)
        run = self.call("trace",seed="e5")
        params = dict(other_case_id="Peer", run_id=run["run_id"])
        self.assertTrue(self.call("compare", **params)["matches"])
        with patch.object(locker, "_TIMEOUT", -1):
            self.call("unlock", case_id="Peer", **self.admin)
        with self.assertRaisesRegex(ValueError,"CASE_LOCKED"):
            self.call("compare", **params)

    def test_membership_seen_by_second_process_and_resume_poll(self):
        self.call("import", **self.admin, **self.base)
        extra = self.temp / "follow.log"
        extra.write_text(json.dumps(dict(id="e6", t=60, host="H", actor="A", op="read", object="O", pid=90))+"\n")
        poll = dict(path=extra,kind="replay",parquet=False)
        self.assertEqual(self.call("poll", **poll)["added"], 1)
        self.call("lock")
        self.call("unlock", **self.admin)
        self.assertEqual(self.call("poll",**poll)["state"],"idle")
        proc = subprocess.run([sys.executable,"-m","tracegraph","search","--case","Training",
                               "--root",str(self.root)],capture_output=True)
        self.assertNotEqual(proc.returncode,0)
        self.assertIn(b"CASE_LOCKED",proc.stderr)

    def test_report_signed_and_independent_verify(self):
        self.call("import", **self.base)
        run = self.call("trace",seed="e5")
        opt = dict(path=self.temp, run_id=run["run_id"], brief=True, formats=["html"])
        result = self.call("sign", **opt, password=self.admin["password"])
        dest = self.temp / result["folder"]
        self.assertTrue((dest/"brief.en.md").is_file())
        self.assertTrue((dest/"brief.zh.md").is_file())
        self.assertFalse(self.call("verify", path=dest)["trusted"])
        self.assertTrue(self.call("verify", path=dest, fingerprint=result["fingerprint"])["trusted"])
        out = subprocess.check_output([sys.executable,"tools/verify_report.py",str(dest),
                                       "--fingerprint",result["fingerprint"],"--evidence",str(self.path)])
        self.assertEqual(json.loads(out)["checked_sources"],1)
        with self.assertRaisesRegex(ValueError,"SIGNER_MISMATCH"):
            self.call("verify",path=dest,fingerprint="0"*64)
        with self.assertRaisesRegex(ValueError,"SIGNING_PASSWORD"):
            self.call("sign",**opt,password=self.review["password"])
        with (dest/"report.md").open("ab") as f:
            f.write(b"addition")
        with self.assertRaisesRegex(ValueError,"INVALID_PACKAGE"):
            self.call("verify",path=dest,fingerprint=result["fingerprint"])


class WhatIf(Session):
    def test_reinfer_order_keep_original(self):
        self.call("import", **self.base)
        run = self.call("trace",seed="e5")
        ref = dict(run_id=run["run_id"])
        trial = self.call("counterfactual", **ref, exclude=["e2"])
        self.assertEqual(trial["removed"],["e1","e2"])
        self.assertEqual(self.call("counterfactual", **ref, strict=True)["after"],1)
        self.assertEqual(self.call("counterfactual", **ref, rank=True)["ranking"][0]["event_id"],"e2")
        with self.assertRaisesRegex(ValueError,"INVALID_EXCLUSION"):
            self.call("counterfactual", **ref, exclude=["e5"])
        self.assertEqual(self.call("rerun",**ref),run)

    def test_shift_breaks_network_path(self):
        ref = self.call("demo")
        run = service.dispatch(self.root,"trace",dict(**ref,max_hops=7))
        scenario = dict(case_id="Demo-01", run_id=run["run_id"],host_offsets={"LAB-01":5_000_000})
        result = self.call("counterfactual",**scenario)
        self.assertLess(result["after"],result["before"])
        self.assertIn("network", [e[2] for e in result["lost_links"]])
        self.assertEqual(self.call("rerun",case_id="Demo-01",run_id=run["run_id"]),run)

    def test_hot_update_rebuilds_alternate_version(self):
        rows = [
            dict(id=key,host="H",actor=key,object="F",t=n,pid=n+40,op=op)
            for n,(key,op) in enumerate([("a","replace"),("b","replace"),("c","read")],1)]
        self.path.write_text("".join(json.dumps(row)+"\n" for row in rows))
        self.call("import", **self.base)
        run = self.call("trace", seed="c")
        diff = self.call("counterfactual",run_id=run["run_id"],exclude=["b"])
        self.assertEqual(diff["added"],["a"])
        self.assertEqual(list(diff["new_links"][0]),["a","c","version"])

    def test_checkpoint_cancellation_and_publish_failure(self):
        initial = self.call("import", **self.base)
        with patch.object(store.os, "replace", side_effect=OSError(28, "Disk full")):
            with self.assertRaisesRegex(ValueError, "INGEST_FAILED"):
                self.call("import",**self.base,offset_us=2)
        self.assertEqual(self.call("manifest")["snapshot_id"],initial["snapshot_id"])
        self.call("import",**self.base,offset_us=2)
        self.assertTrue(self.call("attest")["verified"])
