"""Produce a deterministic standard-library ZIP application from a source checkout."""
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def build(dest):
    files={p.relative_to(ROOT).as_posix():p.read_bytes() for p in (ROOT/"tracegraph").glob("*.py")}
    files["LICENSE"]=(ROOT/"LICENSE").read_bytes()
    files["__main__.py"]=b"from tracegraph.__main__ import main\nraise SystemExit(main())\n"
    # Stored entries avoid depending on compressor versions or timestamps.
    with zipfile.ZipFile(dest,"w") as out:
        for name,data in sorted(files.items()):
            entry=zipfile.ZipInfo(name,date_time=(1980,1,1,0,0,0))
            entry.create_system=3
            entry.external_attr=0o100644 << 16
            out.writestr(entry,data.replace(b"\r\n",b"\n"))


if __name__=="__main__":
    path=ROOT/"build"/"TraceGraph-CLI.pyz"
    path.parent.mkdir(exist_ok=True)
    build(path)
    print(path.name)
