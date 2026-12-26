"""Operator interruptions using disposable synthetic cases only."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tracegraph import service, locker
from tracegraph.jobs import Monitors


class Recovery(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home/"cases"
        self.file = self.home/"selected.log"
        self.file.write_bytes(Path("fixtures/01_backward/events.jsonl").read_bytes().rstrip()+b"\n")
        self.source = dict(kind="replay", path=str(self.file), parquet=False, case_id="Lab")

    def wait_for(self, manager, test):
        until = time.monotonic()+15
        while time.monotonic() < until:
            value = manager.list()["jobs"][0]
            if test(value):
                return value
            time.sleep(.05)
        self.fail("timeout waiting for local watcher")

    def test_pause_resume_stop_and_rotation(self):
        with Monitors(self.root) as m:
            job = m.start(dict(**self.source,interval=1))
            observed = self.wait_for(m,lambda x: x["last"]["added"]==5)
            self.assertNotIn(self.file.name,json.dumps(observed))
            m.control(dict(**job,action="pause"))
            self.assertEqual(m.list()["jobs"][0]["status"],"paused")
            with self.assertRaisesRegex(ValueError,"ALREADY_WATCHING"):
                m.start(self.source)
            self.file.write_text(json.dumps(dict(id="x",host="H",actor="B",pid=1,
                                                 op="read",object="F",t=90))+"\n")
            m.control(dict(**job,action="resume"))
            self.wait_for(m,lambda x: x["last"].get("state")=="rotated")
            m.control(dict(**job,action="stop"))
            self.assertFalse(m.list()["jobs"])
        self.assertEqual(service.dispatch(self.root,"search",dict(case_id="Lab"))["total"],6)

    def test_watch_failure_and_retry(self):
        with Monitors(self.root) as m:
            self.file.unlink()
            job=m.start(self.source)
            self.assertEqual(self.wait_for(m,lambda x:x["status"]=="failed")["error"],"INVALID_SOURCE")
            self.file.write_bytes(Path("fixtures/01_backward/events.jsonl").read_bytes().rstrip()+b"\n")
            m.control(dict(**job,action="resume"))
            self.wait_for(m,lambda x: x["last"]["added"]==5)
            m.close("Lab")
            self.assertFalse(m.list()["jobs"])

    @unittest.skipUnless(importlib.util.find_spec("nacl"), "requires PyNaCl")
    def test_terminated_writer_preserves_last_committed_version(self):
        # Abruptly end a dedicated child during the SQLite commit interval.
        credentials=dict(user="Owner",password="demonstration only")
        data=dict(case_id="Lab")
        info=service.dispatch(self.root,"import",dict(**self.source,**credentials))
        child = """
from tracegraph import service,locker
import os,sys
root=sys.argv[1]
service.dispatch(root,"unlock",dict(case_id="Lab",user="Owner",password="demonstration only"))
write=locker._write
def interrupted(*args):
    write(*args)
    os._exit(33)
locker._write=interrupted
service.dispatch(root,"note",dict(case_id="Lab",text="interrupted"))
"""
        env = dict(os.environ,TRACEGRAPH_WORKDIR=str(self.home))
        p=subprocess.run([sys.executable,"-c",child,str(self.root)],env=env,timeout=30)
        self.assertEqual(p.returncode,33)
        self.assertEqual(service.dispatch(self.root,"notes",data)["notes"],[])
        self.assertEqual(service.dispatch(self.root,"manifest",data)["snapshot_id"],info["snapshot_id"])
        self.assertTrue(service.dispatch(self.root,"attest",data)["verified"])

    @unittest.skipUnless(importlib.util.find_spec("nacl"), "requires PyNaCl")
    def test_cancelled_first_conversion_can_be_retried(self):
        service.dispatch(self.root,"import",self.source)
        params=dict(user="Owner",password="demonstration only",case_id="Lab",confirm="Lab")
        with patch.object(locker,"_write",side_effect=ValueError("CANCELLED")):
            with self.assertRaisesRegex(ValueError,"CANCELLED"):
                service.dispatch(self.root,"protect",params)
        self.assertFalse(locker.exists(self.root,"Lab"))
        self.assertEqual(service.dispatch(self.root,"search",dict(case_id="Lab"))["total"],5)
        service.dispatch(self.root,"protect",params)
        self.assertTrue(locker.exists(self.root,"Lab"))
