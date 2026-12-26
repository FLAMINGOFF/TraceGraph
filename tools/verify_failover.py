"""Integration rehearsal on disposable volumes with an isolated test DB."""
import tempfile,sys,os,threading,concurrent.futures,secrets,time,json
from pathlib import Path
from contextlib import ExitStack
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools.verify_network import _certificates
from tracegraph import service,cluster,resilience,gateway,team_network
def rehearse(db):
    # This check expects a fresh, isolated database and never deletes objects.
    with db.connect() as conn:
        if conn.execute("SELECT to_regclass('tg_schema') IS NOT NULL").fetchone()[0]:
            raise ValueError('Requires a new empty test database')

    assert db.migrate()==2
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)
        data=path/'data'
        account=data/'tenants'/'lab'
        account.mkdir(mode=0o700,parents=True)
        volumes=[path/'a',path/'b']
        for v in volumes:v.mkdir(mode=0o700)
        case='Fixture'
        pwd=secrets.token_urlsafe(32)
        service.dispatch(account,'import',dict(case_id=case,user="Admin",password=pwd,parquet=False,
                                    path=ROOT/"fixtures/01_backward/events.jsonl",kind="replay"))
        _certificates(path)
        pin=team_network.fingerprint(path/"reader.pem")
        policy=path/'policy.json'
        policy.write_text(json.dumps(dict(version=2,members=[dict(sha256=pin,tenant="lab",case_id=case,
                           user="Admin",until=int(time.time())+350,methods=["search","trace"])])))
        ctx=team_network.tls(path/'ca.pem',path/'server.pem',path/'server.key',server=True)
        with ExitStack() as stack:
            services=[]
            for i in range(2):
                server=stack.enter_context(gateway.Gateway(("127.0.0.1",0),data,policy,ctx,db=db))
                threading.Thread(target=server.serve_forever,daemon=True).start()
                stack.callback(server.shutdown)
                sdk=gateway.SDK(*server.server_address,path/"ca.pem",path/"reader.pem",path/"reader.key")
                assert sdk.request('/health')["ok"]
                services.append((server,sdk))
            baseline=services[0][1].call('search',pwd)
            assert baseline["total"]==5
            services[0][1].standby=services[1][0].server_address
            services[0][0].shutdown()
            services[0][0].server_close()
            assert services[0][1].call('search',pwd)==baseline
            assert services[1][1].call('search',pwd)==baseline
            print("PASS same authenticated search after primary listener stopped and SDK switched automatically")
            schedule=[dict(name="daily",interval=2147483648,tenant="lab",case_id=case)]
            task='daily.'+str(int(time.time())//2147483648)
            db.schedule(task)
            assert db.claim('old',1)==(task,1)
            time.sleep(1.25)
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda _:cluster.worker(db,data,volumes,schedule,once=True),range(2)))
            assert not db.finish(task,'old',1)
            with db.connect() as conn:
                assert conn.execute("select epoch,completed is not null from tg_work").fetchall()==[(2,True)]
                receipt,=conn.execute("select outcome from tg_receipt where operation='checkpoint'").fetchall()
            receipt=receipt[0]
            assert len(receipt)==64
            profile=resilience.recover(path/'fresh',case,volumes,receipt,'Admin',pwd,publish=False)
            assert profile['verified'] and not profile['published']
            (volumes[0]/receipt/'manifest.json').write_bytes(b'corrupt synthetic manifest')
            profile=resilience.recover(path/'fresh',case,volumes,receipt,'Admin',pwd,publish=True)
            assert profile['source']==1 and profile['verified'] and profile['published']
            print("PASS two competing backup workers, one committed receipt, two copies, first corrupt, authenticated restore from second")


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser(description="Rehearse on an empty disposable PostgreSQL database in TG_TEST_DSN. Creates tables and sample receipts.")
    p.add_argument("--disposable",action="store_true",required=True)
    p.parse_args()
    if not __debug__:
        raise SystemExit("Run without -O")
    rehearse(cluster.Cluster(os.environ["TG_TEST_DSN"]))
