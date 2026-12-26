"""Protocol contract checks. Actual disposable mTLS peers run in tools/verify_network.py."""
from io import BytesIO
import json
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import patch

from tracegraph import team_network as net


class Protocol(unittest.TestCase):
    def test_scoped_requests_and_fixed_budgets(self):
        self.assertEqual(net.validate(dict(method="notes", params={})), ("notes", {}))
        _, params = net.validate(dict(method="trace", params=dict(seed="event-1")))
        self.assertEqual((params["max_events"], params["max_edges"], params["max_hops"]), (250, 500, 12))
        for operation, params in [
            ("search", {"case_id": "Another"}), ("search", {"limit": 251}),
            ("timeline", {"start": True}), ("timeline", {"end": 2**64}),
            ("notes", {"user": "Other"}), ("note", {"text": None}), ("trace", {"strict": 1}),
            ("search", {"path": "file"}), ("search", {"text": "\0"}),
            ("hypotheses", {"exclude": [1]}), ("annotate", {"event_id": "missing-vote"}),
            ("trace", {}), ("ask", {}), ("export", {}), ("evidence", {}), ("members", {}),
        ]:
            with self.subTest(operation=operation), self.assertRaisesRegex(ValueError, "REQUEST_DENIED"):
                net.validate(dict(method=operation, params=params))

    def test_bounded_utf8_records(self):
        state = {"params": {"text": "示例"}, "method": "note"}
        payload = net._encode(state, net.FRAME)
        self.assertEqual(net._read(BytesIO(payload)), state)
        with self.assertRaises(EOFError):
            net._read(BytesIO())
        for malformed in [payload[:-1], b'{"k":1,"k":2}\n', b'[]\n', b" " * net.FRAME + b"{}\n"]:
            with self.assertRaises(ValueError):
                net._read(BytesIO(malformed))
        with self.assertRaisesRegex(ValueError, "RESPONSE_LIMIT"):
            net._encode(state, 3)
        with self.assertRaisesRegex(ValueError, "^REQUEST_FAILED$"):
            net._receive(BytesIO(b'{"error":"unexpected remote message"}\n'), net.FRAME)

    def test_policy_refresh_is_strict(self):
        entry = dict(case_id="Review", user="Reviewer", sha256="0"*64)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "policy.json"
            path.write_text(json.dumps({"version": 1, "members": [entry]}))
            self.assertEqual(net.policy(path), {entry["sha256"]: ("Review", "Reviewer")})
            for changed in ([entry, entry], [dict(entry, case_id="")], [dict(entry, role="admin")],
                            [dict(entry, user=None)], [dict(entry, sha256="abc")], ["invalid"]):
                path.write_text(json.dumps({"version": 1, "members": changed}))
                with self.assertRaisesRegex(ValueError, "INVALID_POLICY"):
                    net.policy(path)
            path.write_text('{"version":true,"members":[]}')
            with self.assertRaisesRegex(ValueError, "INVALID_POLICY"):
                net.policy(path)
            path.unlink()
            with self.assertRaisesRegex(ValueError, "INVALID_POLICY"):
                net.policy(path)

    def test_tls_and_private_interface_required(self):
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with self.assertRaisesRegex(ValueError, "PRIVATE_BIND_REQUIRED"):
            net.TeamServer(("0.0.0.0", 0), None, None, server)
        with self.assertRaisesRegex(ValueError, "TLS_REQUIRED"):
            net.TeamServer(("127.0.0.1", 0), None, None, server)
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.minimum_version = ssl.TLSVersion.TLSv1_2
        with patch.object(net.socket, "create_connection") as socket, self.assertRaisesRegex(ValueError, "TLS_REQUIRED"):
            with net.connection("localhost", 0, client, "", "Case", "Actor", lambda: ""):
                self.fail("Unexpected connection")
        socket.assert_not_called()
