"""Optional authenticated collaboration transport. Never started by the desktop or IPC engine."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import getpass
from hashlib import sha256
import ipaddress
import json
from pathlib import Path
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import warnings

from . import locker, store

FRAME = 16 * 1024
REPLY = 8 * 1024 * 1024
MAX_CALLS = 64
CLIENTS = 4
PRIVATE = tuple(ipaddress.IPv4Network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
# No client paths, raw evidence, exports, model calls, administrative actions,
# case selectors or free-form engine commands may pass this boundary.
FIELDS = {
    "search": {"text", "limit", "offset"},
    "timeline": {"start", "end", "limit", "offset", "seed"},
    "history": {"host", "limit", "at", "compare_at", "bins"},
    "identities": {"host", "limit", "start", "end"},
    "hypotheses": {"host", "limit", "start", "end", "language", "exclude"},
    "trace": {"seed", "direction", "strict", "start", "end", "max_hops", "max_events", "max_edges"},
    "notes": set(),
    "note": {"text", "event_id", "assignee"},
    "review": {"event_id"},
    "annotate": {"event_id", "vote", "reason"},
}
ERRORS = {"NOT_AUTHORIZED", "REQUEST_DENIED", "REQUEST_FAILED", "PERMISSION_DENIED",
          "NO_EVENT", "SEED_UNAVAILABLE", "INVALID_RANGE", "INVALID_WINDOW", "INVALID_NOTE",
          "INVALID_REFERENCE", "RESPONSE_LIMIT", "INVALID_QUERY", "SESSION_CLOSED",
          "INVALID_EVENT", "INVALID_REVIEW", "REVIEW_FINAL", "REVIEW_LIMIT"}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("REQUEST_DENIED")
    return obj


def _json(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("REQUEST_DENIED")
    return obj


def _read(stream, limit=FRAME):
    data = stream.readline(limit + 1)
    if not data:
        raise EOFError()
    if len(data) > limit or not data.endswith(b"\n"):
        raise ValueError("REQUEST_DENIED")
    return _json(data)


def _encode(data, cap):
    value = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii") + b"\n"
    if len(value) > cap:
        raise ValueError("RESPONSE_LIMIT")
    return value


def tls(ca, cert, key, *, server):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.verify_mode = ssl.CERT_REQUIRED
    if server:
        context.num_tickets = 0
    else:
        context.check_hostname = True
        context.hostname_checks_common_name = False
    context.load_verify_locations(cafile=str(ca))
    context.load_cert_chain(str(cert), str(key))
    return context


def fingerprint(cert):
    return sha256(ssl.PEM_cert_to_DER_cert(Path(cert).read_text("ascii"))).hexdigest()


def policy(path):
    """Read each time, rejecting duplicate certificate bindings and partial files."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("INVALID_POLICY")
    data = _json(path.read_bytes())
    if (set(data) != {"version", "members"} or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["members"], list) or len(data["members"]) > 128):
        raise ValueError("INVALID_POLICY")
    result = {}
    for item in data["members"]:
        if not isinstance(item, dict) or set(item) != {"sha256", "case_id", "user"}:
            raise ValueError("INVALID_POLICY")
        pin, case, user = item["sha256"], item["case_id"], item["user"]
        if (not isinstance(pin, str) or not store.ID.fullmatch(pin) or pin in result
                or not isinstance(case, str) or not store.CASE.fullmatch(case)
                or store.RESERVED.fullmatch(case) or not isinstance(user, str) or not store.CASE.fullmatch(user)):
            raise ValueError("INVALID_POLICY")
        result[pin] = (case, user)
    return result


def validate(frame):
    if set(frame) != {"method", "params"} or not isinstance(frame["method"], str):
        raise ValueError("REQUEST_DENIED")
    method, params = frame["method"], frame["params"]
    if method not in FIELDS or not isinstance(params, dict) or not params.keys() <= FIELDS[method]:
        raise ValueError("REQUEST_DENIED")
    data = dict(params)
    for k, v in data.items():
        if k in {"offset", "start", "end", "at", "compare_at", "bins", "limit", "max_events", "max_edges", "max_hops"}:
            ok = type(v) is int and -(2**63) <= v <= 2**63 - 1
        elif k == "exclude":
            ok = isinstance(v, list) and len(v) <= 32 and all(isinstance(x, str) and len(x) <= 4096 for x in v)
        elif k == "strict":
            ok = type(v) is bool
        else:
            ok = isinstance(v, str) and len(v) <= 4096 and "\0" not in v
        if not ok:
            raise ValueError("REQUEST_DENIED")
    for k, cap in (("limit", 250), ("max_events", 250), ("max_edges", 500), ("max_hops", 12)):
        if k in FIELDS[method] and data.setdefault(k, cap) > cap:
            raise ValueError("REQUEST_DENIED")
    if ((method == "trace" and "seed" not in data) or (method == "note" and "text" not in data)
            or (method in ("review", "annotate") and data.keys() != FIELDS[method])):
        raise ValueError("REQUEST_DENIED")
    return method, data


class Worker:
    """One private serial stdio engine per TLS session. No shared unlock state."""
    def __init__(self, root, case):
        self.case = case
        self.seq = 0
        self.child = subprocess.Popen(
            [sys.executable, "-E", "-s", "-m", "tracegraph", "ipc", "--root", str(root)],
            cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def call(self, method, params):
        self.seq += 1
        data = dict(params, case_id=self.case, _require_protected=True)
        packet = dict(protocol=1, request_id=self.seq, method=method, params=data)
        timer = threading.Timer(120, self.child.kill)
        timer.start()
        try:
            self.child.stdin.write(_encode(packet, 2**20))
            self.child.stdin.flush()
            raw = self.child.stdout.readline(REPLY + 1)
            if len(raw) > REPLY:
                raise ValueError("RESPONSE_LIMIT")
            if not raw.endswith(b"\n"):
                raise ValueError("SESSION_CLOSED")
            response = _json(raw)
        finally:
            timer.cancel()
        if response.get("protocol") != 1 or response.get("request_id") != self.seq:
            raise ValueError("SESSION_CLOSED")
        if "error" in response:
            code = response["error"]
            if code in ("AUTH_FAILED", "CASE_LOCKED", "NOT_PROTECTED", "PROTECTED_CASE_CHANGED"):
                raise ValueError("NOT_AUTHORIZED")
            return {"error": code if code in ERRORS else "REQUEST_FAILED"}
        return {"result": response["result"]}

    def close(self):
        try:
            self.child.stdin.close()
            self.child.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self.child.kill()
            self.child.wait()
        finally:
            self.child.stdout.close()


def _expire(channel):
    try:
        channel.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        with self.server.context.wrap_socket(self.request, server_side=True) as channel:
            channel.settimeout(60)
            pin = sha256(channel.getpeercert(binary_form=True)).hexdigest()
            expiry = threading.Timer(600, _expire, args=(channel,))
            expiry.start()
            try:
                with channel.makefile("rb") as stream:
                    self.converse(channel, stream, pin)
            except EOFError:
                pass
            except (ValueError, TypeError, OSError, KeyError, RecursionError, subprocess.SubprocessError):
                channel.sendall(b'{"error":"NOT_AUTHORIZED"}\n')
            finally:
                expiry.cancel()

    def converse(self, channel, stream, pin):
        root, path = self.server.root, self.server.policy_path
        case, user = policy(path)[pin]
        if not locker.exists(root, case):
            raise ValueError("NOT_AUTHORIZED")
        channel.sendall(b'{"ready":1}\n')
        login = _read(stream)
        if (set(login) != {"password", "case_id", "user"} or login["case_id"] != case or login["user"] != user
                or not isinstance(login["password"], str) or not 12 <= len(login["password"]) <= 1024):
            raise ValueError("NOT_AUTHORIZED")
        engine = Worker(root, case)
        try:
            reply = engine.call("unlock", {"user": user, "password": login.pop("password")})
            if reply.get("result", {}).get("ok") is not True:
                raise ValueError("NOT_AUTHORIZED")
            channel.sendall(b'{"ok":true}\n')
            for _ in range(MAX_CALLS):
                frame = _read(stream)
                if policy(path).get(pin) != (case, user) or not locker.exists(root, case):
                    raise ValueError("NOT_AUTHORIZED")
                try:
                    method, data = validate(frame)
                except ValueError:
                    channel.sendall(b'{"error":"REQUEST_DENIED"}\n')
                    continue
                answer = engine.call(method, data)
                channel.sendall(_encode(answer, REPLY))
        finally:
            engine.close()


class TeamServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    """Bound both unauthenticated handshakes and authenticated workers."""
    request_queue_size = 8

    def __init__(self, address, root, policy_path, context):
        host, port = address
        ip = ipaddress.IPv4Address(host)
        if not ip.is_loopback and not any(ip in network for network in PRIVATE):
            raise ValueError("PRIVATE_BIND_REQUIRED")
        if context.verify_mode != ssl.CERT_REQUIRED or context.minimum_version < ssl.TLSVersion.TLSv1_3:
            raise ValueError("TLS_REQUIRED")
        self.root = Path(root).resolve(strict=True)
        self.policy_path = Path(policy_path).absolute()
        policy(self.policy_path)
        self.context = context
        self.capacity = threading.BoundedSemaphore(CLIENTS)
        super().__init__((str(ip), port), Handler)

    def process_request(self, request, client_address):
        if not self.capacity.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.capacity.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.capacity.release()

    def handle_error(self, request, client_address):
        # Never log peer material, user content, passwords or engine errors.
        pass


def _receive(stream, limit):
    reply = _read(stream, limit)
    if "error" in reply:
        code = reply["error"]
        raise ValueError(code if isinstance(code, str) and code in ERRORS else "REQUEST_FAILED")
    return reply


@contextmanager
def connection(host, port, context, server_pin, case, user, prompt):
    """Authenticate only after hostname, CA and explicit server pin verification."""
    if (context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname
            or context.minimum_version < ssl.TLSVersion.TLSv1_3):
        raise ValueError("TLS_REQUIRED")
    with socket.create_connection((host, port), timeout=10) as raw:
        with context.wrap_socket(raw, server_hostname=host) as channel, channel.makefile("rb") as stream:
            if sha256(channel.getpeercert(binary_form=True)).hexdigest() != server_pin:
                raise ValueError("NOT_AUTHORIZED")
            channel.settimeout(135)
            if _receive(stream, FRAME) != {"ready": 1}:
                raise ValueError("NOT_AUTHORIZED")
            channel.sendall(_encode(dict(case_id=case, user=user, password=prompt()), FRAME))
            if _receive(stream, FRAME) != {"ok": True}:
                raise ValueError("NOT_AUTHORIZED")

            def call(method, **params):
                method, params = validate(dict(method=method, params=params))
                channel.sendall(_encode(dict(method=method, params=params), FRAME))
                return _receive(stream, REPLY)["result"]

            yield call


def _prompt():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("Member passphrase: ")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    sub = subs.add_parser("fingerprint")
    sub.add_argument("certificate", type=Path)
    for action in ("serve", "connect"):
        sub = subs.add_parser(action)
        for field in ("ca", "cert", "key"):
            sub.add_argument("--" + field, type=Path, required=True)
        sub.add_argument("--port", type=int, default=9437)
        if action == "serve":
            sub.add_argument("--root", type=Path, required=True)
            sub.add_argument("--policy", type=Path, required=True)
            sub.add_argument("--bind", default="127.0.0.1")
        else:
            for field in ("host", "server-sha256", "case", "user"):
                sub.add_argument("--" + field, required=True)
    args = parser.parse_args()
    try:
        if args.action == "fingerprint":
            print(fingerprint(args.certificate))
            return
        server = args.action == "serve"
        context = tls(args.ca, args.cert, args.key, server=server)
        if server:
            with TeamServer((args.bind, args.port), args.root, args.policy, context) as instance:
                instance.serve_forever()
        else:
            with connection(args.host, args.port, context, args.server_sha256, args.case, args.user, _prompt) as call:
                for _ in range(MAX_CALLS):
                    try:
                        method, params = validate(_read(sys.stdin.buffer))
                    except EOFError:
                        break
                    print(json.dumps(call(method, **params), ensure_ascii=True), flush=True)
    except KeyboardInterrupt:
        return
    except (ValueError, OSError, EOFError, OverflowError, KeyError, RecursionError, getpass.GetPassWarning):
        parser.exit(1, "Collaboration request failed or access denied.\n")


if __name__ == "__main__":
    main()
