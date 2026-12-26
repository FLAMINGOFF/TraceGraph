"""Optional offline shortest-hop projection from an authenticated TraceGraph topology.

Backends compute a complete distance vector for the requested induced window.
No identifiers or source text leave the process. A local Metal subprocess
receives only numeric CSR data. This tool does not replace evidence queries.
"""
from __future__ import annotations

import argparse
from array import array
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import struct
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tracegraph.analytics_index import Index
from tools import graph_index

UNKNOWN = 2**32-1
MAX_NODES = 4_000_000
MAX_EDGES = 24_000_000


def check(flag, message="INVALID_FRONTIER"):
    if not flag:
        raise ValueError(message)


def convert(index, lo, hi, strict):
    check(type(strict) is bool and 0 <= lo < hi <= index.count and hi-lo <= MAX_NODES)
    offsets, neighbors = array("I",[0]), array("I")
    scanned = 0
    for i in range(lo,hi):
        for v, kind in index.neighbors(i):
            scanned += 1
            check(scanned <= 2*MAX_EDGES, "EDGE_SCAN_BUDGET")
            if (not strict or kind!="actor") and lo <= v < hi:
                check(len(neighbors)<MAX_EDGES, "EDGE_BUDGET")
                neighbors.append(v-lo)
        offsets.append(len(neighbors))
    return offsets,neighbors


def validate(offsets, targets, seed, hops):
    n = len(offsets)-1
    check(1<=n<=MAX_NODES and 0<=seed<n and 0<=hops<=100 and len(targets)<=MAX_EDGES)
    check(offsets[0]==0 and offsets[-1]==len(targets))
    check(all(offsets[i] <= offsets[i+1] for i in range(n)) and all(0<=t<n for t in targets))
    check(offsets.typecode==targets.typecode=="I" and targets.itemsize==4 and sys.byteorder=="little")
    return n


def cpu(offsets, targets, seed, hops):
    n = validate(offsets,targets,seed,hops)
    levels = array("I",[UNKNOWN])*n
    levels[seed] = 0
    active = array("I",[seed])
    for depth in range(1,hops+1):
        following = array("I")
        for i in active:
            for j in range(offsets[i], offsets[i+1]):
                dest = targets[j]
                if levels[dest]==UNKNOWN:
                    levels[dest] = depth
                    following.append(dest)
        if not following:
            break
        active = following
    return levels


# Only trusted fixed source reaches NVRTC. Every argument is either UInt32 or a numeric array.
KERNEL = r"""
extern "C" __global__
void expand(const unsigned int* offsets, const unsigned int* targets,
            unsigned int* levels, unsigned int nodes, unsigned int depth) {
    unsigned int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= nodes || atomicAdd(levels+i, 0u) != depth) return;
    for (unsigned int j = offsets[i]; j < offsets[i+1]; j++) {
        atomicMin(levels+targets[j], depth+1u);
    }
}
"""


def cuda(offsets, targets, seed, hops):
    n = validate(offsets,targets,seed,hops)
    import cupy as cp
    import numpy as np
    check(cp.cuda.runtime.getDeviceCount()>0,"NO_CUDA_DEVICE")
    launch = cp.RawKernel(KERNEL, "expand")
    a, b = [cp.asarray(np.frombuffer(buf, dtype=np.uint32)) for buf in (offsets,targets)]
    levels = cp.full(n, UNKNOWN, dtype=cp.uint32)
    levels[seed] = 0
    # Separate kernel launches on one stream order levels globally.
    for step in range(hops):
        launch(((n+255)//256,), (256,), (a,b,levels,np.uint32(n),np.uint32(step)))
    result = array("I")
    result.frombytes(cp.asnumpy(levels).tobytes())
    return result


def metal(offsets, targets, seed, hops):
    n = validate(offsets,targets,seed,hops)
    check(sys.platform=="darwin","METAL_REQUIRES_MACOS")
    source = Path(__file__).resolve().with_name("Frontier.swift")
    check(source.is_file() and not source.is_symlink())
    packet = struct.pack("<4sIIII",b"TGF5",n,len(targets),seed,hops)+offsets.tobytes()+targets.tobytes()
    job = subprocess.run(["/usr/bin/xcrun","swift",str(source)],input=packet,
                         stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=180,check=False)
    check(job.returncode==0 and len(job.stdout)==n*4,"METAL_BACKEND_FAILED")
    result = array("I")
    result.frombytes(job.stdout)
    return result


def compare(backend, offsets, targets, seed, hops):
    start = perf_counter()
    expected = cpu(offsets,targets,seed,hops)
    cpu_ms = round((perf_counter()-start)*1000,3)
    elapsed = None
    if backend!="cpu":
        runner = {"cuda":cuda, "metal":metal}[backend]
        start = perf_counter()
        actual = runner(offsets,targets,seed,hops)
        elapsed = round((perf_counter()-start)*1000,3)
        check(actual==expected,"GPU_DISTANCE_MISMATCH")
    counts = Counter(expected)
    return dict(backend=backend,nodes=len(expected),edges=len(targets),
                at_depth=[counts[i] for i in range(hops+1)],unvisited=counts[UNKNOWN],
                cpu_ms=cpu_ms,backend_ms=elapsed,matched=True if elapsed is not None else None,
                topology_only=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo",action="store_true")
    source.add_argument("--index",type=Path)
    p.add_argument("--digest")
    p.add_argument("--case")
    p.add_argument("--snapshot")
    p.add_argument("--lo", type=int, default=0)
    p.add_argument("--hi", type=int)
    p.add_argument("--seed",type=int,default=0,help="Absolute ordinal, not an event ID")
    p.add_argument("--hops",type=int,default=6)
    p.add_argument("--direction",choices=("forward","backward"),default="forward")
    p.add_argument("--strict",action="store_true")
    p.add_argument("--backend",choices=("cpu","metal","cuda"),default="cpu")
    args = p.parse_args()
    if args.demo:
        check(not any([args.digest,args.case,args.snapshot,args.strict,args.lo,args.hi is not None])
              and args.direction=="forward")
        off, targets = array("I",[0,2,3,5,6,7,7,7]),array("I",[1,2,3,3,4,5,5])
    else:
        check(args.digest and args.case and args.snapshot)
        graph_index.verify(args.index,args.digest,args.case,args.snapshot)
        path = args.index/(args.direction+".csr")
        with closing(Index(path,mapped=True)) as index:
            check(index.backward==(args.direction=="backward"))
            hi = index.count if args.hi is None else args.hi
            off, targets = convert(index,args.lo,hi,args.strict)
        graph_index.verify(args.index,args.digest,args.case,args.snapshot)
    result = compare(args.backend,off,targets,args.seed-args.lo,args.hops)
    print(json.dumps(result,allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except ImportError:
        raise SystemExit("CUDA_DEPENDENCIES_UNAVAILABLE") from None
    except (ValueError,KeyError,OSError,RuntimeError,TypeError,IndexError,MemoryError,
            struct.error,OverflowError,subprocess.SubprocessError) as exc:
        code = str(exc) if type(exc) is ValueError else ""
        raise SystemExit(code if code in {"NO_CUDA_DEVICE","METAL_REQUIRES_MACOS","METAL_BACKEND_FAILED",
                                         "GPU_DISTANCE_MISMATCH","EDGE_SCAN_BUDGET","EDGE_BUDGET"}
                         else "FRONTIER_FAILED") from None
