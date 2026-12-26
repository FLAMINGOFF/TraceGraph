"""Synthetic local append files and cursor recovery in committed manifests."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tracegraph import live, service, store


def line(n):
    return (json.dumps({"id":str(n),"t":n,"host":"h","actor":"p","object":"o","op":"read"})+"\n").encode()


class Tail(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cases"
        self.input = self.home / "different name"
        self.params = dict(case_id="Local", kind="replay", path=self.input, parquet=False)

    def poll(self, **kwargs):
        return service.dispatch(self.root, "poll", {**self.params, **kwargs})

    def call(self, method, **kwargs):
        return service.dispatch(self.root, method, dict(case_id="Local", **kwargs))

    def test_newline_rotation_and_evidence_coordinates(self):
        self.input.write_bytes(line(1)[:-1])
        before = self.poll()
        self.assertEqual((before['state'],before['snapshot_id'],before['offset']),('partial',None,0))
        self.input.write_bytes(line(1) + line(2)[:9])
        a = self.poll()
        self.assertEqual((a['state'],a['added'],a['backlog']),("imported",1,9))
        self.assertEqual(self.poll()["state"], "partial")
        self.input.write_bytes(line(1) + line(2))
        b = self.poll()
        self.assertEqual(b["added"], 1)
        self.assertEqual(self.poll()["state"], "idle")
        proof = self.call("evidence",event_id="2")
        self.assertEqual((proof["stream_generation"],proof["stream_offset"],proof["stream_line_no"]),
                         (0,len(line(1)),2))
        self.assertTrue(proof["verified"])
        self.assertEqual(self.call("search",snapshot_id=a["snapshot_id"])["total"],1)
        self.input.rename(self.home/"first")
        self.input.write_bytes(line(3))
        self.assertEqual(self.poll()["state"],"rotated")
        self.input.write_bytes(line(4) + line(5))
        self.assertEqual(self.poll()["state"],"rotated")
        self.assertEqual(self.call("evidence",event_id="4")["stream_generation"],2)
        self.assertEqual(self.call("search")["total"],5)
        self.assertNotIn(self.input.name,json.dumps(self.call("manifest")))
        self.assertEqual(len(self.call("snapshots")["snapshots"]),4)
        self.assertTrue(self.call("attest")["verified"])

    def test_equal_ranges_are_separate_observations(self):
        record = b'{"ts":123,"uid":"C","id.orig_h":"192.0.2.1"}\n'
        self.input.write_bytes(record*2)
        with patch.object(live,"MAX_CHUNK",len(record)):
            first = self.poll(kind="zeek")
            second = self.poll(kind="zeek")
        self.assertEqual((first['backlog'],second['backlog']),(len(record),0))
        self.assertEqual(self.call("search")["total"],2)
        self.assertEqual(len(self.call('manifest')["sources"]),2)
        self.assertEqual(self.call('attest')["sources"],1)
        self.poll(kind="zeek",case_id="Together")
        once = service.dispatch(self.root,"timeline",dict(case_id="Together"))
        self.assertEqual([e["id"] for e in self.call("timeline")["events"]],
                         [e["id"] for e in once["events"]])
        self.assertEqual(len(self.call("timeline")["hosts"]),1)

    def test_restart_after_write_failure_cancellation_and_conflicts(self):
        self.input.write_bytes(line(1))
        first = self.poll()
        self.input.write_bytes(line(1)+line(2)+b'invalid\n')
        real_replace = os.replace

        def fail(src, dst):
            if Path(dst).name == "HEAD":
                raise OSError(28, "disk full")
            return real_replace(src,dst)

        with patch.object(store.os,"replace",side_effect=fail), self.assertRaisesRegex(ValueError,"INGEST_FAILED"):
            self.poll()
        self.assertEqual(store.current(self.root,"Local"),first["snapshot_id"])
        with self.assertRaisesRegex(ValueError,"CANCELLED"):
            live.poll(self.root,"Local",self.params,cancelled=lambda:True)
        with self.assertRaisesRegex(ValueError,"STREAM_PROFILE_CHANGED"):
            self.poll(offset_us=1)
        next_batch = self.poll()
        self.assertEqual((next_batch["added"],next_batch["rejected"]),(1,1))
        self.input.write_bytes(self.input.read_bytes()+line(2)+line(1).replace(b'"h"',b'"x"'))
        result = self.poll()
        self.assertEqual((result["duplicates"],result["conflicts"]),(1,1))
        self.assertEqual(self.call("search")["total"],1)

    def test_never_treat_binary_or_compressed_as_stream(self):
        for data in (b"\x1f\x8bhello\n", b"ElfFile\x00\n", b"#separator \\x09\n"):
            self.input.write_bytes(data)
            with self.assertRaisesRegex(ValueError,"STREAM_TEXT_ONLY"):
                self.poll()
        self.input.write_bytes(line(1))
        with self.assertRaisesRegex(ValueError,"STREAM_TEXT_ONLY"):
            self.poll(kind="pcap")
        with patch.object(live,"MAX_CHUNK",10), self.assertRaisesRegex(ValueError,"LINE_LIMIT"):
            self.poll()
        with self.assertRaisesRegex(ValueError,"INVALID_SOURCE"):
            self.poll(path=self.root/"untrusted.txt")

    @unittest.skipUnless(find_spec("nacl"),"PyNaCl not installed")
    def test_compatible_with_archive_and_protected_workspaces(self):
        password = "private offline test"
        self.input.write_bytes(line(1))
        self.poll()
        backup = self.call("seal",path=self.home,password=password)
        target = self.home / "second"
        service.dispatch(target,"restore",dict(case_id="Local",path=self.home/backup["folder"],password=password))
        self.assertEqual(service.dispatch(target,"poll",self.params)["state"],"idle")
        self.call("protect",user="Alice",password=password,confirm="Local")
        self.call("unlock",user="Alice",password=password)
        self.input.write_bytes(line(1) + line(2))
        self.assertEqual(self.poll()["added"],1)
        self.assertEqual(self.poll()["state"],"idle")
        self.assertEqual(self.call("search")["total"],2)
        self.assertFalse((self.root/"Local").exists())
        self.call("lock")

    def test_cli_restart_keeps_position(self):
        self.input.write_bytes(line(1))
        cmd = [sys.executable, "-m", "tracegraph", "poll", "--case", "Local", "--root",str(self.root),
               "--path",str(self.input),"--kind","replay"]
        self.assertEqual(json.loads(subprocess.check_output(cmd))["added"],1)
        self.assertEqual(json.loads(subprocess.check_output(cmd))["state"],"idle")
