"""All inputs are generated here. No public or private records enter the test suite."""
from copy import deepcopy
import itertools
import json
from math import isclose, log
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree

from tracegraph import g6dynamic, g6models, g6route, research
from tracegraph.graph_models import Graph, OPS
from tools import g6study
from tools.develop_sage import development
from tools.sixlab import datasets, public, registry, report, study, metrics


def chain(ops, delta=1000000):
    events = [dict(id=str(i), t=i*delta, op=x) for i, x in enumerate(ops)]
    return Graph(events, [(str(i-1), str(i)) for i in range(1, len(events))])


class Learning(unittest.TestCase):
    def test_temporal_attention_never_sees_target_or_future(self):
        m, _ = g6dynamic.ready()
        g = chain(["create", "replace", "read"])
        h = chain(["create", "replace", "read", "partial"])
        self.assertEqual(m.predict(g)["2"], m.predict(h)["2"])
        h.ops[2] = OPS.index("partial")
        self.assertEqual(g6dynamic.context(g, 2), g6dynamic.context(h, 2))
        h.times[2] += 700000
        self.assertNotEqual(g6dynamic.context(g, 2), g6dynamic.context(h, 2))
        self.assertNotIn("0", m.predict(g))
        self.assertFalse(m.predict(chain(["read", "unknown", "replace"])))
        crowded = Graph([dict(id=str(i), op="read", t=0) for i in range(33)] +
                        [dict(id="x", op="replace", t=10)], [(str(i), "x") for i in range(33)])
        self.assertFalse(m.predict(crowded))

    def test_attention_gradient_and_optimization(self):
        rng = Random(8)
        g = chain(["create", "read", "send", "replace", "partial"])
        data = g6dynamic.context(g, 4)
        target = g.ops[-1]
        model = g6dynamic.Dynamic(rng)
        def loss(net):
            return -log(net.distribution(data)[target])
        old = loss(model)
        # Check a key projection, not just the final classifier.
        probe = model.heads[0].key[0]
        epsilon = 1e-5
        probe[0] += epsilon
        high = loss(model)
        probe[0] -= 2*epsilon
        low = loss(model)
        probe[0] += epsilon
        prior = probe[0]
        model.distribution(data, target, .01)
        self.assertAlmostEqual((high-low)/(2*epsilon), (prior-probe[0])/.01, places=7)
        self.assertNotEqual(prior, probe[0])
        model.fit([g], rng)
        self.assertLess(loss(model), old)

    def test_all_new_models_are_trainable_bounded_and_id_independent(self):
        original = chain(["create", "read", "send", "receive", "replace"])
        renamed = deepcopy(original)
        renamed.ids = list(reversed(renamed.ids))
        changed = deepcopy(original)
        changed.relations[0, 1] = "peer"
        for name in g6models.FAMILY:
            model = g6models.fit(name, [original], 14)
            expected = model.predict(original)
            self.assertTrue(expected)
            self.assertTrue(all(0 <= p <= 1 for p in expected.values()))
            self.assertEqual(expected, g6models.fit(name, [original], 14).predict(original))
            self.assertEqual(list(expected.values()), list(model.predict(renamed).values()))
            self.assertFalse(model.predict(chain(["create", "other", "send"])))
            if name == "heterotime":
                self.assertNotEqual(expected, model.predict(changed))
            elif name == "dynamic":
                self.assertEqual(expected, model.predict(changed))
        self.assertEqual(len(g6models.MODELS), 18)

    def test_calibration_and_priors(self):
        model = g6route.ready()
        for seq in ([0, 1], [0, 1, 2], [0]*64, [6]*6, [0, 1, 1, 2, 2, 3]):
            scores = model.count.posterior(seq, .2)
            self.assertEqual(len(scores), len(seq))
            self.assertTrue(all(0 <= p <= 1 for p in scores))
        _, posterior = model.exchange.posterior([1, 1, 1])
        self.assertEqual(posterior, [0., 0., 0.])
        g = chain(["create", "other", "read"])
        self.assertEqual(model.infer(g), ("none", {}))
        self.assertEqual(model.predict(chain(["alert", "dns", "flow"])), {})

    def test_count_messages_match_enumeration(self):
        from math import comb
        model = g6route.ready().count
        ref = model.model
        seq = [0, 1, 3, 2]
        rates = model.posterior(seq, .2)
        normalizer = 0.
        sums = [0.]*len(seq)
        # Enumerate edit bits; use independent forward probabilities over clean paths.
        for edits in itertools.product((0, 1), repeat=len(seq)):
            k = sum(edits)
            mass = comb(len(seq), k)*model.rate**k*(1-model.rate)**(len(seq)-k)
            prior = .05+.95*min(2000., (.8*model.frequency[k]+(.2 if k == 0 else 0))/mass)
            v = ref.start
            for i, (op, edit) in enumerate(zip(seq, edits)):
                if i:
                    u = [0.]*len(v)
                    for p, jumps in zip(v, ref.adj):
                        for j, weight in jumps:
                            u[j] += p*weight
                    v = u
                v = [p*l*(err if edit else 1-err) for p, l, err in zip(v, ref.like[op], ref.error[op])]
            weight = prior*sum(a*b for a, b in zip(v, ref.end))
            normalizer += weight
            for i, edit in enumerate(edits):
                sums[i] += edit*weight
        self.assertTrue(all(isclose(a, b/normalizer, rel_tol=1e-9) for a, b in zip(rates, sums)))

    def test_frozen_swap_regression_and_additive_desktop(self):
        cases = [development(4100+i) for i in range(24)]
        result = g6study.scenario(g6route.ready(), cases)
        full = result["full"]
        self.assertGreater(full["v6"]["f1"], full["v5"]["f1"])
        self.assertLessEqual(full["v6"]["coverage"], 1.)
        self.assertIn("bootstrap", full["v6"])
        g, _ = cases[0]
        trace = dict(events=[dict(id=k, op=OPS[g.ops[i]], t=g.times[i], kind="internal")
                             for i, k in enumerate(g.ids)],
                     links=[(g.ids[i], g.ids[j]) for i, j in g.edges], truncated=False)
        before = deepcopy(trace)
        scores = research.score(trace, {"algorithm": "sage4"})
        self.assertEqual(before, trace)
        for key in ("candidate_v6", "dynamic_v6", "structural"):
            self.assertEqual(scores[key]["scored"]+scores[key]["abstained"], g.total)
        self.assertEqual(scores["candidate_v6"], g6route.summary(g))
        self.assertEqual(scores["dynamic_v6"], g6dynamic.summary(g))


def fixture(path, supported=False):
    scenes = []
    for split in datasets.SPLITS:
        repeats = 12 if supported and split in ("select", "gate") else 1
        for _ in range(repeats):
            i, rows, labels = len(scenes), [], {}
            size = 40 if supported else 10
            for j in range(size):
                changed = split in datasets.SPLITS[2:] and supported and j == size-1
                action = "Receiving" if j%2 and not changed else "Deleting"
                rows.append(f"101201 1230{j:02} 200 INFO Synthetic: {action} block blk_{i+1}")
                labels[str(j+1)] = changed
            file = path/f"x{i}.txt"
            file.write_text("\n".join(rows), encoding="utf8")
            item = dict(file=file.name, group=f"scene{i}", split=split, profile="hdfs")
            if split in datasets.SPLITS[2:]:
                item["labels"] = f"x{i}.labels"
                answers = labels if supported else {"1": True, "3": False}
                (path/item["labels"]).write_text(json.dumps(answers), encoding="utf8")
            scenes.append(item)
    target = path/"manifest.json"
    target.write_text(json.dumps(dict(version=6, projection="activity", scenes=scenes)), encoding="utf8")
    return target


class Evaluation(unittest.TestCase):
    def test_group_separation_and_no_holdout_leak(self):
        with TemporaryDirectory() as folder:
            home = Path(folder)
            source = fixture(home)
            first = study.run(source, ["dynamic"])
            (home/"x4.labels").write_text('{"3": true, "1": false}', encoding="utf8")
            second = study.run(source, ["dynamic"])
            self.assertNotEqual(first["dataset_digest"], second["dataset_digest"])
            for field in ("candidate", "selection", "cuts", "decision", "validation"):
                self.assertEqual(first[field], second[field])
            self.assertFalse(first["decision"]["approved"])
            self.assertNotIn("blk_", json.dumps(first))
            self.assertIn("hdfs,dynamic", report.table(first))
            self.assertIn(r"\begin{tabular}", report.table(first, True))
            ElementTree.fromstring(report.svg(first))
            # Add an unseen source. Its activities cannot enter the vocabulary, nor
            # can a holdout-only domain be described as a gated dataset.
            plan = json.loads(source.read_text())
            (home/"bgl.txt").write_text("\n".join(
                f"- {10000+i} 2000.01.01 machine 2000-01-01-05.00.01.034000 machine RAS SYS INFO event"
                for i in range(5)))
            plan["scenes"].append(dict(group="unseen", profile="bgl", split="holdout", file="bgl.txt"))
            source.write_text(json.dumps(plan))
            change = study.run(source, ["dynamic"])
            self.assertEqual(change["cuts"], first["cuts"])
            self.assertFalse(change["holdout"]["bgl"]["gated_domain"])
            self.assertEqual(change["holdout"]["bgl"]["models"]["dynamic"]["scored"], 0)
            plan["projection"] = "semantic"
            source.write_text(json.dumps(plan))
            change = study.run(source, ["dynamic"])
            self.assertEqual(change["holdout"]["bgl"]["models"]["dynamic"]["scored"], 4)
            self.assertIsNone(change["holdout"]["bgl"]["models"]["dynamic"]["f1"])
            f = home/"x4.txt"
            f.write_text(f.read_text().replace("blk_5", "blk_1").replace("1230", "1231"))
            with self.assertRaises(ValueError):
                datasets.suite(source)
            plan = json.loads(source.read_text())
            plan["scenes"][0]["labels"] = "x4.labels"
            source.write_text(json.dumps(plan))
            with self.assertRaises(ValueError):
                datasets.suite(source)

    def test_network_and_system_labels_do_not_change_features(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/"rows.csv"
            cases = {
                "bgl": "LABEL 10001 2000.01.01 machine 2000-01-01-05.00.01.034000 machine RAS SYS INFO event",
                "cicids2017": "Source IP, Destination IP, Protocol, Destination Port, Timestamp, Label\n"
                              "192.0.2.8,192.0.2.9,17,53,03/07/2017 09:52:41,LABEL",
                "unsw-nb15": "srcip,dstip,proto,service,state,stime,attack_cat,label\n"
                             "192.0.2.8,192.0.2.9,tcp,web,FIN,1234,LABEL,LABEL",
            }
            for profile, text in cases.items():
                rows = []
                for annotation in ("Normal", "Anomaly"):
                    path.write_text(text.replace("LABEL", annotation))
                    rows.append(datasets.collect(path, profile)[0])
                self.assertEqual(*rows)
                self.assertNotIn("192.0.2", json.dumps(rows))
            path.write_text("service,state,Label\nweb,test,Normal")
            with self.assertRaises((ValueError, KeyError)):
                datasets.collect(path, "unsw-nb15")

    def test_independent_selection_and_domain_veto(self):
        row = dict(tp=12, fp=1, tn=40, fn=3, unscored_positive=0, unscored_negative=0,
                   graphs=5, f1=.8, false_positive_rate=.024, coverage=1.)
        a, b = {"hdfs": row}, {"hdfs": dict(row, f1=.9)}
        select = {"base": a, "candidate": b}
        winner = study.choose(select, "base")
        self.assertEqual(winner, "candidate")
        self.assertTrue(study.gate(winner, "base", select)["approved"])
        hold = deepcopy(select)
        hold["candidate"]["hdfs"]["f1"] = .5
        self.assertFalse(study.gate(winner, "base", hold)["approved"])
        self.assertEqual(study.choose(select, "base"), winner)
        hold["candidate"]["hdfs"].update(f1=.9, coverage=.95)
        self.assertIn("coverage_regression", study.gate(winner, "base", hold)["reasons"])
        row.update(graphs=1)
        self.assertIsNone(study.choose({"base": a}, "base"))

    def test_immutable_registry_replay_activation_rollback(self):
        with TemporaryDirectory() as folder:
            home = Path(folder)
            manifest = fixture(home)
            path = home/"book.sqlite"
            body = study.run(manifest, ["dynamic"])
            key = registry.record(path, body)
            self.assertEqual(body, registry.replay(path, manifest, key))
            with self.assertRaises(ValueError):
                registry.switch(path, key)
            manifest = fixture(home, supported=True)
            a = study.run(manifest, ["dynamic"], 9216)
            b = study.run(manifest, ["dynamic"], 9217)
            self.assertTrue(a["decision"]["approved"] and b["decision"]["approved"])
            first = registry.record(path, a)
            second = registry.record(path, b)
            registry.switch(path, first)
            registry.switch(path, second)
            self.assertEqual(registry.inventory(path)["active"], second)
            self.assertEqual(registry.switch(path)["active"], first)
            self.assertEqual(registry.replay(path, manifest), a)
            with self.assertRaises(ValueError):
                registry.switch(path)
            (home/"x4.labels").write_text("{}")
            with self.assertRaises(ValueError):
                registry.replay(path, manifest, first)

    def test_block_labels_not_copied_and_ties_remain_unordered(self):
        rows = [(0, "a", None), (0, "b", None), (1, "a", None)]
        g, labels = public.graph(rows, True, {"a": "read"})
        self.assertEqual(labels, {"unit": True})
        self.assertEqual(g.edges, [(0, 2), (1, 2)])
        scene = [({"a": True, "b": False, "c": True}, {"a": .9, "b": .3})]
        cut = public.threshold(scene)
        result = public.evaluate(scene, cut)[0]
        self.assertEqual(cut, .3)
        self.assertEqual(result["recall"], .5)
        self.assertEqual(result["unscored_positive"], 1)
        class Empty:
            def predict(self, graph):
                return {}
        result, _ = metrics.measure([(g, {k: None for k in g.ids})], Empty(), 0)
        self.assertEqual(result["unknown"], 3)
        self.assertIsNone(result["f1"])


class PagedHistory(unittest.TestCase):
    def test_filtered_warmup_keeps_cohorts_and_scope_across_pages(self):
        import sqlite3
        from tools.sixlab import pages
        from tracegraph import adaptive
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE events (id TEXT,t INTEGER,lo INTEGER,hi INTEGER,kind TEXT,"
                   "host TEXT,actor TEXT,op TEXT,meta TEXT)")

        def add(key, t, hi, scope="local", host="demo", kind="azure"):
            record = (key, t, t, hi, kind, host, "actor", "read" if t%2 else "replace",
                      json.dumps({"scope": scope}))
            db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?)", record)

        for i in range(35):
            add(str(i), i, i+1 if i in (21, 22) else i)
        params = dict(start=20, end=35, host="demo", kind="azure", scope="local")
        cold = pages.profile(db, page_size=4, **params)
        params.update(warmup=0)
        warm = pages.profile(db, page_size=1, **params)
        bulk = pages.profile(db, page_size=2000, **params)
        self.assertEqual(warm["score_digest"], bulk["score_digest"])
        self.assertEqual(warm["cross_page_cohorts"], 1)
        self.assertEqual(warm["largest_cohort"], 3)
        self.assertEqual(warm["warmup"], 20)
        self.assertEqual(warm["observed"], 15)
        self.assertEqual(warm["adaptive_scored"], 15)
        self.assertGreater(warm["online_sage_scored"], cold["online_sage_scored"])
        data = [dict(r) for r in db.execute("SELECT * FROM events")]
        graph, learn = adaptive.summary(data)
        self.assertEqual(graph["scored"], warm["adaptive_scored"]+18)
        self.assertEqual(learn["scored"], warm["online_sage_scored"]+10)
        add("future", 35, 35)
        add("foreign", 3, 3, scope="external")
        add("other", 8, 8, host="elsewhere")
        add("kind", 15, 15, kind="plugin")
        add("before", -4, -1)
        add("bridge", 19, 20)
        add("late", 34, 36)
        self.assertEqual(warm, pages.profile(db, page_size=1, **params))
        with self.assertRaises(ValueError):
            pages.profile(db, start=20, end=30, warmup=21)
        with self.assertRaises(ValueError):
            pages.profile(db, page_size=2001)
        self.assertIsNone(pages.profile(db, host="missing")["adaptive_coverage"])

    def test_real_demo_store_streaming_only(self):
        from tools.sixlab import pages
        from tracegraph import service
        with TemporaryDirectory() as root:
            info = service.dispatch(root, "demo", {})
            a = pages.run(root, info["case_id"], page_size=1)
            b = pages.run(root, info["case_id"], page_size=2000)
            self.assertGreater(a["pages"], b["pages"])
            self.assertEqual(a["score_digest"], b["score_digest"])
            self.assertIsNone(a["f1"])
