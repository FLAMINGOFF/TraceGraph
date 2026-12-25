"""Build a dependency-free, portable command-line archive (Python 3.11+)."""
from pathlib import Path
import shutil
import tempfile
import zipapp

ROOT = Path(__file__).resolve().parents[1]


def main():
    dest = ROOT / 'build' / 'TraceGraph-CLI.pyz'
    dest.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp) / "tracegraph"
        package.mkdir()
        for source in (ROOT / "tracegraph").glob("*.py"):
            shutil.copyfile(source, package / source.name)
        shutil.copyfile(ROOT / "LICENSE", Path(tmp) / "LICENSE")
        (Path(tmp) / "__main__.py").write_text(
            "from tracegraph.__main__ import main\nraise SystemExit(main())\n", encoding="utf-8")
        zipapp.create_archive(tmp, dest, compressed=True)
    print(dest.name)


if __name__ == "__main__":
    main()
