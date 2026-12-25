#!/usr/bin/env python3
"""Read-only local Git identity guard for Python 3.11+.

Use only with FLAMINGOFF/TraceGraph. Set FLAMINGOFF_COMMIT_EMAIL to one
verified account-associated commit email. The original GitHub-created root is pinned by ID. Run from the repository:
  python3 tools/check_identity.py preflight [--message-file FILE]
  python3 tools/check_identity.py history

Exit 0 means local checks passed. This cannot verify account ownership, GitHub
attribution or later edits/overrides. Recheck the final HEAD before publishing.
History covers all parents of HEAD, not other refs. The guard checks structured
attribution markers, not free prose. Messages must be UTF-8. Oversized inputs
(>16 MiB per raw commit or message) fail closed. No Git config is written.
"""
import argparse
import os
import re
import subprocess
import sys
import unicodedata
from contextlib import contextmanager
from pathlib import Path

NAME = b"FLAMINGOFF"
# GitHub maps this exact historical README/LICENSE commit to FLAMINGOFF.
# No exemption for new commits made through GitHub's web interface.
ROOT_OID = b"430ee52f94e4a65020ae8ca9aa9a0f9cfa435b0e"
LIMIT = 16 * 1024 * 1024
OID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})")
CREDIT = re.compile(
    r"(?<!\w)(?:co[\s_-]*(?:authors?|authored|written|developed|committed)"
    r"(?:[\s_-]*by)?|(?:authored|pair[\s_-]*programmed|contributed)[\s_-]*by)"
    r"\s*[:=]", re.IGNORECASE,
)


class Rejected(Exception):
    """Only fixed, non-sensitive messages are allowed here."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Rejected("Invalid arguments. Use --help.")


def required_email():
    value = os.environ.get("FLAMINGOFF_COMMIT_EMAIL", "")
    if (not re.fullmatch(r"[^@<>\s,;]+@[^@<>\s,;]+", value)
            or not value.isprintable()):
        raise Rejected("Set one personally verified FLAMINGOFF_COMMIT_EMAIL.")
    return value.encode("utf-8")


def check_ident(raw, email):
    prefix = NAME + b" <" + email + b"> "
    if not raw.startswith(prefix) or not re.fullmatch(rb"[0-9]+ [+-][0-9]{4}", raw[len(prefix):]):
        raise Rejected("Author or committer identity mismatch or malformed identity.")


def check_message(raw):
    if len(raw) > LIMIT or b"\x00" in raw:
        raise Rejected("Invalid or oversized message.")
    text = unicodedata.normalize("NFKC", raw.decode("utf-8"))
    # Normalize common typographic dashes and invisible formatting marks.
    text = re.sub(r"[‐‑‒–—−]", "-", text)
    text = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", text)
    if CREDIT.search(text):
        raise Rejected("Additional authorship marker found.")


def check_commit(raw, email, oid):
    header, separator, body = raw.partition(b"\n\n")
    if not separator or b"\x00" in header:
        raise Rejected("Malformed commit.")
    lines = header.split(b"\n")
    parents = [line[7:] for line in lines if line.startswith(b"parent ")]
    if oid == ROOT_OID:
        if parents or body.strip() != b"Initial commit":
            raise Rejected("The pinned historical root is inconsistent.")
    elif not parents or any(not OID.fullmatch(parent) for parent in parents):
        raise Rejected("Unexpected root or malformed parent.")
    for field in (b"author ", b"committer "):
        matches = [line[len(field):] for line in lines if line.startswith(field)]
        if len(matches) != 1:
            raise Rejected("Missing or duplicate identity header.")
        if oid != ROOT_OID:
            check_ident(matches[0], email)
    check_message(body)


def git_env():
    env = os.environ.copy()
    env.pop("GIT_SHALLOW_FILE", None)
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE=os.devnull,
               GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    return env


def git_args(*args):
    return ["git", "--no-pager", "-c", "core.commitGraph=false", *args]


def capture(*args):
    result = subprocess.run(git_args(*args), env=git_env(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
    return result.stdout.removesuffix(b"\n").removesuffix(b"\r")


def preflight(email, message_file):
    if capture("rev-parse", "--is-inside-work-tree") != b"true":
        raise Rejected("Run preflight inside a Git working tree.")
    for key in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        check_ident(capture("var", key), email)
    if message_file is not None:
        with message_file.open("rb") as source:
            check_message(source.read(LIMIT + 1))


@contextmanager
def git_stream(*args, writable=False):
    with subprocess.Popen(git_args(*args), env=git_env(), stderr=subprocess.DEVNULL,
                          stdin=subprocess.PIPE if writable else subprocess.DEVNULL,
                          stdout=subprocess.PIPE) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()


def history(email):
    if capture("rev-parse", "--is-shallow-repository") != b"false":
        raise Rejected("A complete, non-shallow repository is required.")
    count = 0
    baselines = 0
    # Use raw objects. Neither mailmap nor log formatting can rewrite identities.
    with git_stream("rev-list", "HEAD") as revs, git_stream("cat-file", "--batch", writable=True) as objects:
        for line in revs.stdout:
            oid = line.removesuffix(b"\n")
            if not OID.fullmatch(oid):
                raise Rejected("Invalid revision list.")
            objects.stdin.write(oid + b"\n")
            objects.stdin.flush()
            fields = objects.stdout.readline(128).split()
            if len(fields) != 3 or fields[:2] != [oid, b"commit"] or not fields[2].isdigit():
                raise Rejected("Missing or invalid commit object.")
            size = int(fields[2])
            if not 0 < size <= LIMIT:
                raise Rejected("Invalid or oversized commit object.")
            raw = objects.stdout.read(size)
            if len(raw) != size or objects.stdout.read(1) != b"\n":
                raise Rejected("Incomplete commit object.")
            check_commit(raw, email, oid)
            baselines += int(oid == ROOT_OID)
            count += 1
        objects.stdin.close()
        if revs.wait() or objects.wait() or not count:
            raise Rejected("Empty HEAD or incomplete Git history.")
    if baselines != 1:
        raise Rejected("Missing or repeated FLAMINGOFF/TraceGraph root.")
    return count


def main(argv=None):
    parser = Parser(description="Check local FLAMINGOFF metadata only. GitHub association is not verified.")
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("preflight").add_argument("--message-file", type=Path)
    commands.add_parser("history")
    try:
        args = parser.parse_args(argv)
        email = required_email()
        if args.mode == "preflight":
            preflight(email, args.message_file)
            status = "identities and message" if args.message_file else "identities only"
        else:
            status = f"{history(email)} reachable commits"
        print(f"PASS: {status}. Local check only. GitHub association not verified.")
        return 0
    except Rejected as error:
        print(f"FAIL: {error}", file=sys.stderr)
    except (OSError, UnicodeError, subprocess.SubprocessError, ValueError):
        print("FAIL: Cannot read or validate local Git data or UTF-8 message.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
