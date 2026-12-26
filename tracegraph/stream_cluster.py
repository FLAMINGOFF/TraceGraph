"""Opt-in, read-only ordinal traversal across pinned private mTLS workers.

Only numeric projections of a locally verified tg-segments snapshot belong here.
The offline engine and desktop never start a listener or connect to this service.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import ipaddress
import json
from pathlib import Path
import re
import socket
import socketserver
import ssl
import subprocess
import time

from . import team_network as net

FRAME = 8192
COUNTS = (1, 2, 4, 8, 16)


def require(ok):
    if not ok:
        raise ValueError("FRONTIER_REJECTED")


def number(n, hi=2**32 - 1):
    return type(n) is int and 0 <= n < hi


def digest(d):
    return isinstance(d, str) and re.fullmatch("[0-9a-f]{64}", d)


def private(host):
    address = ipaddress.IPv4Address(host)
    require(address.is_loopback or any(address in network for network in net.PRIVATE))
    return str(address)


def secure(context, server):
    require(context.minimum_version >= ssl.TLSVersion.TLSv1_3
            and context.verify_mode == ssl.CERT_REQUIRED
            and context.protocol == (ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
            and (server or context.check_hostname and not context.hostname_checks_common_name))


class Manifest:
    """Append may leave a partial page. Never derive page start from ordinal alone."""

    def __init__(self, path, pin):
        path = Path(path)
        require(digest(pin) and not path.is_symlink() and path.is_file()
                and path.stat().st_size <= 128 << 20)
        raw = path.read_bytes()
        require(sha256(raw).hexdigest() == pin)
        manifest = net._json(raw)
        self.pin = pin
        self.starts = []
        self.rows = 0
        require(manifest["version"] == 1)
        for part in manifest["parts"]:
            require(number(part["start"]) and part["start"] == self.rows
                    and number(part["rows"], 8193) and part["rows"] > 0)
            self.starts.append(self.rows)
            self.rows += part["rows"]
        require(0 < self.rows <= 2**32-1 and manifest["rows"] == self.rows)

    def page(self, event):
        require(number(event, self.rows))
        return self.starts[bisect_right(self.starts, event) - 1]


def validate(request, catalog, owner, count):
    require(set(request) == {"pin", "ids", "strict"} and request["pin"] == catalog.pin
            and type(request["strict"]) is bool)
    ids = request["ids"]
    require(isinstance(ids, list) and 1 <= len(ids) <= 128
            and all(catalog.page(i)//8192 % count == owner for i in ids)
            and ids == sorted(set(ids)))


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        server = self.server
        try:
            with server.context.wrap_socket(self.request, server_side=True) as conn:
                require(sha256(conn.getpeercert(binary_form=True)).hexdigest() == server.client_pin)
                with conn.makefile("rb") as reader:
                    request = net._read(reader, FRAME)
                validate(request, server.catalog, server.owner, server.count)
                conn.sendall(net._encode(server.expand(request), FRAME))
        except (OSError, ValueError, TypeError, EOFError, RecursionError):
            # No diagnostic details are reflected across a trust boundary.
            return


class Worker(socketserver.TCPServer):
    """A single serialized endpoint owns one persistent, bounded Rust LRU."""

    def __init__(self, address, context, client_pin, binary, root, pin, owner, count,
                 *, capacity=64, cold=None):
        secure(context, True)
        require(digest(client_pin) and number(count) and count in COUNTS
                and number(owner, count) and number(capacity, 257) and capacity > 0)
        self.client_pin, self.context = client_pin, context
        self.catalog = Manifest(Path(root)/"manifest.json", pin)
        self.owner, self.count = owner, count
        self.command = [str(Path(binary).resolve(strict=True)), "worker", str(root), pin,
                        str(owner), str(count), str(capacity)]
        if cold is not None:
            self.command.append(str(cold))
        self.process = None
        super().__init__((private(address[0]), address[1]), Handler)
        try:
            self.start()
        except BaseException:
            self.server_close()
            raise

    def start(self):
        self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL)
        require(net._read(self.process.stdout, FRAME) ==
                {"ready": self.catalog.pin, "node": self.owner, "nodes": self.count})

    def stop(self):
        child, self.process = self.process, None
        if child:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            child.stdin.close()
            child.stdout.close()

    def expand(self, request):
        try:
            if self.process is None or self.process.poll() is not None:
                self.stop()
                self.start()
            self.process.stdin.write(net._encode(request, FRAME))
            self.process.stdin.flush()
            return net._read(self.process.stdout, FRAME)
        except BaseException:
            self.stop()
            raise

    def server_close(self):
        super().server_close()
        self.stop()


def endpoint(spec):
    host, port, pin = spec
    require(number(port, 65536) and port > 0 and digest(pin))
    return private(host), port, pin


def exchange(context, target, request):
    secure(context, False)
    host, port, pin = endpoint(target)
    with socket.create_connection((host, port), timeout=5) as sock:
        with context.wrap_socket(sock, server_hostname=host) as conn:
            require(sha256(conn.getpeercert(binary_form=True)).hexdigest() == pin)
            conn.sendall(net._encode(request, FRAME))
            with conn.makefile("rb") as reader:
                return net._read(reader, FRAME)


def trace(catalog, targets, context, seed, depth, *, strict=False):
    secure(context, False)
    require(len(targets) in COUNTS and number(seed, catalog.rows) and number(depth, 65)
            and type(strict) is bool)
    targets = [endpoint(spec) for spec in targets]
    totals = {"hits": 0, "cold": 0, "misses": 0}
    pages, owners = set(), set()
    frontier = seen = {seed}
    levels = []
    calls = 0
    deadline = time.monotonic()+30
    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
        for _ in range(depth):
            if not frontier:
                break
            groups = defaultdict(list)
            for i in sorted(frontier):
                start = catalog.page(i)
                pages.add(start)
                groups[start//8192 % len(targets)].append(i)
            require(len(pages) <= 256)
            owners.update(groups)
            levels.append(len(frontier))
            jobs = []
            for owner, rows in groups.items():
                for i in range(0, len(rows), 128):
                    calls += 1
                    require(calls <= 512 and time.monotonic() < deadline)
                    req = dict(pin=catalog.pin, ids=rows[i:i+128], strict=strict)
                    jobs.append((owner, req, pool.submit(exchange, context, targets[owner], req)))
            following = set()
            for owner, req, job in jobs:
                reply = job.result(timeout=max(0, deadline-time.monotonic()))
                require(set(reply) == {"pin", "node", "items", *totals}
                        and reply["pin"] == catalog.pin and number(reply["node"])
                        and reply["node"] == owner and isinstance(reply["items"], list)
                        and len(reply["items"]) == len(req["ids"])
                        and all(number(reply[k], 129) for k in totals)
                        and reply["hits"]+reply["misses"] == len(req["ids"])
                        and reply["cold"] <= reply["misses"])
                for key in totals:
                    totals[key] += reply[key]
                for i, pair in zip(req["ids"], reply["items"]):
                    require(isinstance(pair, list) and len(pair) == 2 and number(pair[0])
                            and pair[0] == i and isinstance(pair[1], list)
                            and len(pair[1]) <= (1 if strict else 2)
                            and all(number(v, i) for v in pair[1]))
                    following.update(pair[1])
            frontier = following-seen
            seen = seen | frontier
            require(len(seen) <= 4096)
    return dict(pin=catalog.pin, ordinals=sorted(seen), strict=strict, levels=levels,
                pages=sorted(pages), owners=sorted(owners), calls=calls, **totals)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--ca", required=True)
    cli.add_argument("--cert", required=True)
    cli.add_argument("--key", required=True)
    cli.add_argument("--pin", required=True, help="trusted SHA-256 of the verified manifest")
    sub = cli.add_subparsers(dest="command", required=True)
    worker = sub.add_parser("worker")
    worker.add_argument("root")
    worker.add_argument("--binary", required=True)
    worker.add_argument("--owner", type=int, required=True)
    worker.add_argument("--count", type=int, required=True)
    worker.add_argument("--capacity", type=int, default=64)
    worker.add_argument("--cold")
    worker.add_argument("--client-pin", required=True)
    worker.add_argument("--bind", default="127.0.0.1")
    worker.add_argument("--port", type=int, required=True)
    query = sub.add_parser("trace")
    query.add_argument("manifest")
    query.add_argument("seed", type=int)
    query.add_argument("depth", type=int)
    query.add_argument("--strict", action="store_true")
    query.add_argument("--node", nargs=3, action="append", metavar=("IP", "PORT", "PIN"),
                       required=True, help="one per worker, in zero-based order")
    args = cli.parse_args()
    context = net.tls(args.ca, args.cert, args.key, server=args.command == "worker")
    if args.command == "worker":
        with Worker((args.bind, args.port), context, args.client_pin, args.binary, args.root,
                    args.pin, args.owner, args.count, capacity=args.capacity, cold=args.cold) as server:
            server.serve_forever()
    else:
        nodes = [(host, int(port), pin) for host, port, pin in args.node]
        print(json.dumps(trace(Manifest(args.manifest, args.pin), nodes, context,
                               args.seed, args.depth, strict=args.strict)))


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyError, OSError, ValueError, TypeError, RecursionError):
        raise SystemExit("FRONTIER_UNAVAILABLE")
