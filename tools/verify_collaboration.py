"""Exercise three independent local workbench processes against a disposable shared case."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


class Client:
    def __init__(self, command, home):
        self.next_id = 0
        env = dict(os.environ, TRACEGRAPH_WORKDIR=str(home))
        self.process = subprocess.Popen(command + ["ipc", "--root", str(home / "cases")],
                                        cwd=home, env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, encoding="utf-8")

    def close(self):
        self.process.stdin.close()
        try:
            if self.process.wait(timeout=30):
                raise RuntimeError("Engine exit failed")
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise
        finally:
            self.process.stdout.close()

    def call(self, method, error=None, **params):
        self.next_id += 1
        request = dict(protocol=1, request_id=self.next_id, method=method,
                       params=dict(case_id="Shared", **params))
        self.process.stdin.write(json.dumps(request) + "\n")
        self.process.stdin.flush()
        response = json.loads(self.process.stdout.readline())
        if (response.get("request_id") != self.next_id or response.get("protocol") != 1
                or response.get("error") != error or (not error and "result" not in response)):
            raise RuntimeError(method + " response mismatch")
        return response.get("result")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", nargs="?", type=Path, help="trusted installed TraceGraph engine")
    args = parser.parse_args()
    command = ([str(args.binary.resolve(strict=True))] if args.binary else
               [sys.executable, "-c", "import sys;sys.path.insert(0,sys.argv.pop(1));"
                "from tracegraph.__main__ import main;raise SystemExit(main())", str(ROOT)])
    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        home = Path(directory)
        clients = {}
        for name in ("Owner", "A1", "A2"):
            clients[name] = Client(command, home)
            stack.callback(clients[name].close)
        owner = clients["Owner"]
        source = home / "input.jsonl"
        source.write_bytes((ROOT / "fixtures/01_backward/events.jsonl").read_bytes())
        meta = owner.call("import", kind="replay", user="Owner", password=secrets.token_urlsafe(24),
                          path=str(source), parquet=False)
        for name in ("A1", "A2"):
            ident = dict(user=name, password=secrets.token_urlsafe(24))
            owner.call("grant", role="analyst", **ident)
            clients[name].call("unlock", **ident)

        def post(name):
            for i in range(10):
                clients[name].call("note", event_id="e2", text=f"{name}.{i}", assignee="Owner")

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(post, clients))
        expected = {(name, f"{name}.{i}") for name in clients for i in range(10)}
        notes = owner.call("notes")["notes"]
        if (len(notes) != 30 or {(n["user"], n["text"]) for n in notes} != expected
                or any(n["snapshot_id"] != meta["snapshot_id"] for n in notes)):
            raise RuntimeError("Concurrent note mismatch")
        run = owner.call("trace", seed="e5")["run_id"]
        params = dict(run_id=run, event_id="e2", text="Review", kind="handoff", assignee="A2", head="")
        head = clients["A1"].call("post", **params)["head"]
        owner.call("post", error="STALE_REVISION", **params)
        reply = dict(run_id=run, event_id="e2", reply=head, head=head, kind="ack", text="Read")
        owner.call("post", error="PERMISSION_DENIED", **reply)
        clients["A2"].call("post", **reply)
        assert [r["user"] for r in owner.call("board", run_id=run)["items"]] == ["A2", "A1"]
        owner.call("revoke", user="A1")
        clients["A1"].call("notes", error="AUTH_FAILED")
        remaining = clients["A2"]
        remaining.call("note", text="Checked after rekey")
        audit = owner.call("audit")
        if (len(owner.call("notes")["notes"]) != 31 or not audit["verified"]
                or sum(row["action"] == "note" for row in audit["entries"]) != 31
                or not remaining.call("attest")["verified"]):
            raise RuntimeError("Rekey or integrity check failed")
    print("PASS three engines, 30 concurrent notes, revocation, continued access and 31 audited notes")


if __name__ == "__main__":
    main()
