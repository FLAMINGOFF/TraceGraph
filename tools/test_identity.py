"""Run with python3 -B tools/test_identity.py. No Git or repository required."""
from contextlib import redirect_stdout, redirect_stderr
from io import BytesIO, StringIO
from pathlib import Path
import os
import subprocess
import unittest
from unittest.mock import patch, MagicMock

import check_identity as guard

# Synthetic fixtures only. No real or suggested account address.
EMAIL = "fixture@example.invalid"
IDENT = b"FLAMINGOFF <" + EMAIL.encode() + b"> 1700000000 +1100"
OTHER = IDENT.replace(b"FLAMINGOFF", b"Other")
OID = b"a" * 40


def raw(author=IDENT, committer=IDENT, body=b"test message", extra=b""):
    return (b"tree " + OID + b"\nauthor " + author + b"\ncommitter " + committer
            + b"\n" + extra + b"\n" + body)


def mock_process(data, code=0):
    p = MagicMock()
    p.__enter__.return_value = p
    p.stdout = BytesIO(data)
    p.stdin = BytesIO()
    p.wait.return_value = code
    p.poll.return_value = code
    return p


class TestGuard(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, FLAMINGOFF_COMMIT_EMAIL=EMAIL))
        self.run_git = self.enterContext(patch.object(subprocess, "run"))
        self.popen = self.enterContext(patch.object(subprocess, "Popen"))
        self.values = {"--is-inside-work-tree": b"true", "--is-shallow-repository": b"false",
                       "GIT_AUTHOR_IDENT": IDENT, "GIT_COMMITTER_IDENT": IDENT}
        self.run_git.side_effect = lambda cmd, **kwargs: subprocess.CompletedProcess(
            cmd, 0, stdout=self.values[cmd[-1]] + b"\n")

    def check(self, success, *args):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            rc = guard.main(list(args))
        self.assertEqual(success, rc == 0, output.getvalue())
        self.assertNotIn("@", output.getvalue())
        self.assertNotIn("test message", output.getvalue())
        if success:
            self.assertIn("not verified", output.getvalue())

    def history(self, success, commits, rev_code=0, obj_code=0, truncate=False, baseline=True):
        oids = [f"{n+1:040x}".encode() for n in range(len(commits))]
        if baseline and commits:
            commits = [c.replace(b"tree " + OID + b"\n", b"tree " + OID + b"\nparent " + guard.ROOT_OID + b"\n", 1) for c in commits]
            oids.append(guard.ROOT_OID)
            commits.append(raw(author=OTHER, committer=OTHER, body=b"Initial commit\n"))
        batch = b"".join(oid + b" commit %d\n" % len(obj) + obj + b"\n"
                         for oid, obj in zip(oids, commits))
        self.popen.side_effect = [mock_process(b"".join(i + b"\n" for i in oids), rev_code),
                                  mock_process(batch[:-1] if truncate else batch, obj_code)]
        self.check(success, "history")

    def test_missing_or_multiple_emails(self):
        for value in ("", "bogus", EMAIL + " " + EMAIL, EMAIL + "," + EMAIL, EMAIL + "\n"):
            os.environ["FLAMINGOFF_COMMIT_EMAIL"] = value
            self.check(False, "preflight")
        self.run_git.assert_not_called()

    def test_preflight(self):
        self.check(True, "preflight")
        for key in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
            for invalid in (OTHER, IDENT.lower(), IDENT.replace(b"fixture", b"other"), IDENT + b"\nextra"):
                self.values[key] = invalid
                self.check(False, "preflight")
            self.values[key] = IDENT

    def test_message_file(self):
        for valid, data in [(True, "独立更新".encode()), (False, b"Co-authored-by: Someone"),
                            (False, b"\xff"), (False, b"foo\0bar")]:
            with patch.object(Path, "open", return_value=BytesIO(data)):
                self.check(valid, "preflight", "--message-file", "COMMIT_EDITMSG")

    def test_credit_variations(self):
        for tag in ["Co-authored-by:", "cO-AuThOrEd-bY :", "Co-Author:", "Co authored by=",
                    "Co‑Authored‑By：", "CoAuthoredBy:", "Co-developed-by:", "Pair-programmed-by:"]:
            self.history(False, [raw(body=("test message\n\n" + tag + " " + EMAIL).encode())])

    def test_raw_history(self):
        self.history(True, [raw(), raw(extra=b"gpgsig dummy\n author continuation\n")])
        self.assertEqual(self.popen.call_args_list[0].args[0][-2:], ["rev-list", "HEAD"])
        self.assertEqual(self.popen.call_args_list[1].args[0][-2:], ["cat-file", "--batch"])
        for call in self.popen.call_args_list:
            self.assertEqual(call.kwargs["env"]["GIT_NO_REPLACE_OBJECTS"], "1")
            self.assertEqual(call.kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
            self.assertEqual(call.kwargs["env"]["GIT_NO_LAZY_FETCH"], "1")

    def test_invalid_ancestor(self):
        for obj in (raw(OTHER), raw(committer=OTHER), raw(extra=b"author " + IDENT + b"\n"),
                    raw(author=IDENT.replace(b"fixture", b"wrong")), b"invalid"):
            self.history(False, [raw(), obj])

    def test_incomplete_history(self):
        self.history(False, [])
        self.history(False, [raw()], truncate=True)
        self.history(False, [raw()], rev_code=128)
        self.history(False, [raw()], obj_code=1)
        self.values["--is-shallow-repository"] = b"true"
        self.check(False, "history")

    def test_only_exact_existing_root(self):
        root = raw(author=OTHER, committer=OTHER, body=b"Initial commit\n")
        guard.check_commit(root, EMAIL.encode(), guard.ROOT_OID)
        for invalid, oid in [(root, OID), (raw(body=b"Initial commit"), OID),
                             (raw(extra=b"parent " + OID + b"\n", body=b"Initial commit"), guard.ROOT_OID),
                             (raw(body=b"Initial commit\nCo-authored-by: Other"), guard.ROOT_OID)]:
            with self.assertRaises(guard.Rejected):
                guard.check_commit(invalid, EMAIL.encode(), oid)

    def test_unrelated_or_missing_root(self):
        self.history(False, [raw(body=b"Initial commit")], baseline=False)
        self.history(False, [raw(extra=b"parent " + OID + b"\n")], baseline=False)

    def test_no_web_flow_exception_for_descendants(self):
        web = IDENT.replace(b"FLAMINGOFF", b"web-flow")
        self.history(False, [raw(committer=web, body=b"Initial commit")])
        self.history(False, [raw(author=web)])

    def test_errors_redacted(self):
        self.run_git.side_effect = subprocess.CalledProcessError(128, ["git", EMAIL])
        self.check(False, "preflight")
        self.check(False, "history")
        self.check(False, "history", EMAIL)


if __name__ == "__main__":
    unittest.main()
