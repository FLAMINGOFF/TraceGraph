"""Only inert byte strings. Test keys are ephemeral and never written to disk."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from tools.release_guard import sign
from tracegraph import updates


@unittest.skipUnless(importlib.util.find_spec("nacl"),"requires PyNaCl")
class StartupUpdates(unittest.TestCase):
    def setUp(self):
        from nacl.signing import SigningKey
        self.signer=SigningKey.generate()
        tmp=self.enterContext(tempfile.TemporaryDirectory())
        self.feed=Path(tmp)/"feed"
        self.dest=Path(tmp)/"staging"
        self.feed.mkdir()
        self.dest.mkdir()
        self.pointer=self.dest/"staged.json"
        self.enterContext(patch.dict(os.environ,TRACEGRAPH_UPDATE_FEED=str(self.feed),
            TRACEGRAPH_UPDATE_STAGING=str(self.dest),TRACEGRAPH_UPDATE_PUBLIC=bytes(self.signer.verify_key).hex()))
        self.enterContext(patch.object(updates,"__version__","7.0.0"))
        self.enterContext(patch.object(updates,"_suffix",return_value="amd64.deb"))
        self.deadline=int(time.time()+7200)

    def release(self,tag="7.1.0",content=b"inert",suffix="amd64.deb"):
        f=self.feed/f"TraceGraph_{tag}_{suffix}"
        f.write_bytes(content)
        (self.feed/"release.json").write_bytes(sign(f,tag,self.signer,self.deadline))
        return self.dest/f.name

    def test_repeat_verifies_both_copies(self):
        out=self.release()
        first=updates.auto_stage()
        with patch.object(updates.os,"replace",side_effect=AssertionError("unexpected replacement")):
            self.assertEqual(updates.auto_stage(),first)
        self.assertEqual(out.read_bytes(),b"inert")
        for path in (out,self.feed/out.name):
            path.write_bytes(b"other")
            with self.assertRaises(ValueError):
                updates.auto_stage()
            path.write_bytes(b"inert")
        self.assertRaises(ValueError,updates.stage,self.feed,self.dest,
                          bytes(self.signer.verify_key).hex(),"7.0.0")

    def test_no_downgrade_or_reissue(self):
        self.release()
        updates.auto_stage()
        pin=self.pointer.read_bytes()
        for value in ("7.0.0","7.0.9","7.1.0"):
            self.release(value,b"other")
            with self.assertRaises(ValueError):
                updates.auto_stage()
            self.assertEqual(pin,self.pointer.read_bytes())
        self.release("7.2.0",suffix="aarch64.dmg")
        with self.assertRaises(ValueError):
            updates.auto_stage()
        self.assertEqual(pin,self.pointer.read_bytes())

    def test_restart_after_interrupted_promotion(self):
        self.release()
        updates.auto_stage()
        old=self.pointer.read_bytes()
        self.release("8.0.0")
        with patch.object(updates.os,"replace",side_effect=OSError),self.assertRaises(OSError):
            updates.auto_stage()
        self.assertEqual(old,self.pointer.read_bytes())
        self.release("7.9.0")
        with self.assertRaises(ValueError):
            updates.auto_stage()
        self.release("8.0.0")
        self.assertEqual("8.0.0",updates.auto_stage()["release"])
        self.assertEqual((self.feed/"release.json").read_bytes(),self.pointer.read_bytes())

    def test_concurrent_and_expired(self):
        self.release()
        with ThreadPoolExecutor(max_workers=3) as pool:
            results=list(pool.map(lambda _:updates.auto_stage()["release"],range(3)))
        self.assertEqual(results,["7.1.0"]*3)
        with patch.object(updates.time,"time",return_value=self.deadline), self.assertRaises(ValueError):
            updates.auto_stage()
        self.release("7.2.0")
        self.pointer.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            updates.auto_stage()


class Architecture(unittest.TestCase):
    def test_native_targets(self):
        for system,arch,suffix in (("linux","x86_64","amd64.deb"),("darwin","arm64","aarch64.dmg"),
                                   ("win32","AMD64","x64-setup.exe")):
            with patch.object(updates.sys,"platform",system),patch.object(updates.platform,"machine",return_value=arch):
                self.assertEqual(updates._suffix(),suffix)
        with patch.object(updates.platform,"machine",return_value="unknown"),self.assertRaises(ValueError):
            updates._suffix()
