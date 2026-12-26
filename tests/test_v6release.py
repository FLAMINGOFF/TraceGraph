"""Installer selection uses generated test keys and inert bytes. No installations."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from tools import platform_release as release
from tools.release_guard import sign


class NativePlans(unittest.TestCase):
    def test_default_has_no_side_effects(self):
        with patch("subprocess.run") as run:
            for platform, suffix in release.PLATFORMS.items():
                result = release.native(platform)
                self.assertTrue(result["installer"].endswith(suffix))
                self.assertFalse(result["signed"])
            run.assert_not_called()

    def test_host_and_timestamp_opt_in(self):
        with patch.object(release.sys, "platform", "darwin"), patch("subprocess.run") as run:
            for platform in ("darwin", "win32", "linux"):
                with self.assertRaises(ValueError):
                    release.native(platform, sign=True)
            run.assert_not_called()

    def test_verified_output_is_bound_to_current_version(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(release.sys, "platform", "linux"), \
                patch.object(release.distribute, "RELEASE", Path(folder)), \
                patch("subprocess.run") as run:
            with self.assertRaises(ValueError):
                release.native("linux", sign=True)
            path = Path(folder) / "bundle" / "deb" / release.native("linux")["installer"]
            path.parent.mkdir(parents=True)
            path.write_bytes(b"inert")
            receipt = release.native("linux", sign=True)
            self.assertTrue(receipt["signed"])
            self.assertEqual(receipt["sha256"], release.proof.digest(path))
            self.assertEqual(run.call_args.args[0][-1], "--sign")
            self.assertTrue(run.call_args.kwargs["check"])


@unittest.skipUnless(importlib.util.find_spec("nacl"), "needs PyNaCl")
class OfflineSelection(unittest.TestCase):
    def setUp(self):
        from nacl.signing import SigningKey
        self.key = SigningKey.generate()
        self.public = bytes(self.key.verify_key).hex()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.cache = self.dir / "cache"
        self.cache.mkdir()
        self.first = self.feed("5.0.0")
        self.second = self.feed("6.0.0")
        self.seed = self.choose("enroll", feed=self.first)
        self.digest = self.seed["active"]["sha256"]

    def feed(self, tag, platform="linux"):
        folder = self.dir / (platform + tag)
        folder.mkdir()
        package = folder / ("TraceGraph_" + tag + "_" + release.PLATFORMS[platform])
        package.write_bytes(b"inert-" + tag.encode())
        (folder / "release.json").write_bytes(sign(package, tag, self.key, int(time.time()) + 1800))
        return folder

    def choose(self, command, current="5.0.0", **kwargs):
        return release.select(command, self.cache, self.public, "linux", current=current, **kwargs)

    def fallback(self):
        return self.choose("rollback", current="6.0.0", previous="5.0.0", digest=self.digest)

    def test_restore_and_keep_high_water(self):
        updated = self.choose("advance", feed=self.second)
        self.assertEqual(updated["previous"], self.seed["active"])
        self.assertEqual(self.fallback()["active"], self.seed["active"])
        self.assertEqual(self.choose("status")["high"], "6.0.0")
        for feed in (self.first, self.second, self.feed("5.9.9")):
            with self.assertRaises(ValueError):
                self.choose("advance", feed=feed)
        self.assertEqual(self.choose("advance", feed=self.feed("6.0.1"))["high"], "6.0.1")

    def test_wrong_target_or_wrong_pin(self):
        from nacl.signing import SigningKey
        for feed in (self.feed("6.0.1", "darwin"), self.feed("6.0.1", "win32")):
            with self.assertRaises(ValueError):
                self.choose("advance", feed=feed)
        with self.assertRaises(ValueError):
            release.select("status", self.cache, bytes(SigningKey.generate().verify_key).hex(), "linux")
        with self.assertRaises(ValueError):
            self.choose("enroll", feed=self.first)
        self.assertEqual(self.choose("status"), self.seed)

    def test_rollback_requires_both_names_and_exact_hash(self):
        updated = self.choose("advance", feed=self.second)
        for current, previous, digest in (("6.0.1", "5.0.0", self.digest), ("6.0.0", "4.0.0", self.digest),
                                          ("6.0.0", "5.0.0", "a" * 64)):
            with self.assertRaises(ValueError):
                self.choose("rollback", current=current, previous=previous, digest=digest)
        self.assertEqual(self.choose("status"), updated)
        self.fallback()
        with self.assertRaises(ValueError):
            self.fallback()

    def test_invalid_expired_or_corrupt_package(self):
        updated = self.choose("advance", feed=self.second)
        with patch("time.time", return_value=time.time() + 7200), self.assertRaises(ValueError):
            self.fallback()
        _, path = release._slot(self.cache, self.seed["active"], "linux")
        path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.fallback()
        self.assertEqual(self.choose("status"), updated)

    def test_pointer_replacement_failure_and_retry(self):
        with patch.object(release.os, "replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.choose("advance", feed=self.second)
        self.assertEqual(self.choose("status"), self.seed)
        self.assertEqual(self.choose("advance", feed=self.second)["high"], "6.0.0")
        (self.cache / ".writer").mkdir()
        with self.assertRaises(FileExistsError):
            self.fallback()

    def test_invalid_manifest_or_content(self):
        package = next(self.second.glob("*.deb"))
        package.write_bytes(b"bad data")
        with self.assertRaises(ValueError):
            self.choose("advance", feed=self.second)
        manifest = self.second / "release.json"
        manifest.write_bytes(manifest.read_bytes() + b"\n")
        with self.assertRaises(ValueError):
            self.choose("advance", feed=self.second)
        self.assertEqual(self.choose("status"), self.seed)

    def test_pointer_paths_cannot_escape_cache(self):
        bogus = self.seed["active"] | {"manifest": "../other"}
        path = self.cache / "selected.json"
        path.write_bytes(release.proof.encode(self.seed | {"active": bogus}))
        with self.assertRaises(ValueError):
            self.choose("status")


if __name__ == "__main__":
    unittest.main()
