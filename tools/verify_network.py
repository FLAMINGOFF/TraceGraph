"""Disposable loopback only. Requires Python, PyNaCl and OpenSSL 3 on PATH."""
from contextlib import contextmanager
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tracegraph import service, team_network as net  # noqa: E402


def _certificates(home):
    def run(*args):
        subprocess.run(["openssl", *args], cwd=home, check=True, timeout=20,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    key = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-noenc")
    run("req", "-x509", *key, "-days", "1", "-keyout", "ca.key", "-out", "ca.pem",
        "-subj", "/CN=Temporary integration root", "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    for serial, name in enumerate(("server", "reader", "analyst"), 1):
        run("req", "-new", *key, "-out", name + ".csr", "-keyout", name + ".key", "-subj", "/CN=" + name)
        purposes = "serverAuth\nsubjectAltName=IP:127.0.0.1" if name == "server" else "clientAuth"
        (home / "usage").write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                                    "extendedKeyUsage=" + purposes + "\n", encoding="ascii")
        run("x509", "-req", "-in", name + ".csr", "-days", "1", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-set_serial", str(serial), "-extfile", "usage", "-out", name + ".pem")


@contextmanager
def denied(code):
    try:
        yield
    except ValueError as exc:
        if str(exc) != code:
            raise
    else:
        raise RuntimeError("Expected a denied operation")


def check(value):
    if not value:
        raise RuntimeError("Unexpected collaboration response")


def verify(home):
    _certificates(home)
    root = home / "cases"
    policy = home / "policy.json"

    def admin(method, **params):
        return service.dispatch(root, method, dict(case_id="Shared", **params))

    admin("import", kind="replay", path=ROOT / "fixtures/01_backward/events.jsonl", user="LocalOwner",
          password=secrets.token_urlsafe(24), parquet=False)
    members, passwords = [], {}
    for name, role in (("reader", "viewer"), ("analyst", "analyst")):
        passwords[name] = secrets.token_urlsafe(24)
        admin("grant", user=name, role=role, password=passwords[name])
        members.append(dict(case_id="Shared", user=name, sha256=net.fingerprint(home / (name + ".pem"))))
    policy.write_text(json.dumps(dict(version=1, members=members)), encoding="utf-8")

    def identity(name):
        return net.tls(home / "ca.pem", home / (name + ".pem"), home / (name + ".key"), server=name == "server")

    address = "127.0.0.1", 0
    with net.TeamServer(address, root, policy, identity("server")) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def connect(name):
            return net.connection(*server.server_address, identity(name), net.fingerprint(home / "server.pem"),
                                  "Shared", name, lambda: passwords[name])
        try:
            with connect("reader") as viewer, connect("analyst") as analyst:
                check(viewer("search", limit=2)["total"] == 5)
                check(analyst("note", text="Synthetic observation", event_id="e2")["ok"])
                check(viewer("notes")["notes"][0]["user"] == "analyst")
                with denied("PERMISSION_DENIED"):
                    viewer("note", text="Requires analyst rights")
                with denied("PERMISSION_DENIED"):
                    viewer("annotate", event_id="e2", vote="unknown", reason="Synthetic test")
                check(analyst("annotate", event_id="e2", vote="unknown",
                              reason="Synthetic test")["status"] == "waiting")
                check(admin("review", event_id="e2")["own"] is None)
                check(admin("annotate", event_id="e2", vote="unknown",
                            reason="Independent synthetic test")["status"] == "unresolved")
                check(analyst("review", event_id="e2")["label"] is None)
                saved = analyst("trace", seed="e5")
                check(len(saved["events"]) == 3)
                request = dict(run_id=saved["run_id"], event_id="e2", kind="comment",
                               text="Review evidence", reply="", head="", assignee="")
                post = analyst("post", **request)
                check(viewer("board", run_id=saved["run_id"])["head"] == post["head"])
                with denied("PERMISSION_DENIED"):
                    viewer("post", **request)
                check(analyst("history")["observed"] == 5)
                check(analyst("identities")["observed"] == 5)
                check(analyst("hypotheses")["observed"] == 5)
                admin("revoke", user="reader")
                with denied("NOT_AUTHORIZED"):
                    viewer("search")
                check(analyst("search")["total"] == 5)
                policy.write_text(json.dumps(dict(version=1, members=[])), encoding="utf-8")
                with denied("NOT_AUTHORIZED"):
                    analyst("notes")
        finally:
            server.shutdown()
            thread.join(timeout=10)
    check(admin("attest")["verified"])
    admin("lock")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        verify(Path(folder))
    print("PASS loopback mTLS, independent roles, note, blind review, analytics, rekey and live policy refresh")
