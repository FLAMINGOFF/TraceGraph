"""Synthetic parity and safety checks. No GPU is required to check the projection."""
from array import array
from contextlib import closing
import json
from pathlib import Path
from random import Random
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.gpu import frontier
from tools import graph_index
from tracegraph.analytics_index import Index, walk


def fixture(path, n, links, backward):
    # Independent standard-library encoder for the small test DAG.
    rows = [[] for _ in range(n)]
    for x,y,kind in links:
        if backward:
            x,y = y,x
        rows[x].append(((abs(y-x)-1)<<2) | kind)
    offsets = [0]
    payload = bytearray()
    for row in rows:
        for code in row:
            while code > 127:
                payload.append(128 | (code & 127))
                code >>= 7
            payload.append(code)
        offsets.append(len(payload))
    head = struct.pack("<8sIIQI", b"TGCSR001", int(backward), n, len(links), len(payload))
    path.write_bytes(head+struct.pack(f"<{n+1}I",*offsets)+payload)


class Frontier(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_random_index_and_distances(self):
        rng = Random(901)
        edges = [(i,rng.randrange(i+1,90),rng.randrange(4)) for i in range(89) for _ in range(3)]
        for backward in (False, True):
            path = self.home/"sample.csr"
            fixture(path,90,edges,backward)
            with closing(Index(path,mapped=True)) as index:
                for strict in (False,True):
                    for lo,hi in ((0,90),(5,85)):
                        off,targets = frontier.convert(index,lo,hi,strict)
                        for seed in (lo,17,55,hi-1):
                            expected = [frontier.UNKNOWN]*(hi-lo)
                            for depth in range(7):
                                actual = frontier.cpu(off,targets,seed-lo,depth)
                                nodes, _, _ = walk(index,seed,strict=strict,lo=lo,hi=hi,
                                                   max_hops=depth,max_nodes=2000,max_edges=6000)
                                # The bounded preview can stop when it first crosses the
                                # final depth. Every vertex in this level is already queued.
                                for node in nodes:
                                    expected[node-lo] = min(expected[node-lo],depth)
                                self.assertEqual(actual.tolist(),expected)

    def test_duplicate_edges_cycles_and_empty_rows(self):
        off = array("I",[0,3,5,6,6,6])
        neighbors = array("I",[1,1,2,2,3,0])
        result = frontier.cpu(off,neighbors,0,6)
        self.assertEqual(result.tolist(),[0,1,1,2,frontier.UNKNOWN])
        self.assertEqual(frontier.cpu(array("I",[0,0]),array("I"),0,0).tolist(),[0])
        self.assertIsNone(frontier.compare("cpu",off,neighbors,0,4)["matched"])

    def test_reject_bad_offsets_targets_and_gpu_results(self):
        for offsets,targets in [([0,1,0],[]),([0,1],[1]),([1,1],[0]),([0,1,2],[0])]:
            with self.assertRaises(ValueError):
                frontier.cpu(array("I",offsets),array("I",targets),0,10)
        with patch.object(frontier,"cuda",return_value=array("I",[0,0])):
            with self.assertRaisesRegex(ValueError,"GPU_DISTANCE_MISMATCH"):
                frontier.compare("cuda",array("I",[0,1,1]),array("I",[1]),0,5)

    def test_pinned_cli_and_modified_index(self):
        for backwards, name in ((True,"backward.csr"),(False,"forward.csr")):
            fixture(self.home/name,4,[(0,1,0),(1,2,3),(0,3,1)],backwards)
        (self.home/"identities.sqlite").write_bytes(b"no IDs used by this test")
        checks = {item.name:graph_index._digest(item) for item in self.home.iterdir()}
        manifest = self.home/"index.json"
        manifest.write_text(json.dumps(dict(case_id="Lab",snapshot_id="snapshot",sha256=checks)))
        cmd = [sys.executable,frontier.__file__,"--index",str(self.home),"--case","Lab",
               "--snapshot","snapshot","--digest",graph_index._digest(manifest),"--strict"]
        result = json.loads(subprocess.check_output(cmd))
        self.assertEqual(result["at_depth"][:3],[1,1,0])
        (self.home/"forward.csr").write_bytes(b"modified")
        r = subprocess.run(cmd,capture_output=True)
        self.assertNotEqual(r.returncode,0)
        self.assertEqual(r.stdout,b"")


if __name__ == "__main__":
    unittest.main()
