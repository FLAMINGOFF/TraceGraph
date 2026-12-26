"""Coordination only. No evidence, user assertions, query text, or passwords in SQL."""
from __future__ import annotations
from contextlib import contextmanager
import hashlib
import secrets
import time

MIGRATIONS=(
    ("""CREATE TABLE tg_nonce (token varchar(64) primary key, pin varchar(64) NOT NULL,
        expires timestamptz NOT NULL)""",
     """CREATE TABLE tg_receipt (seq bigint generated always as identity primary key,
        observed timestamptz default clock_timestamp(), operation varchar(32) NOT NULL,
        actor varchar(64) NOT NULL, outcome varchar(64) NOT NULL)"""),
    ("""CREATE TABLE tg_work (task varchar(64) primary key, due timestamptz default now(),
        owner varchar(64), epoch bigint not null default 0, until_at timestamptz,
        completed timestamptz)""",
     "CREATE INDEX tg_pending ON tg_work (due) WHERE completed IS NULL",
     """CREATE FUNCTION tg_preserve() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'append only'; END; $$""",
     """CREATE TRIGGER tg_preserve_receipts BEFORE UPDATE OR DELETE OR TRUNCATE ON tg_receipt
        FOR EACH STATEMENT EXECUTE FUNCTION tg_preserve()"""),
)


class Cluster:
    def __init__(self,dsn):
        self.dsn=dsn

    def connect(self):
        import psycopg
        return psycopg.connect(self.dsn,connect_timeout=4,target_session_attrs="read-write",
                               options="-c statement_timeout=10000")

    def migrate(self):
        with self.connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(5765741)")
            db.execute("CREATE TABLE IF NOT EXISTS tg_schema (version integer primary key)")
            version=db.execute("SELECT coalesce(max(version),0) FROM tg_schema").fetchone()[0]
            if not 0<=version<=len(MIGRATIONS):
                raise ValueError("SCHEMA_VERSION")
            for i in range(version,len(MIGRATIONS)):
                for sql in MIGRATIONS[i]:
                    db.execute(sql)
                db.execute("INSERT INTO tg_schema(version) VALUES (%s)",(i+1,))
            return len(MIGRATIONS)

    def issue(self,pin):
        value=secrets.token_hex(24)
        with self.connect() as db:
            db.execute("DELETE FROM tg_nonce WHERE expires<=now()")
            db.execute("INSERT INTO tg_nonce VALUES(%s,%s,now()+interval '180 seconds')",
                       (hashlib.sha256(value.encode()).hexdigest(),pin))
        return value

    def consume(self,pin,value):
        with self.connect() as db:
            return bool(db.execute("""DELETE FROM tg_nonce WHERE token=%s AND pin=%s AND expires>now()
                RETURNING pin""",(hashlib.sha256(value.encode()).hexdigest(),pin)).fetchone())

    def log(self,pin,operation,outcome):
        with self.connect() as db:
            db.execute("INSERT INTO tg_receipt(actor,operation,outcome) VALUES(%s,%s,%s)",(pin,operation,outcome))

    def schedule(self,task):
        with self.connect() as db:
            db.execute("INSERT INTO tg_work(task) VALUES (%s) ON CONFLICT DO NOTHING",(task,))

    def claim(self,node,seconds=60):
        if not (1<=seconds<=3600):
            raise ValueError("LEASE_LIMIT")
        with self.connect() as db:
            return db.execute("""WITH candidate AS (SELECT task FROM tg_work WHERE completed IS NULL
                AND due<=now() AND (until_at IS NULL OR until_at<=now()) ORDER BY due,task
                LIMIT 1 FOR UPDATE SKIP LOCKED)
                UPDATE tg_work w SET owner=%s,epoch=w.epoch+1,until_at=now()+%s*interval '1 second'
                FROM candidate WHERE w.task=candidate.task RETURNING w.task,w.epoch""",(node,seconds)).fetchone()

    def finish(self,task,node,epoch):
        with self.connect() as db:
            return bool(db.execute("""UPDATE tg_work SET completed=now() WHERE task=%s AND owner=%s
                AND epoch=%s AND completed IS NULL AND until_at>now() RETURNING task""",
                (task,node,epoch)).fetchone())


def worker(db,root,volumes,plan,*,once=False):
    """Warm standby workers. Only immutable encrypted backup jobs are eligible for replay."""
    from . import resilience
    from .federation import tenant_root
    node=secrets.token_hex(16)
    while True:
        for item in plan:
            name=item["name"]
            if not name.isascii() or not name.isalnum() or len(name)>40:
                raise ValueError("INVALID_PLAN")
            interval=int(item["interval"])
            if interval<60:
                raise ValueError("INVALID_INTERVAL")
            db.schedule(name+"."+str(int(time.time())//interval))
        lease=db.claim(node,600)
        if lease:
            task,epoch=lease
            item,=[i for i in plan if i["name"]==task.split(".")[0]]
            result=resilience.checkpoint(tenant_root(root,item["tenant"]),item["case_id"],volumes)
            if db.finish(task,node,epoch):
                db.log(node,"checkpoint",result["receipt"])
        if once:
            return
        if not lease:
            time.sleep(3)
