"""Check a local 6.0 distribution with synthetic data, optionally upgrading a 0.1, 1.0, 2.0, 3.0, 4.0 or 5.0 case.

Point --legacy only at a trusted checkout. It runs that copy's Python CLI.
No log files are required and all cases are created in temporary directories.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
from test_formats import capture, synthetic_evtx, win  # noqa: E402


def line(row):
    return (json.dumps(row) + "\n").encode()


def materials():
    when = "2025-01-01T00:00:00Z"
    return {
        "sysmon": line(win(11, 3, ProcessId=456, TargetFilename="report.log")),
        "evtx": synthetic_evtx(),
        "auditd": (b'node=host type=SYSCALL msg=audit(1710000123.321:442): '
                   b'syscall=1 pid=6 exe="/usr/bin/job" success=yes\n'),
        "zeek": (b"#separator \\x09\n#path\tconn\n#fields\tts\tuid\tid.orig_h\tid.resp_p\tproto\n"
                 b"1700000000.001\tC01\t192.0.2.1\t8080\ttcp\n"),
        "suricata": line({"timestamp": when, "event_type": "alert", "src_ip": "192.0.2.1",
                           "dest_port": 8080, "flow_id": 9,
                           "alert": {"severity": 2, "signature": "Synthetic example"}}),
        "pcap": capture(),
        "cloudtrail": line(dict(eventTime=when, eventName="ListObjects", eventSource="s3.amazonaws.com",
                                eventID="a", recipientAccountId="123", sourceIPAddress="192.0.2.1")),
        "azure": line(dict(eventTimestamp=when, operationName={"value": "resourceRead"},
                           subscriptionId="example", eventDataId="b", resourceId="one")),
        "gcp": line(dict(timestamp=when, insertId="a", logName="job",
                         protoPayload={"methodName": "storage.objects.list", "serviceName": "storage"})),
    }


def session(binary, root, env, actions):
    """Use one process per ordered batch. Never put the archive passphrase in argv."""
    payload = b"".join(line(dict(protocol=1, request_id=i, method=m, params=fields))
                       for i, (m, fields) in enumerate(actions))
    cmd = [str(binary), "ipc", "--root", str(root)]
    output = subprocess.check_output(cmd, input=payload, cwd=root.parent, env=env, timeout=120)
    results = {}
    for entry in output.splitlines():
        response = json.loads(entry)
        assert response["protocol"] == 1 and "error" not in response, response.get("error")
        results[response["request_id"]] = response["result"]
    assert len(results) == len(actions)
    return [results[i] for i in range(len(actions))]


def mixed(binary, home, env):
    root = home / "cases"
    files = materials()
    args = []
    for kind, data in files.items():
        path = home / ("离线 " + kind)
        path.write_bytes(data)
        args.extend(["--source", kind, str(path)])
    cmd = [str(binary), "import", "--root", str(root), "--case", "Mixed", *args]
    info = json.loads(subprocess.check_output(cmd, cwd=home, env=env, timeout=120))
    assert info["counts"]["events"] == 9 and not info["counts"]["rejected"]
    ref = dict(case_id="Mixed")
    attested, check, page = session(binary, root, env, [
        ("attest", ref), ("reconcile", ref), ("search", ref)])
    rows = page["events"]
    assert check["match"] and attested["verified"] and {row["kind"] for row in rows} == set(files)
    proofs = session(binary, root, env, [
        ("evidence", dict(**ref, event_id=row["id"])) for row in rows])
    assert all(p["verified"] and "not-public" not in p["raw"] for p in proofs)
    seed = next(row["id"] for row in rows if row["kind"] == "pcap")
    trace, = session(binary, root, env, [("trace", dict(**ref, seed=seed))])
    run = dict(**ref, run_id=trace["run_id"])
    exported, = session(binary, root, env, [("export", dict(**run, path=str(home),
                                            privacy="minimal", formats=["html", "docx", "pdf"]))])
    folder = home / exported["folder"]
    checks = json.loads((folder / "checksums.json").read_bytes())
    assert {"report.html", "report.docx", "report.pdf"} <= checks.keys()
    for name, digest in checks.items():
        assert Path(name).name == name
        data = (folder / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest and b"not-public" not in data
    restored = restore_copy(binary, home, env, ref)
    attested, check, again = session(binary, restored, env, [
        ("attest", ref), ("reconcile", ref), ("rerun", run)])
    assert attested["sources"] == 9 and check["match"] and again == trace
    print("PASS nine sources, evidence, reports, backup, restore, reconciliation and replay")


def restore_copy(binary, home, env, ref):
    secret = os.urandom(24).hex()
    target = home / "restored"
    result, = session(binary, home / "cases", env, [
        ("seal", dict(**ref, path=str(home), password=secret))])
    session(binary, target, env, [
        ("restore", dict(**ref, password=secret, path=str(home / result["folder"])))])
    return target


def upgrade(binary, home, env, legacy):
    root = home / "cases"
    source = legacy / "fixtures/01_backward/events.jsonl"

    def old(*args):
        cmd = [sys.executable, "-m", "tracegraph", *args, "--root", str(root)]
        return json.loads(subprocess.check_output(cmd, cwd=legacy, timeout=120))

    original = old("import", "--case", "Upgrade", "--source", "replay", str(source))
    assert original["parser"] in {"tracegraph.sources/2", "tracegraph.sources/3", "tracegraph.sources/4"} and original["parquet"]
    saved = old("trace", "--case", "Upgrade", "--seed", "e5")
    demo = old("demo")
    previous = old("trace", "--case", "Demo-01", "--seed", demo["seed"], "--max-hops", "7")
    ref = dict(case_id="Upgrade")
    run = dict(**ref, snapshot_id=original["snapshot_id"], run_id=saved["run_id"])
    sample = dict(case_id="Demo-01", snapshot_id=demo["snapshot_id"], run_id=previous["run_id"])
    again, rd, verified, parquet = session(binary, root, env, [
        ("rerun", run), ("rerun", sample), ("attest", ref), ("reconcile", ref)])
    assert previous == rd and saved == again and verified["verified"] and parquet["match"]
    fresh, = session(binary, root, env, [("import", dict(**ref, kind="replay", path=str(source),
                                                        offset_us=2_000_000))])
    assert fresh["snapshot_id"] != original["snapshot_id"]
    diff, = session(binary, root, env, [("diff", dict(**ref, other_snapshot_id=original["snapshot_id"]))])
    assert diff["changed"] == 5 and diff["added"] == diff["removed"] == 0
    restored = restore_copy(binary, home, env, ref)
    history, prior, attested, state = session(binary, restored, env, [
        ("snapshots", ref), ("rerun", run), ("attest", ref), ("manifest", ref)])
    assert state["snapshot_id"] == fresh["snapshot_id"]
    assert len(history["snapshots"]) == 2 and prior == saved and attested["verified"]
    print("PASS 0.1, 1.0, 2.0, 3.0, 4.0 or 5.0 demo and case, time correction, two snapshots and 6.0 archive replay")


def main():
    if not __debug__:
        raise SystemExit("Run without -O to enable verification")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--legacy", type=Path, help="trusted 0.1, 1.0, 2.0, 3.0, 4.0 or 5.0 checkout with its original fixtures")
    opt = parser.parse_args()
    binary = opt.binary.resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        env = {"HOME": tmp, "LANG": "C.UTF-8", "PATH": str(home / "no-tools")}
        if sys.platform == "win32":
            env.update({k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP") if k in os.environ})
            env["PATH"] = str(Path(env["SystemRoot"]) / "System32")
        mixed(binary, home, env)
        if opt.legacy:
            second = home / "upgrade"
            second.mkdir()
            upgrade(binary, second, env, opt.legacy.resolve(strict=True))


if __name__ == "__main__":
    main()
