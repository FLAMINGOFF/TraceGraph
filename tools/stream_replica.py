"""Disposable PostgreSQL physical standby drill. Never accepts a DSN or existing data directory."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph.cluster import Cluster  # noqa: E402


def check(condition):
    if not condition:
        raise RuntimeError("INVARIANT")


def wait_until(predicate, seconds=15):
    end = time.monotonic()+seconds
    while not predicate():
        check(time.monotonic() < end)
        time.sleep(.1)


class Sandbox:
    def __init__(self, home, binaries):
        import pwd
        import psycopg

        self.home, self.binaries = home, binaries
        self.user = pwd.getpwuid(os.getuid()).pw_name
        self.primary = home/"primary"
        self.replica = home/"replica"
        self.host = "127.0.0.1"
        with socket.socket() as first, socket.socket() as second:
            first.bind((self.host, 0))
            second.bind((self.host, 0))
            self.a, self.b = first.getsockname()[1], second.getsockname()[1]
        password = secrets.token_hex(32)
        (home/"bootstrap").write_text(password+"\n")
        Path(os.environ["PGPASSFILE"]).write_text(
            "".join(f"{self.host}:{port}:*:*:{password}\n" for port in (self.a, self.b)))
        self.stage = "bootstrap"
        # libpq accepts comma-separated loopback addresses and ports.
        self.dsn = psycopg.conninfo.make_conninfo(host=f"{self.host},{self.host}", port=f"{self.a},{self.b}",
                                                user=self.user, dbname="postgres")
        self.service = Cluster(self.dsn)

    def run(self, tool, *args, codes=(0,)):
        result = subprocess.run([self.binaries/tool, *map(str, args)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=45)
        check(result.returncode in codes)
        return result.returncode

    def start(self, stack, db):
        stack.callback(self.stop, db)
        self.run("pg_ctl", "-w", "-t", 30, "-D", db, "-l", self.home/(db.name+".log"), "start")

    def stop(self, db):
        if (db/"postmaster.pid").exists():
            self.run("pg_ctl", "-w", "-t", 20, "-D", db, "stop", "-m", "fast")
        check(not (db/"postmaster.pid").exists())

    def sql(self, port, stmt):
        import psycopg
        with psycopg.connect(host=self.host, port=port, user=self.user, dbname="postgres",
                             connect_timeout=3, options="-c statement_timeout=5000") as db:
            return db.execute(stmt).fetchone()

    def check_routing(self, port):
        with self.service.connect() as db:
            check(db.execute("SHOW port").fetchone() == (str(port),))
            check(db.execute("SELECT pg_is_in_recovery()").fetchone() == (False,))
            check(db.execute("SHOW listen_addresses").fetchone() == (self.host,))

    def drill(self, stack):
        import psycopg

        primary, replica = self.primary, self.replica
        self.stage = "initdb"
        self.run("initdb", "-D", primary, "--no-locale", "--encoding=UTF8",
                 "--auth-local=reject", "--auth-host=scram-sha-256", "--data-checksums",
                 "--pwfile", self.home/"bootstrap")
        (self.home/"bootstrap").unlink()
        with (primary/"postgresql.conf").open("a") as conf:
            conf.write(f"""
listen_addresses='{self.host}'
unix_socket_directories=''
port={self.a}
wal_level=replica
max_wal_senders=4
wal_keep_size='32MB'
hot_standby=on
fsync=on
full_page_writes=on
shared_buffers='24MB'
""")
        self.stage = "primary"
        self.start(stack, primary)
        self.check_routing(self.a)
        self.stage = "basebackup"
        self.run("pg_basebackup", "-h", self.host, "-p", self.a, "-U", self.user,
                 "-D", replica, "-X", "stream", "-c", "fast", "-R", "--no-password")
        self.stage = "verify_backup"
        self.run("pg_verifybackup", replica)
        with (replica/"postgresql.conf").open("a") as conf:
            conf.write(f"\nport={self.b}\n")
        self.stage = "replica"
        self.start(stack, replica)
        check(self.sql(self.b, "SELECT pg_is_in_recovery()") == (True,))
        check(self.sql(self.b, "SHOW listen_addresses") == (self.host,))
        # This setting belongs solely to the primary. The promoted standby will
        # accept writes without waiting indefinitely for a nonexistent third host.
        with (primary/"postgresql.conf").open("a") as conf:
            conf.write("\nsynchronous_standby_names='*'\nsynchronous_commit='remote_apply'\n")
        self.run("pg_ctl", "-D", primary, "reload")
        self.stage = "synchronous_replication"
        wait_until(lambda: self.sql(self.a, """SELECT count(*) FROM pg_stat_replication
            WHERE state='streaming' AND sync_state='sync'""") == (1,))
        check(self.sql(self.a, "SHOW synchronous_commit") == ("remote_apply",))
        self.stage = "write"
        schema = self.service.migrate()
        token = self.service.issue("synthetic")
        self.service.log("worker-a", "checkpoint", "before")
        self.service.schedule("fixture")
        first = self.service.claim("worker-a", 6)
        check(first == ("fixture", 1))
        self.stage = "replay"
        check(self.sql(self.b, "SELECT operation,outcome FROM tg_receipt") == ("checkpoint", "before"))
        check(self.sql(self.b, "SELECT owner,epoch FROM tg_work") == ("worker-a", 1))
        check(self.sql(self.b, "SELECT count(*) FROM tg_nonce") == (1,))

        self.stage = "stop_primary"
        self.stop(primary)
        with socket.socket() as probe:
            probe.settimeout(1)
            check(probe.connect_ex((self.host, self.a)) != 0)
        check(self.sql(self.b, "SELECT pg_is_in_recovery()") == (True,))
        try:
            with self.service.connect():
                raise RuntimeError("READ_ONLY_ENDPOINT_ACCEPTED")
        except psycopg.OperationalError:
            pass
        self.stage = "promotion"
        self.run("pg_ctl", "-D", replica, "-w", "-t", 20, "promote")
        self.check_routing(self.b)
        check(self.service.migrate() == schema)
        check(self.service.consume("synthetic", token) and not self.service.consume("synthetic", token))
        check(self.service.claim("worker-b") is None)
        self.service.log("worker-b", "checkpoint", "after")
        check(self.sql(self.b, """SELECT array_agg(outcome ORDER BY seq)
                  FROM tg_receipt""") == (["before", "after"],))
        self.stage = "lease"
        wait_until(lambda: self.sql(self.b, "SELECT until_at<=now() FROM tg_work") == (True,))
        second = self.service.claim("worker-b", 60)
        check(second == ("fixture", 2))
        check(not self.service.finish("fixture", "worker-a", 1))
        check(not self.service.finish("fixture", "worker-b", 1))
        check(self.service.finish("fixture", "worker-b", 2))
        check(not self.service.finish("fixture", "worker-b", 2))
        check(self.service.claim("worker-c") is None)
        self.stage = "shutdown"
        return dict(version=self.sql(self.b, "SHOW server_version_num")[0],
                    physical_streaming=True, synchronous="remote_apply", backup_verified=True,
                    read_only_rejected=True, primary_stopped=True, manual_promotion=True,
                    same_client_dsn=True, receipts=2, challenge_consumed_once=True,
                    epochs=[first[1], second[1]], stale_worker_fenced=True, loopback_only=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path, help="trusted PostgreSQL server binaries")
    parser.add_argument("--disposable", required=True, action="store_true")
    args = parser.parse_args()
    if os.name != "posix" or os.geteuid() == 0:
        parser.error("requires a non-root POSIX account")
    binaries = args.pg_bin.resolve(strict=True)
    check(all((binaries/entry).is_file() for entry in (
        "pg_ctl", "pg_basebackup", "pg_verifybackup", "initdb", "postgres")))
    # This standalone subprocess never imports a host service profile or password.
    for key in list(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="tg-pg-", dir="/tmp") as directory:
        os.environ["HOME"] = directory
        os.environ["PGPASSFILE"] = str(Path(directory)/"passfile")
        Path(os.environ["PGPASSFILE"]).touch(mode=0o600)
        test = Sandbox(Path(directory), binaries)
        try:
            with ExitStack() as stack:
                result = test.drill(stack)
        except Exception:
            raise SystemExit(f"REPLICA_CHECK_FAILED at {test.stage}") from None
    print(json.dumps(result))


if __name__ == "__main__":
    main()
