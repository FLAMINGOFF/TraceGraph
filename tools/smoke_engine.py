"""Exercise a frozen sidecar twice, from an empty directory outside the source tree."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def communicate(binary, home, frames):
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
    payload = b"".join(json.dumps(dict(protocol=1, request_id=i, method=m, params=p)).encode() + b"\n"
                        for i, (m, p) in enumerate(frames))
    run = subprocess.run([str(binary), "ipc", "--root", str(home / "cases")], input=payload,
                         stdout=subprocess.PIPE, cwd=home, env=env, timeout=120, check=True)
    out = {}
    for line in run.stdout.splitlines():
        reply = json.loads(line)
        assert reply["protocol"] == 1 and "error" not in reply, reply.get("error")
        out[reply["request_id"]] = reply["result"]
    assert len(out) == len(frames)
    return [out[i] for i in range(len(frames))]


def main():
    binary = (Path(sys.argv[1]) if len(sys.argv) > 1 else
              next((ROOT / 'desktop/src-tauri/binaries').glob('tracegraph-engine-*'))).resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        ref = dict(case_id="Packaged")
        data = home / "测试 输入.jsonl"
        data.write_bytes((ROOT / "fixtures/01_backward/events.jsonl").read_bytes())
        demo, meta = communicate(binary, home, [
            ("demo", {}), ("import", dict(**ref, kind="replay", path=str(data)))])
        assert meta["counts"]["events"] == 5 and meta["parquet"]
        ref.update(snapshot_id=meta["snapshot_id"])
        data.unlink()
        trace, proof, audit, graph = communicate(binary, home, [
            ("trace", dict(**ref, seed="e5")), ("evidence", dict(**ref, event_id="e5")),
            ("reconcile", ref), ("trace", dict(**demo, max_hops=7))])
        assert proof["verified"] and proof["line_no"] == 5 and audit["match"]
        assert len(graph["events"]) == 10 and len(graph["links"]) == 9
        assert [e["id"] for e in trace["events"]] == ["e1", "e2", "e5"]
        run = dict(**ref, run_id=trace["run_id"])
        again, exported = communicate(binary, home, [
            ("rerun", run), ("export", dict(**run, path=str(home)))])
        assert again == trace
        directory = home / exported["folder"]
        checks = json.loads((directory / "checksums.json").read_bytes())
        assert len(checks) == 3
        for name, digest in checks.items():
            assert hashlib.sha256((directory / name).read_bytes()).hexdigest() == digest
    print("PASS frozen IPC, Parquet/DuckDB, evidence, restart, replay and report checksums")


if __name__ == "__main__":
    main()
