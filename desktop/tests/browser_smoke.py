"""Run from desktop after npm run build. Needs Python Playwright and Chromium.

Tests the shipped React bundle and actual engine via stdin/stdout. Replaces only
the native window bridge and dialogs. Use TRACEGRAPH_CHROMIUM for a local browser
and TRACEGRAPH_ENGINE to exercise a packaged sidecar instead of Python source.
"""
from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

PROJECT = Path(__file__).resolve().parents[2]
DIST = PROJECT / "desktop" / "dist"
ORIGIN = "https://tracegraph.test/"


def check(page, directory: Path, engine):
    seq = itertools.count(1)
    errors = []

    def invoke(command, method, params):
        assert command == "dispatch" and "path" not in params and "sources" not in params
        if method == "import":
            params["path"] = str(PROJECT / "fixtures" / "01_backward" / "events.jsonl")
        if method == "export":
            params["path"] = str(directory)
        frame = dict(protocol=1, request_id=next(seq), method=method, params=params)
        engine.stdin.write(json.dumps(frame) + "\n")
        engine.stdin.flush()
        response = json.loads(engine.stdout.readline())
        assert response["request_id"] == frame["request_id"] and response["protocol"] == 1
        assert "error" not in response, (method, response.get("error"))
        return response["result"]

    def serve(route):
        url = route.request.url
        path = (DIST / (url.removeprefix(ORIGIN) or "index.html")).resolve()
        if url.startswith(ORIGIN) and path.is_relative_to(DIST) and path.is_file():
            route.fulfill(path=path)
        else:
            errors.append("Unexpected resource request")
            route.abort()

    page.on("pageerror", lambda e: errors.append(str(e)))
    page.expose_function("testInvoke", invoke)
    page.add_init_script("""window.__TAURI_INTERNALS__ = {
      invoke: (cmd, {method, params}) => window.testInvoke(cmd, method, params)
    }""")
    page.route("**/*", serve)
    page.goto(ORIGIN)

    def action(name):
        page.locator(f'[data-action="{name}"]').click()

    nodes = page.locator(".node")
    expect(nodes).to_have_count(10)
    expect(page.locator(".verified")).to_be_visible()
    for width, height in [(1024, 680), (2200, 900), (1440, 920)]:
        page.set_viewport_size(dict(width=width, height=height))
        page.wait_for_function("""() => {
          const box = document.querySelector('.canvas').getBoundingClientRect()
          return [...document.querySelectorAll('.node')].every(n => {
            const b = n.getBoundingClientRect()
            return b.top >= box.top && b.left >= box.left && b.bottom <= box.bottom && b.right <= box.right
          })
        }""")
    action("theme")
    action("language")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    action("strict")
    expect(nodes).to_have_count(1)
    action("strict")
    expect(nodes).to_have_count(10)
    action("forward")
    expect(nodes).to_have_count(1)
    action("backward")
    expect(nodes).to_have_count(10)
    action("toggle-raw")
    expect(page.locator(".raw")).to_contain_text("summary.pdf")
    nodes.first.click()
    expect(page.locator(".raw")).to_have_count(0)
    action("from-impact")
    page.locator("input[type=text]").fill("inventory")
    expect(page.locator(".event")).to_have_count(1)
    page.locator(".event").dblclick()
    action("limits")
    page.locator("input[type=number]").first.fill("1")
    page.locator("dialog .primary").click()
    expect(page.locator(".truncated")).to_be_visible()

    page.locator(".truncated").click()
    page.locator("input[type=number]").first.fill("7")
    expect(page.locator("dialog .primary")).to_have_text("Continue trace")
    page.locator("dialog .primary").click()
    expect(page.locator(".truncated")).to_have_count(0)
    action("rerun")
    expect(page.locator(".toast")).to_contain_text("result digest matches")
    action("import")
    page.locator("dialog input").fill("SyntheticCase")
    page.locator("dialog .primary").click()
    expect(nodes).to_have_count(3)
    expect(page.locator(".caseButton")).to_contain_text("SyntheticCase")
    expect(page.locator(".verified")).to_be_visible()
    expect(page.locator(".event").first).to_have_attribute("data-event", "E-001")
    expect(page.locator(".workspace")).not_to_contain_text("H1")
    expect(page.locator('[data-action="toggle-raw"]')).to_be_disabled()
    action("privacy")
    expect(page.locator(".workspace")).to_contain_text("H1")
    action("toggle-raw")
    expect(page.locator(".raw")).to_contain_text("H1")
    action("privacy")
    expect(page.locator(".workspace")).not_to_contain_text("H1")
    expect(page.locator(".raw")).to_have_count(0)
    run = page.locator("footer [title]").last.get_attribute("title")
    action("export")
    page.locator("dialog .primary").click()
    expect(page.locator(".toast")).to_contain_text("Redacted report exported")
    report = directory / ("TraceGraph-" + run[:12])
    assert (report / "report.md").is_file()
    assert json.loads((report / "query.json").read_text("utf-8"))["run_id"] == run
    page.reload()
    expect(page.locator("footer [title]").last).to_have_attribute("title", run)
    expect(page.locator(".verified")).to_be_visible()
    action("cases")
    page.locator(".caseItems button").filter(has_text="Demo-01").click()
    expect(nodes).to_have_count(10)
    assert not errors, errors


if __name__ == "__main__":
    with TemporaryDirectory() as temp, sync_playwright() as playwright:
        binary = os.getenv("TRACEGRAPH_ENGINE")
        cmd = [binary] if binary else [sys.executable, "-m", "tracegraph"]
        with subprocess.Popen(
            [*cmd, "ipc", "--root", str(Path(temp) / "cases")], cwd=PROJECT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
        ) as process:
            browser = playwright.chromium.launch(executable_path=os.getenv("TRACEGRAPH_CHROMIUM"))
            try:
                check(browser.new_page(), Path(temp), process)
            finally:
                browser.close()
                process.stdin.close()
                process.wait(timeout=15)
            assert process.returncode == 0
    print("Browser and local engine smoke test passed.")
