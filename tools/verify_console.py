"""Exercise the console, including clearing stale results. Disposable localhost certificates only."""
import json
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tracegraph import gateway, service, team_network as net
from tools.verify_network import _certificates


def setup(home):
    _certificates(home)
    root=home/"tenants"/"ops"
    root.mkdir(parents=True,mode=0o700)
    password=secrets.token_urlsafe(24)
    service.dispatch(root,"import",dict(case_id="Lab",user="Admin",password=password,parquet=False,
                        path=ROOT/"fixtures/01_backward/events.jsonl",kind="replay"))
    pin=net.fingerprint(home/"reader.pem")
    path=home/"policy.json"
    path.write_text(json.dumps(dict(version=2,members=[dict(sha256=pin,tenant="ops",case_id="Lab",
                          user="Admin",until=int(time.time())+900,methods=["search","trace"])])))
    return path,password


def run():
    from playwright.sync_api import sync_playwright
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        home=Path(tmp)
        path,password=setup(home)
        tls=net.tls(home/"ca.pem",home/"server.pem",home/"server.key",server=True)
        with gateway.Gateway(("127.0.0.1",0),home,path,tls) as server:
            Thread(target=server.serve_forever,daemon=True).start()
            origin="https://console.invalid"
            try:
                browser=pw.chromium.launch(executable_path=os.getenv("TRACEGRAPH_CHROMIUM"))
                # Relay same-origin browser requests through a real, CA-checked mTLS client.
                # No host certificate installation or browser trust exemptions.
                from contextlib import closing
                tls_client=net.tls(home/"ca.pem",home/"reader.pem",home/"reader.key",server=False)
                def relay(route):
                    request=route.request
                    if not request.url.startswith(origin+"/"):
                        return route.abort()
                    with closing(gateway.HTTPSConnection(*server.server_address,context=tls_client)) as client:
                        client.request(request.method,request.url[len(origin):],request.post_data_buffer,
                            {"Content-Type":request.headers.get("content-type","")})
                        response=client.getresponse()
                        route.fulfill(status=response.status,headers=dict(response.getheaders()),body=response.read())
                context=browser.new_context()
                context.route("**/*",relay)
                page=context.new_page()
                errors=[]
                page.on("pageerror",lambda e:errors.append(e.name))
                page.goto(origin,wait_until="networkidle")
                assert "ops / Lab / Admin" in " ".join(page.locator("#scope").inner_text().split())
                page.fill("#pass",password)
                page.click("#go")
                page.wait_for_function("document.querySelector('#state').textContent==='已完成'",timeout=15000)
                assert json.loads(page.locator("#output").inner_text())["total"]==5
                assert not page.locator("#pass").input_value()
                page.click("#clear")
                assert not page.locator("#output").inner_text()
                page.set_viewport_size(dict(width=375,height=812))
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                assert not errors
                browser.close()
                print("PASS private browser query, automatic password clearing, reset and mobile width")
            finally:
                server.shutdown()


if __name__=="__main__":
    run()
