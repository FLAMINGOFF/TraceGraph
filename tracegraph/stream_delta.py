"""Reuse complete independent graph components when publishing a case snapshot.

The storage layer already ensures a verified same-parser parent under its writer
lock. Never infer the actual parent from queue state or a cached HEAD value.
"""
from pathlib import Path

from . import graph, store


class Projection:
    def __init__(self, root, case):
        self.root = Path(root)
        self.case = case
        self.stats = dict(mode="existing", reused_events=0, recomputed_events=0)

    def __call__(self, db):
        """Called by store.ingest on the private staged index, before publication."""
        def full(reason):
            graph.build_graph(db)
            self.stats.update(mode="full", reason=reason,
                              recomputed_events=db.execute("SELECT count(*) FROM events").fetchone()[0])

        # An encrypted import uses an isolated temporary root. It may have no
        # externally visible parent. Never reach across that security boundary.
        parents = store._case(self.root, self.case)
        actual = Path(db.execute("PRAGMA database_list").fetchone()[2])
        if not (parents/"HEAD").is_file() or not actual.resolve().is_relative_to(parents.resolve()):
            return full("no_visible_parent")
        parent = store.manifest(self.root, self.case)
        if parent.get("parser") != store.PARSER or parent.get("rules") != graph.RULESET:
            return full("different_rules")
        index = store._snapshot(self.root, self.case, parent["snapshot_id"])/"index.sqlite"
        if index.is_symlink() or not index.is_file():
            raise ValueError("SNAPSHOT_CHANGED")
        # store.ingest has verified the prior index and original inputs. The
        # parent is never mutated and the attachment closes with the staging DB.
        db.execute("ATTACH DATABASE ? AS prior", (str(index.resolve()),))
        if db.execute("""SELECT 1 FROM prior.sources p
                    WHERE NOT EXISTS(SELECT 1 FROM main.sources s WHERE s.source_id=p.source_id)
                    LIMIT 1""").fetchone():
            return full("changed_source")
        # Network links can cross hosts, including when an append introduces a
        # new ambiguity. Do not reuse even a single edge in that situation.
        for schema in ("main", "prior"):
            if (db.execute(f"SELECT 1 FROM {schema}.bridges LIMIT 1").fetchone()
                or db.execute(f"""SELECT 1 FROM {schema}.events
                    WHERE op IN ('flow','send','receive') LIMIT 1""").fetchone()):
                return full("cross_host")
        db.execute("CREATE TEMP TABLE dirty(kind,host,PRIMARY KEY(kind,host)) WITHOUT ROWID")
        # An identifier already in the append-only ledger cannot be overwritten.
        # A changed payload deletes the old event and adds blocking write coordinates.
        for a, b in (("main","prior"), ("prior","main")):
            db.execute(f"""INSERT OR IGNORE INTO dirty SELECT e.kind,e.host FROM {a}.events e
                    WHERE NOT EXISTS (SELECT 1 FROM {b}.events p WHERE e.id=p.id)""")
        db.execute("""INSERT OR IGNORE INTO dirty
                SELECT kind,host FROM (
                SELECT * FROM main.conflicted_writes EXCEPT SELECT * FROM prior.conflicted_writes)""")
        # Temporary shadow tables restrict the ordinary graph rules to complete
        # host/source domains. Their output goes into the durable main schema.
        for table in ("events", "conflicted_writes"):
            db.execute(f"""CREATE TEMP TABLE {table} AS SELECT e.* FROM main.{table} e
                         JOIN dirty USING(kind,host)""")
        # Creation checks do a point lookup per child, including actors
        # represented only by an "other" event. Index the whole dirty subset.
        db.execute("CREATE INDEX temp.delta_actor ON events(kind,host,actor,lo,id)")
        graph.build_graph(db)
        count = db.execute("SELECT count(*) FROM temp.events").fetchone()[0]
        total = db.execute("SELECT count(*) FROM main.events").fetchone()[0]
        self.stats.update(mode="incremental", recomputed_events=count, reused_events=total-count,
                          dirty_domains=db.execute("SELECT count(*) FROM dirty").fetchone()[0])
        for table in ("events", "conflicted_writes"):
            db.execute(f"DROP TABLE temp.{table}")
        # All reusable rules depend solely on events in the same domain.
        db.execute("CREATE INDEX flow_objects ON events(kind,object,t) WHERE kind IN ('bro','zeek')")
        for table, key in (("versions", "writer"), ("issues", "event_id"), ("edges", "src")):
            db.execute(f"""INSERT INTO main.{table} SELECT v.* FROM prior.{table} v
                          JOIN prior.events e ON e.id=v.{key}
                          WHERE NOT EXISTS (SELECT 1 FROM dirty d
                              WHERE d.kind=e.kind AND d.host=e.host)""")
