"""Opt-in publisher build on a trusted, provisioned workstation. Never uploads a release."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
RELEASE = DESKTOP / "src-tauri" / "target" / "release"


def need(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit("Missing " + name)
    return value


def require(tool):
    path = shutil.which(tool)
    if not path:
        raise SystemExit("Missing " + tool)
    return path


def configure(platform):
    if platform == "darwin":
        if not need("APPLE_SIGNING_IDENTITY").startswith("Developer ID Application:"):
            raise SystemExit("Expected a Developer ID Application identity")
        if os.environ.get("APPLE_API_KEY"):
            need("APPLE_API_ISSUER")
            if not Path(need("APPLE_API_KEY_PATH")).is_file():
                raise SystemExit("Missing Apple API key file")
        else:
            for key in ("APPLE_ID", "APPLE_PASSWORD", "APPLE_TEAM_ID"):
                need(key)
        for tool in ("codesign", "spctl", "xcrun"):
            require(tool)
        return "dmg", {}, None
    if platform == "win32":
        thumb = need("TRACEGRAPH_CERT_THUMBPRINT")
        url = need("TRACEGRAPH_TIMESTAMP_URL")
        if not re.fullmatch("[0-9a-fA-F]{40}", thumb) or urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
            raise SystemExit("Invalid Windows certificate reference or timestamp service")
        require("signtool")
        return "nsis", {"bundle": {"windows": {"certificateThumbprint": thumb,
                         "digestAlgorithm": "sha256", "timestampUrl": url}}}, None
    if platform == "linux":
        key = need("TRACEGRAPH_GPG_FINGERPRINT")
        if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", key):
            raise SystemExit("Expected a full local fingerprint")
        require("gpg")
        return "deb", {}, key
    raise SystemExit("Unsupported host")


def run(*args):
    subprocess.run(list(args), check=True, cwd=DESKTOP)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sign", action="store_true", required=True)
    parser.parse_args()
    target, config, key = configure(sys.platform)
    npm = require("npm")
    folder = RELEASE / "bundle" / target
    suffix = {"nsis": "exe", "dmg": "dmg", "deb": "deb"}[target]
    if any(folder.glob("*." + suffix)):
        raise SystemExit("Move prior installers out of the output folder first")
    with tempfile.TemporaryDirectory() as d:
        settings = Path(d) / "publisher.json"
        settings.write_text(json.dumps(config), encoding="utf-8")
        run(npm, "run", "tauri", "--", "build", "--ci", "--config", settings,
            "--bundles", target, "--", "--locked")
    artifacts = list(folder.glob("*." + suffix))
    if len(artifacts) != 1 or artifacts[0].is_symlink():
        raise SystemExit("Expected one fresh installer")
    package = artifacts[0]
    if target == "dmg":
        app = RELEASE / "bundle" / "macos" / "TraceGraph.app"
        run("codesign", "--verify", "--deep", "--strict", app)
        run("xcrun", "stapler", "validate", app)
        run("spctl", "--assess", "--type", "execute", app)
    elif target == "nsis":
        run("signtool", "verify", "/pa", "/all", package)
        run("signtool", "verify", "/pa", "/all", RELEASE / "tracegraph.exe")
    else:
        signature = package.with_suffix(".deb.asc")
        if signature.exists():
            raise SystemExit("Existing detached signature")
        run("gpg", "--local-user", key, "--armor", "--detach-sign", "--output", signature, package)
        run("gpg", "--verify", signature, package)
    print("Verified local build", package.name)


if __name__ == "__main__":
    main()
