"""Exercise a frozen sidecar across independent launches, from an empty directory outside the source tree."""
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
        sys.path.insert(0, str(ROOT / "tests"))
        from evtx_fixture import synthetic_evtx
        native = home / "sample.evtx"
        native.write_bytes(synthetic_evtx())
        secret = os.urandom(24).hex()
        rules = "title: Demo read\nlogsource: {product: replay}\ndetection:\n  read: {op: read}\n  condition: read"
        archive, result, a, b, evtx, analysis = communicate(binary, home, [
            ("seal",dict(**ref,path=str(home),password=secret)),
            ("export",dict(**run,path=str(home),privacy="minimal",formats=["html","pdf","docx"])),
            ("ask",dict(**run,question="Which file was read?")),
            ("scan",dict(**ref,rules=rules)),
            ("import",dict(case_id="Binary",kind="evtx",path=str(native))),
            ("analyze",dict(case_id=demo["case_id"],run_id=graph["run_id"],gnn=True))])
        assert evtx["operations"] == {"auth":1}
        assert a["citations"] and a["mode"]=="offline"
        assert len(b["findings"]) == 2 and analysis["paths"] and analysis["model"]
        assert all((home / result["folder"] / ("report."+ext)).is_file() for ext in ("html","pdf","docx"))
        with tempfile.TemporaryDirectory() as another:
            restored, = communicate(binary, Path(another), [
                ("restore",dict(case_id="Packaged",password=secret,path=str(home / archive["folder"])))])
            assert restored["snapshot_id"] == ref["snapshot_id"]
            replay, = communicate(binary,Path(another),[("rerun",run)])
            assert replay == trace
        scenario, models, signed, line = communicate(binary, home, [
            ("counterfactual", dict(**run, exclude=["e2"], rank=True)),
            ("models", dict(case_id=demo["case_id"], run_id=graph["run_id"])),
            ("sign", dict(**run, password=secret, path=str(home), brief=True, formats=["html"])),
            ("timeline", dict(**ref, limit=10))])
        assert scenario["removed"] == ["e1","e2"] and len(models["models"]) == 6
        assert len(line["events"]) == 5
        verified, protected = communicate(binary, home, [
            ("verify", dict(path=str(home / signed["folder"]), fingerprint=signed["fingerprint"])),
            ("protect", dict(**ref, confirm="Packaged", user="Test", password=secret))])
        assert verified["trusted"] and protected["ok"]
        assert not (home / "cases" / "Packaged").exists()
        # Open the encrypted case in a fresh engine. Every job above ran without a user session.
        opened, = communicate(binary, home, [
            ("unlock", dict(case_id="Packaged", user="Test", password=secret))])
        assert opened["ok"]
        current = dict(case_id=demo["case_id"],run_id=graph["run_id"])
        council, clock, study, exercise, archive7, scope7 = communicate(binary, home, [
            ("v7", dict(current, section="council")), ("v7", dict(current, section="time")),
            ("v7", dict(current, section="lab", action="study")), ("v7", dict(current, section="training")),
            ("v7", dict(current, section="memory")), ("v7", dict(current, section="correlate"))])
        assert len(council["roles"]) == 6 and clock["events"] and "answer" not in exercise
        assert "temporal_scored" in study and archive7["count"] == 0 and scope7["events"] >= 10
        history, scopes, hypotheses, center, doc, notebook = communicate(binary, home, [
            ("history", demo), ("identities", demo), ("hypotheses", demo), ("center", current),
            ("knowledge", dict(**current,title="Local reference", text="File review for trace investigators")),
            ("journal", dict(**current, command="run",steps=[dict(type="summary"), dict(type="gaps")]))])
        assert history["states"] and scopes["nodes"] and hypotheses["hypotheses"]
        assert center["verified"] and len(center["dna"])==64 and len(notebook["outputs"])==2
        reply, bench = communicate(binary, home, [
            ("consult",dict(**current, question="Which file was read?")), ("lab",dict(algorithm="sage"))])
        assert reply["verified"] and reply["documents"][0]["id"] == doc["id"]
        assert bench["graphs"] == 80 and 0 <= bench["pooled"]["f1"] <= 1
        insight, extended = communicate(binary,home,[
            ("insight",dict(**current,section="all",masked=True,language="en",samples=64)),
            ("models",dict(**current,algorithm="extended"))])
        assert len(insight["digest"])==64 and all(k in insight for k in ("coverage","causal","agent","cloud"))
        assert len(extended["models"])==7
        assert all(k in extended for k in ("adaptive","structural","online_sage"))
        requests=[("insight",dict(**current,section=section,masked=True,question="Check the report"))
                  for section in ("plan","machine","panel","reliability")]
        plan,machine,panel,reliability,ops=communicate(binary,home,requests+[("operations",dict(**current,masked=True))])
        assert "plan" in plan and "machine" in machine and "panel" in panel and ops["observed"]==10
        assert reliability["reliability"]["defined"] and ops["soc"]["groups"] >= 0
        assert "retrieval" in panel["panel"] and "candidate_v6" in extended and "dynamic_v6" in extended
    print("PASS adaptive models, evidence plan, historical reconstruction, multi-role review and operations")
    print("PASS missing data, causal simulation, cited agent, resource history and extended graph models")
    print("PASS historical states, identities, hypotheses, evidence, local retrieval, notebook and lab")
    print("PASS protected team, signed package, counterfactual, models and timeline")
    print("PASS packaged IPC, Parquet/DuckDB, EVTX, evidence, YAML, GNN, offline Q&A, archive and reports")


if __name__ == "__main__":
    main()
