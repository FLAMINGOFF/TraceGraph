"""Exercise separate native LRU processes behind mutual TLS on loopback only."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.verify_network import _certificates  # noqa: E402
from tracegraph import stream_cluster as cluster, team_network as net  # noqa: E402


def check(condition):
    if not condition:
        raise RuntimeError("CHECK_FAILED")


def must_reject(fn):
    try:
        fn()
    except (EOFError, ValueError, OSError):
        return
    raise RuntimeError("EXPECTED_REJECTION")


def exercise(home, binary):
    def run(*args):
        return json.loads(subprocess.check_output([binary, *map(str, args)], timeout=90))

    _certificates(home)
    root = home/"data"
    count, rows = 4, 1048576
    seed, depth = rows-1, 32
    generated = run("generate", root, rows)
    check(run("verify", root)["verified"] == rows)
    pin = generated["manifest"]
    catalog = cluster.Manifest(root/"manifest.json", pin)
    server = net.tls(home/"ca.pem", home/"server.pem", home/"server.key", server=True)
    context = net.tls(home/"ca.pem", home/"reader.pem", home/"reader.key", server=False)
    other = net.tls(home/"ca.pem", home/"analyst.pem", home/"analyst.key", server=False)
    client_pin, server_pin = (net.fingerprint(home/(n+".pem")) for n in ("reader", "server"))
    nodes, workers = [], []
    cold_page = catalog.page(seed)
    with ExitStack() as stack:
        for i in range(count):
            hot, cold = home/str(i), home/f"cold-{i}"
            hot.mkdir()
            cold.mkdir()
            os.link(root/"manifest.json", hot/"manifest.json")
            for start in catalog.starts:
                if start//8192 % count == i:
                    sub = Path(f"shard-{start//8192 % 16:04d}")/f"{start}.idx"
                    dest = (cold if start == cold_page else hot)/sub
                    dest.parent.mkdir(exist_ok=True)
                    os.link(root/sub, dest)
            worker = stack.enter_context(cluster.Worker(("127.0.0.1", 0), server, client_pin,
                                        binary, hot, pin, i, count, capacity=12, cold=cold))
            thread = threading.Thread(target=worker.serve_forever, kwargs={"poll_interval": .02})
            thread.start()
            stack.callback(thread.join)
            stack.callback(worker.shutdown)
            nodes.append((*worker.server_address, server_pin))
            workers.append(worker)

        def query(**kwargs):
            return cluster.trace(catalog, nodes, context, seed, depth, **kwargs)

        result = query()
        check(result["owners"] == list(range(count)) and result["cold"] == 1)
        hot = query()
        check(hot["hits"] > 0 and hot["misses"] == 0 and result["ordinals"] == hot["ordinals"])
        for strict in [False, True]:
            flags = ["strict"] if strict else []
            plan = run("plan", root, pin, seed, depth, 2, *flags)
            current = query(strict=True) if strict else result
            check(current["ordinals"] == plan["ordinals"] ==
                  run("trace", root, seed, depth, *flags)["ordinals"])
            check(current["levels"] == plan["levels"] and current["pages"] == plan["pages"])

        # Authorized CA, wrong peer and wrong manifest must each fail closed.
        must_reject(lambda: cluster.trace(catalog, nodes, other, seed, 1))
        request = dict(pin=pin, ids=[seed], strict=False)
        must_reject(lambda: cluster.exchange(context, (*nodes[-1][:2], "0"*64), request))
        must_reject(lambda: cluster.exchange(context, nodes[-1], {**request, "pin": "0"*64}))
        must_reject(lambda: cluster.exchange(context, nodes[0], request))
        # On cold restart a damaged hot override must not be masked by a healthy cold tier.
        workers[-1].process.kill()
        workers[-1].process.wait(timeout=3)
        broken = home/str(count-1)/"shard-0015"/f"{cold_page}.idx"
        broken.write_bytes(b"damaged")
        must_reject(query)
        broken.unlink()
        check(query()["ordinals"] == result["ordinals"])
        return dict(verified=rows, workers=len(nodes), tls="1.3/mutual", ordinals=len(result["ordinals"]),
                    pages=len(result["pages"]), calls=result["calls"], cold_reads=result["cold"],
                    misses=result["misses"], repeat_hits=hot["hits"], repeat_misses=hot["misses"],
                    strict_and_candidate_parity=True, failure_recovery=True)


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv)>1 else ROOT/"native/segments/target/release/tg-segments"
    with tempfile.TemporaryDirectory() as work:
        print(json.dumps(exercise(Path(work), path)))
