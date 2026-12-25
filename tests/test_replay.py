"""Independent cases: never inspect acceptance fixture outputs."""
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tracegraph.replay import replay


def event(name, t, op="replace", actor="P", obj="F", host="H"):
    return dict(id=name, t=t, op=op, host=host, pid=22, actor=actor, object=obj)


def query(seed="out", **overrides):
    return dict(seed=seed, start=0, end=40, direction="backward",
                max_events=30, max_hops=4) | overrides


ROWS = [event("stale", 1, actor="writer1"), event("w", 4, actor="writer2"),
        event("in", 8, "read"), event("out", 12, obj="result")]


class ReplayTests(unittest.TestCase):
    def test_overwrite(self):
        observed = replay(ROWS, query())
        self.assertEqual(observed, dict(events=["w", "in", "out"], context=[],
            links=[["w", "in", "version"], ["in", "out", "actor"]],
            issues=[], truncated=False))

    def test_window_context_no_actor_lookback(self):
        data = [event("w", -3), event("in", 1, "read"), event("out", 2, obj="G")]
        result = replay(data, query("in", direction="forward", end=2, max_hops=0))
        self.assertEqual(result["events"], ["in"])
        self.assertEqual(result["context"], ["w"])
        self.assertEqual(result["links"], [["w", "in", "version"]])
        self.assertFalse(result["truncated"])

    def test_missing_version_no_other_branch(self):
        rows = ROWS[2:] + [event("noise", 4, "read", "Q", "secret"),
                           event("other", 7, host="other")]
        self.assertEqual(replay(rows, query())["issues"], ["missing_version:in"])

    def test_ties_missing_and_partial(self):
        for extra, expected in [(event("x", 4, actor="E"), "ambiguous_version:in"),
                                (event("x", 8, actor="E"), "ambiguous_version:in"),
                                (event("x", 6, "partial", "E"), "partial_version:in")]:
            with self.subTest(extra=extra):
                result = replay([extra, *ROWS], query())
                self.assertEqual(result["issues"], [expected])
                self.assertEqual(result["events"], ["in", "out"])

    def test_tied_actor_is_a_barrier(self):
        rows = [event("a", 0), event("b", 1), event("c", 1), event("out", 2)]
        self.assertEqual(replay(rows, query())["events"], ["out"])
        self.assertEqual(replay(rows, query("c"))["issues"], ["ambiguous_actor:c"])

    def test_budget_and_version_priority(self):
        rows = [event("old", 0, actor="WW"), event("a", 1, obj="Z"),
                event("write", 3, actor="WW"), event("out", 4, "read")]
        for cap, at, truncated in [(1, ["out"], True), (2, ["write", "out"], True),
                                   (4, ["old", "a", "write", "out"], False)]:
            result = replay(rows, query(max_events=cap))
            self.assertEqual(result["events"], at)
            self.assertIs(result["truncated"], truncated)
        self.assertTrue(replay(rows, query(max_hops=0))["truncated"])
        self.assertFalse(replay(rows, query(max_hops=2))["truncated"])

    def test_parallel_edges_and_sort_order(self):
        rows = [event("w", 4), event("in", 5, "read"), event("out", 5, "read", "B")]
        res = replay(rows, query("w", direction="forward"))
        self.assertEqual(res["links"], [["w", "in", "actor"], ["w", "in", "version"],
                                       ["w", "out", "version"]])

    def test_input_permutation_id_rename_shift(self):
        for seed in range(10):
            rng = random.Random(seed)
            keys = {r["id"]: f"α{seed}-{n}" for n, r in enumerate(ROWS)}
            shift = rng.randint(-10000, 10000)
            data = [dict(r, t=r["t"] + shift, id=keys[r["id"]]) for r in ROWS]
            data += [dict(reversed(list(data[1].items())))]
            rng.shuffle(data)
            r = replay(data, query(keys["out"], start=shift, end=shift+40))
            self.assertEqual(r["links"], [[keys["w"], keys["in"], "version"],
                                          [keys["in"], keys["out"], "actor"]])


class InputTests(unittest.TestCase):
    def test_strict_schema(self):
        for delta in [dict(id=" "), dict(actor=""), dict(pid=True), dict(t=False),
                      dict(host=None), dict(op="create"), dict(t=3.0), dict(more=3)]:
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                replay([*ROWS, event("x", 2) | delta], query())
        for delta in [dict(max_hops=False), dict(max_events=0), dict(direction="f"),
                      dict(seed=""), dict(end=0), dict(start=2.5), dict(excess=True)]:
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                replay(ROWS, query() | delta)
        with self.assertRaises(ValueError):
            replay([*ROWS, event("w", 1)], query("unknown"))

    def test_cli_utf8_and_errors(self):
        with tempfile.TemporaryDirectory(prefix="数据 私有 ") as d:
            source = Path(d, "事件 记录.jsonl")
            config = Path(d, "查询.json")
            args = [sys.executable, "-m", "tracegraph", "replay",
                    "--input", str(source), "--query", str(config)]
            def run(expected, *options):
                p = subprocess.run(args + list(options), capture_output=True, timeout=15)
                self.assertEqual(p.returncode, expected, p.stderr)
                if expected:
                    self.assertEqual(p.stdout, b"")
                    self.assertTrue(p.stderr)
                    self.assertNotIn(d.encode(), p.stderr)
                    self.assertNotIn(b"SECRET", p.stderr)
                    self.assertNotIn(b"Traceback", p.stderr)
                else:
                    self.assertEqual(json.loads(p.stdout)["events"], ["檔案"])
            config.write_text(json.dumps(query("檔案")), encoding="utf-8")
            run(2)
            good = json.dumps(event("檔案", 0), ensure_ascii=False).encode()
            for bad in [b"\xff", b"{SECRET", b"[null]", b"\n", b" "*8388609,
                        b'{"t":0,'+good[1:], good + b'\n"SECRET"']:
                source.write_bytes(bad)
                run(3 if bad == b"\n" else 2)
            source.write_bytes(b"\n"+good+b"\r\n")
            run(0)
            run(2, "--SECRET")
            config.write_text(json.dumps(query("檔案", start=1)), encoding="utf-8")
            run(3)
            config.write_bytes(b"\xff")
            run(2)
