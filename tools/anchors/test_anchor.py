"""Software-generated test vectors exercise offline verification only."""
from argparse import Namespace
from pathlib import Path
import subprocess
import tempfile
import unittest

from nacl.signing import SigningKey

import anchor
from anchor import proof


@unittest.skipUnless(Path("/usr/bin/openssl").is_file(), "system OpenSSL required")
class Verification(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = work/"package"
        folder.mkdir()
        for name in proof.REQUIRED:
            (folder/name).write_bytes(b"test")
        files = {name: proof.digest(folder/name) for name in proof.REQUIRED}
        body = dict(format=proof.FORMAT, files=files, audit_head="a", signed_at=1,
                    run_id="r", snapshot_id="s", sources=[])
        key = SigningKey.generate()
        public = bytes(key.verify_key)
        signature = key.sign(proof.encode(body)).signature.hex()
        (folder/"proof.json").write_bytes(proof.encode(dict(public=public.hex(), body=body, signature=signature)))
        self.args = Namespace(mode="verify", package=folder, signer=anchor.sha256(public).hexdigest(),
                              receipt=proof.digest(folder/"proof.json"), public=work/"spki.der",
                              signature=work/"test.sig")
        self.work = work

    def vector(self, *options):
        a = self.args
        # Generate an independent reference message without the implementation helper.
        (self.work/"message").write_bytes(f"TraceGraph custody receipt v1\n{a.receipt}\n".encode())
        def openssl(*flags):
            anchor.execute(self.work, "/usr/bin/openssl", *flags)
        openssl("genpkey", *options, "-out", "test.key")
        openssl("pkey", "-in", "test.key", "-pubout", "-outform", "DER", "-out", "spki.der")
        openssl("dgst", "-sha256", "-sign", "test.key", "-out", "test.sig", "message")
        a.pin = proof.digest(a.public)
        self.assertTrue(anchor.run(a))

    def test_rsa_verifier_and_every_pin(self):
        self.vector("-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048")
        for name in ("pin", "signer", "receipt"):
            edited = vars(self.args).copy()
            edited[name] = "0"*64
            with self.assertRaises(ValueError):
                anchor.run(Namespace(**edited))
        (self.args.package/"report.md").write_text("changed")
        with self.assertRaises(ValueError):
            anchor.run(self.args)

    def test_ec_verifier_and_signature_integrity(self):
        self.vector("-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256")
        self.args.signature.write_bytes(b"invalid")
        with self.assertRaises(subprocess.CalledProcessError):
            anchor.run(self.args)

    def test_reject_ambiguous_handle_and_embedded_signature(self):
        with self.assertRaises(ValueError):
            anchor.tpm_public(self.work, "untrusted.ctx")
        self.args.signature = self.args.package/"inside"
        with self.assertRaises(ValueError):
            anchor.run(self.args)


if __name__ == "__main__":
    unittest.main()
