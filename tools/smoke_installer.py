"""Validate our native installer on a fresh, disposable GitHub-hosted runner."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def install(folder: Path, tmp: Path) -> tuple[Path, Path, Path]:
    """Place the application in an otherwise empty, job-local location."""
    dest = tmp / 'TraceGraph'
    if dest.exists():
        raise RuntimeError("Refusing to use an existing destination")
    if sys.platform == "darwin":
        image, = folder.glob("*.dmg")
        mount = tmp / "image"
        subprocess.run(["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint",
                        str(mount), str(image)], check=True, timeout=90)
        try:
            bundle, = mount.glob("*.app")
            dest.mkdir()
            subprocess.run(["ditto", str(bundle), str(dest / bundle.name)], check=True)
        finally:
            subprocess.run(["hdiutil", "detach", str(mount)], check=True)
        binaries = dest / bundle.name / "Contents" / "MacOS"
        return binaries / "tracegraph", binaries / "tracegraph-engine", image
    if sys.platform == "win32":
        installer, = folder.glob("*.exe")
        subprocess.run([str(installer), "/S", "/D=" + str(dest)], check=True, timeout=120)
        return dest / "tracegraph.exe", dest / "tracegraph-engine.exe", installer
    if sys.platform == "linux":
        package, = folder.glob("*.deb")
        subprocess.run(["dpkg-deb", "-x", str(package), str(dest)], check=True)
        bins = dest / "usr" / "bin"
        return bins / "tracegraph", bins / "tracegraph-engine", package
    raise RuntimeError("Unexpected runner platform")


def launch(app: Path, root: Path, after=0):
    """A fresh query file requires renderer -> Rust -> engine -> local SQLite."""
    folder = root / "Demo-01" / "runs"
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith("PYTHON") and
           k not in ("VIRTUAL_ENV", "TRACEGRAPH_MODEL")}
    if sys.platform != "linux":
        # Run with bundled components only. Do not depend on setup-python.
        env["PATH"] = str(app.parent)
        if sys.platform == "win32":
            env["PATH"] += os.pathsep + os.path.join(os.environ["SystemRoot"],"System32")
    process = subprocess.Popen([str(app)], cwd=app.parent, env=env)
    try:
        finish = time.monotonic() + 90
        while time.monotonic() < finish:
            if process.poll() is not None:
                raise RuntimeError(f"Desktop exited early with {process.returncode}")
            for path in folder.glob("*.json"):
                if path.stat().st_mtime_ns > after:
                    data = path.read_bytes()
                    assert hashlib.sha256(data).hexdigest() == path.stem
                    record = json.loads(data)
                    assert record["case_id"] == "Demo-01"
                    assert record["query"]["max_hops"] == 7
                    assert record["query"]["direction"] == "backward"
                    time.sleep(1)
                    assert process.poll() is None
                    return path.stem, path.stat().st_mtime_ns, record
            time.sleep(0.5)
        raise RuntimeError("No fresh query from the native window")
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=20)


def main():
    if (os.getenv("TG_RUNNER_TYPE") != "github-hosted" or os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("GITHUB_REPOSITORY") != "FLAMINGOFF/TraceGraph"):
        raise SystemExit("This installation test is for the repository's disposable CI runners only.")
    tmp = Path(os.environ["RUNNER_TEMP"])
    data = (Path.home() / "Library" / "Application Support" if sys.platform == "darwin"
            else Path(os.environ.get("XDG_DATA_HOME", Path.home()/".local"/"share"))
            if sys.platform == "linux" else Path(os.environ["APPDATA"]))
    root = data / "dev.flamingoff.tracegraph" / "cases"
    if root.exists():
        raise RuntimeError("Expected a clean test runner")
    app, engine, package = install(Path(sys.argv[1]).resolve(strict=True), tmp)
    assert app.is_file() and engine.is_file()
    with package.open("rb") as source:
        print("Installer SHA-256", hashlib.file_digest(source, "sha256").hexdigest(), flush=True)
    first, mtime, evidence = launch(app, root)
    second, _, repeated = launch(app, root, mtime)
    assert first == second and evidence == repeated
    replay = subprocess.check_output([str(engine), "rerun", "--case", "Demo-01",
                                      "--root", str(root), "--run", first], timeout=90, cwd=tmp)
    result = json.loads(replay)
    assert result["run_id"] == first and result["snapshot_id"] == evidence["snapshot_id"]
    assert len(result["events"]) == 10 and len(result["links"]) == 9 and not result["truncated"]
    print("PASS native first launch, second launch, replay, 10 events and 9 links")


if __name__ == "__main__":
    main()
