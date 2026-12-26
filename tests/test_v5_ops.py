"""Offline fixtures for indicator reconciliation, polling and review queues."""
import io
import json
from pathlib import Path
import tempfile
import unittest

from tracegraph import service, exchange, operations


FILE = dict(type="indicator", pattern="[file:name = 'summary.pdf']", confidence=83,
            labels=["attack.t1059", "lookalike"])


class Feed(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_local_queue(self):
        root=self.home/"cases"
        info=service.dispatch(root,"demo",{})
        ref=dict(case_id=info["case_id"])
        trace=service.dispatch(root,"trace",dict(**ref,seed=info["seed"],max_hops=7))
        ref.update(run_id=trace["run_id"],source="auto",masked=False,
                   feed=json.dumps(dict(type="bundle",objects=[FILE,dict(FILE,revoked=True),
                        dict(FILE,valid_until="2000-01-01T00:00:00Z")])))
        def queue(**kw):
            return service.dispatch(root,"operations",{**ref,**kw})
        baseline=queue()
        self.assertEqual((baseline["expired"],baseline["conflicts"]),(2,1))
        item,=baseline["alerts"]
        self.assertEqual(item["techniques"],["T1059"])
        self.assertIn(info["seed"],item["event_ids"])
        ref["alert_id"]=item["id"]
        with self.assertRaises(ValueError):
            queue(action="ticket",target="jira")
        self.assertEqual(queue(action="assign",assignee="Ada")["totals"]["assigned"],1)
        self.assertEqual(queue(masked=True)["alerts"][0]["assignee"],"")
        self.assertEqual(queue(action="approve")["totals"]["approved"],1)
        self.assertIn("fields",queue(action="ticket",target="jira")["ticket"])
        self.assertEqual(queue(action="ticket",target="servicenow")["ticket"]["correlation_id"],item["id"])
        self.assertEqual(queue(action="close")["totals"]["closed"],1)
        self.assertEqual(queue()["alerts"][0]["status"],"closed")
        with self.assertRaises(ValueError):
            queue(action="approve")

    def test_exports(self):
        def parse(data):
            row,=operations.parse(data,"auto")
            return row
        self.assertEqual(parse({"data":{"indicators":{"edges":[{"node":FILE}]}}})["source"],"opencti")
        i=parse({"Event":{"Attribute":[dict(type="domain",value="demo.invalid",to_ids=False)]}})
        self.assertFalse(parse(operations.stix([i]))["active"])
        for source,data in [
            ("splunk",dict(results=[dict(host="h",search_name="r")])),
            ("sentinel",dict(CompromisedEntity="h",AlertName="r")),
            ("elastic",{"hits":{"hits":[{"_source":{"kibana.alert.rule.name":"r","host.name":"h"}}]}}),
            ("wazuh",dict(rule=dict(description="r"),agent=dict(name="h")))]:
            row=parse(data)
            self.assertEqual((row["source"],row["value"]),(source,"h"))
        for obj in (dict(FILE,pattern="[file:name LIKE '%']"),dict(FILE,confidence=True),
                    dict(FILE,valid_from="2001-02-02")):
            with self.assertRaises(ValueError):
                parse(obj)

    def test_taxii_cursor(self):
        endpoint="https://feed.invalid/collections/one/objects/"
        def request(req,timeout):
            self.assertEqual(req.get_method(),"GET")
            self.assertEqual(req.get_header("Accept"),exchange.ACCEPT)
            self.assertIsNone(req.data)
            page=io.BytesIO(json.dumps(dict(objects=[FILE],more="next=x%2Fy" not in req.full_url,
                                             next="x/y")).encode())
            page.status=200
            return page
        ref=exchange.mirror(endpoint,self.home,transport=request)
        self.assertEqual(ref["objects"],2)
        self.assertEqual(exchange.mirror(endpoint,self.home,transport=request),ref)
        (self.home/(ref["receipt"]+".json")).write_bytes(b"corrupt")
        for url in (endpoint,"http://feed.invalid/objects/",endpoint+"?a=1"):
            with self.assertRaises(ValueError):
                exchange.mirror(url,self.home,transport=request)
