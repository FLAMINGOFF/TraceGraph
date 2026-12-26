"""Run with Python 3.11+ and PyNaCl. This tool needs no case, private key, GUI or database."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph.proof import verify  # noqa: E402

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--fingerprint", required=True, help="independently obtained SHA-256 of public key")
    parser.add_argument("--evidence", type=Path, action="append", default=[])
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.directory, args.fingerprint, args.evidence)))
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
