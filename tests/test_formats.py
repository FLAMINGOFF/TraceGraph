"""Synthetic offline binary, text and JSON exports including graph boundaries."""
from contextlib import closing
import gzip
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from tracegraph import graph, store
if __package__:
    from .evtx_fixture import synthetic_evtx
else:
    from evtx_fixture import synthetic_evtx


def win(code, recno, **data):
    return {"Event": {"System": {
        "Provider": {"#attributes": {"Name": "Microsoft-Windows-Sysmon"}},
        "Channel": "Microsoft-Windows-Sysmon/Operational", "Computer": "HOST1",
        "EventID": code, "EventRecordID": recno,
        "TimeCreated": {"#attributes": {"SystemTime": f"2026-02-01T00:00:0{recno}.0000007Z"}},
    }, "EventData": data}}


def capture(order="<", nano=False):
    header = struct.pack(order + "IHHIIII", 0xa1b23c4d if nano else 0xa1b2c3d4, 2, 4, 0, 0, 4096, 1)
    packet = (bytes(12) + b"\x08\x00" + bytes.fromhex("450000260000000001110000c0000201c0000202") +
              struct.pack("!HHHH", 1234, 1235, 18, 0) + b"not-public")
    raw = struct.pack(order + "IIII", 1000, 123, len(packet), len(packet)) + packet
    return header + raw


class FormatTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "cases"

    def put(self, kind, *rows, case="lab", **opts):
        data = b"".join(row if isinstance(row, bytes) else json.dumps(row).encode() + b"\n" for row in rows)
        path = self.base / "例子"
        path.write_bytes(data)
        return store.ingest(self.root, case, [(kind, path)], build_graph=graph.build_graph,
                            rules=graph.RULESET, parquet=False, **opts)

    def db(self, sid=None):
        return self.enterContext(closing(store.open_snapshot(self.root, "lab", sid)))

    @unittest.skipUnless(find_spec("evtx"), "Native binary EVTX reader not installed")
    def test_evtx_record_bytes_and_corruption(self):
        data = synthetic_evtx()
        m = self.put("evtx", data)
        self.assertEqual(m["operations"], {"auth": 1})
        key = self.db().execute("SELECT id FROM events").fetchone()[0]
        proof = store.evidence(self.root, "lab", m["snapshot_id"], key)
        self.assertEqual((proof["coordinate"], proof["offset"], proof["line_no"]), ("record", 4608, 1))
        self.assertTrue(proof["verified"])
        size = int.from_bytes(data[4612:4616], "little")
        self.assertEqual(proof["raw_digest"], hashlib.sha256(data[4608:4608 + size]).hexdigest())
        self.assertEqual(json.loads(proof["raw"])["Event"]["System"]["Computer"], "offline")
        tampered = bytearray(data)
        tampered[4650] ^= 1
        with self.assertRaises(ValueError):
            self.put("evtx", bytes(tampered))
        self.assertEqual(store.current(self.root, "lab"), m["snapshot_id"])

    def test_sysmon_process_guid_only_and_precision(self):
        guid, parent = "{00000001-abcd-1234-0000-000000000000}", "{00000002-abcd-1234-0000-000000000000}"
        create = win(1, 1, ParentProcessGuid=parent, ProcessGuid=guid, ParentProcessId=234, ProcessId=456,
                     Image="C:/Windows/tool.exe", CommandLine="not-indexed")
        flow = win(3, 2, ProcessGuid=guid.lower(), ProcessId=456, SourceIp="192.0.2.1", DestinationPort="9001")
        file = win(11, 3, ProcessId=456, TargetFilename="report.log")
        invalid = win(1, 4)
        invalid["Event"]["System"]["Provider"] = "Other"
        m = self.put("sysmon", create, flow, file, invalid)
        self.assertEqual(m["errors"], {"PROVIDER_CONFLICT": 1})
        db = self.db()
        rows = list(db.execute("SELECT * FROM events ORDER BY t"))
        self.assertNotIn("not-indexed", rows[0]["meta"])
        self.assertEqual(json.loads(rows[1]["meta"])["dest_port"], 9001)
        self.assertEqual(rows[0]["hi"] - rows[0]["lo"], 1)
        self.assertEqual([tuple(r) for r in db.execute("SELECT src,dst,kind FROM edges")],
                         [(rows[0]["id"], rows[1]["id"], "create")])
        self.assertIsNone(rows[2]["actor"])

    def test_evtx_winlog_json_and_holdover_pid(self):
        winlog = {"channel": "Security", "provider_name": "Microsoft-Windows-Security-Auditing",
                  "computer_name": "lab", "event_id": 4625, "record_id": 100,
                  "event_data": {"ProcessId": "0xF", "IpAddress": "192.0.2.1"}}
        self.put("evtx", {"winlog": winlog, "@timestamp": "2026-06-01T06:00:00-05:00"})
        row = self.db().execute("SELECT * FROM events").fetchone()
        self.assertIsNone(row["actor"])
        self.assertEqual((row["op"], row["pid"]), ("auth", 15))
        self.assertEqual(json.loads(row["meta"])["event_id"], 4625)

    def test_auditd_text_json_and_quarantine(self):
        raw = b'node=host type=SYSCALL msg=audit(1710000123.321:442): syscall=1 pid=6 exe="/usr/bin/job" success=yes\n'
        m = self.put("auditd", raw, b"broken\n", dict(node="host", type="PATH", ts="1710000123.321",
                                                        serial=442, data={"pid": 6}))
        self.assertEqual(m["counts"]["rejected"], 1)
        db = self.db()
        a, b = db.execute("SELECT * FROM events ORDER BY t")
        self.assertEqual(a["object"], b["object"])
        self.assertEqual(a["t"], 1710000123321000)
        self.assertEqual(db.execute("SELECT count(*) FROM edges").fetchone()[0], 0)

    def test_zeek_tsv_header_resume(self):
        data = (b"#separator \\x09\n#path\tconn\n#fields\tts\tuid\tid.orig_h\tid.resp_p\tproto\n"
                b"1700000000.001\tC01\t192.0.2.1\t8080\ttcp\n#close\t2026-01-01\n")
        with patch.object(store, "BATCH", 3):
            with self.assertRaisesRegex(ValueError, "CANCELLED"):
                self.put("zeek", gzip.compress(data, mtime=0), cancelled=iter([False, False, True]).__next__)
            m = self.put("zeek", gzip.compress(data, mtime=0))
        self.assertEqual(m["counts"]["headers"], 4)
        self.assertEqual(m["counts"]["events"], 1)
        event = self.db().execute("SELECT * FROM events").fetchone()
        self.assertEqual(event["object"], "C01")
        proof = store.evidence(self.root, "lab", m["snapshot_id"], event["id"])
        self.assertEqual(proof["line_no"], 4)
        self.assertTrue(proof["verified"])
        self.assertEqual(json.loads(event["meta"])["dest_port"], 8080)

    def test_zeek_json_and_suricata_eve_not_joined_by_ip(self):
        self.put("zeek", {"ts": 1700000000, "uid": "C02", "id.orig_h": "192.0.2.1"})
        m = self.put("suricata", {"timestamp": "2023-11-14T22:13:20.000000+0000", "event_type": "alert",
                                  "src_ip": "192.0.2.1", "dest_port": 8080, "flow_id": 9,
                                  "alert": {"severity": 2, "signature": "Synthetic example"}})
        self.assertEqual(m["operations"], {"alert": 1, "bro": 1})
        db = self.db()
        row = db.execute("SELECT * FROM events WHERE op='alert'").fetchone()
        self.assertEqual(json.loads(row["meta"])["severity"], 2)
        self.assertEqual(db.execute("SELECT count(*) FROM edges").fetchone()[0], 0)

    def test_pcap_boundaries_privacy_and_endianness(self):
        for order, nano in [("<", False), (">", True)]:
            raw = capture(order, nano)
            m = self.put("pcap", raw)
            row = self.db().execute("SELECT * FROM events ORDER BY t LIMIT 1").fetchone()
            self.assertEqual(row["t"], 1000000000 + (0 if nano else 123))
            self.assertEqual(row["hi"] - row["lo"], int(nano))
            meta = json.loads(row["meta"])
            self.assertEqual((meta["src_ip"], meta["dest_port"], meta["proto"]), ("192.0.2.1", 1235, "udp"))
            proof = store.evidence(self.root, "lab", m["snapshot_id"], row["id"])
            self.assertTrue(proof["verified"])
            self.assertNotIn("not-public", proof["raw"])
            self.assertEqual(proof["offset"], 24)
            self.assertEqual(proof["raw_digest"], hashlib.sha256(raw[24:]).hexdigest())
        with self.assertRaisesRegex(ValueError, "TRUNCATED_PCAP"):
            self.put("pcap", capture()[:-1])
        self.assertEqual(store.current(self.root, "lab"), m["snapshot_id"])

    def test_cloud_providers(self):
        when = "2025-01-01T00:00:00Z"
        self.put("cloudtrail", dict(eventTime=when, eventName="ListObjects", eventSource="s3.amazonaws.com",
                                     eventID="a", recipientAccountId="123", sourceIPAddress="192.0.2.1"))
        self.put("azure", dict(eventTimestamp=when, operationName={"value": "resourceRead"},
                                subscriptionId="example", eventDataId="b", resourceId="one"))
        m = self.put("gcp", dict(timestamp=when, insertId="a", logName="job",
                                 protoPayload={"methodName": "storage.objects.list", "serviceName": "storage"}))
        self.assertEqual(m["operations"], {"cloud": 3})
        db = self.db()
        self.assertEqual({json.loads(r[0])["action"] for r in db.execute("SELECT meta FROM events")},
                         {"ListObjects", "resourceRead", "storage.objects.list"})

    def test_unnamed_event_keeps_identity_when_clock_changes(self):
        data = capture()
        before = self.put("pcap", data)
        after = self.put("pcap", data, offset_us=10)
        row1 = self.db(before["snapshot_id"]).execute("SELECT id,host,t FROM events").fetchone()
        row2 = self.db(after["snapshot_id"]).execute("SELECT id,host,t FROM events").fetchone()
        self.assertEqual(row1[:2], row2[:2])
        self.assertEqual(row2[2], row1[2] + 10)

    def test_calibration_reprojects_without_mutating_history(self):
        row = {"id": "e", "hostname": "host", "actorID": "a", "object": "FILE", "action": "READ",
               "timestamp_ms": 1000, "offset_us": 2, "uncertainty_us": 5}
        original = self.put("ecar", row)
        corrected = self.put("ecar", row, offset_us=-200, uncertainty_us=20)
        self.assertNotEqual(original["snapshot_id"], corrected["snapshot_id"])
        self.assertEqual(corrected["counts"]["events"], 1)
        event = self.db().execute("SELECT * FROM events").fetchone()
        self.assertEqual((event["t"], event["lo"], event["hi"]), (999802, 999777, 999827))
        self.assertEqual(self.db(original["snapshot_id"]).execute("SELECT t FROM events").fetchone()[0], 1000002)
        proof = store.evidence(self.root, "lab", corrected["snapshot_id"], event["id"])
        self.assertEqual((proof["offset_us"], proof["uncertainty_us"]), (-200, 20))
        for bad in (-1, False, 0.1):
            with self.assertRaisesRegex(ValueError, "INVALID_CLOCK"):
                self.put("ecar", row, uncertainty_us=bad)
