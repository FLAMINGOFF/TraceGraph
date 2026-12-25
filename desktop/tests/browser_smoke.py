"""Run from desktop after npm run build. Needs Python Playwright and Chromium.

Tests the shipped React bundle and actual engine via stdin/stdout. Replaces only
the native window bridge and dialogs. Use TRACEGRAPH_CHROMIUM for a local browser
and TRACEGRAPH_ENGINE to exercise a packaged sidecar instead of Python source.
TRACEGRAPH_PYTHON may name a separate interpreter for a source checkout.
TRACEGRAPH_PREVIEW optionally saves screenshots from the synthetic demo only.
"""
from __future__ import annotations

import itertools
import json
import os
import secrets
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
    source = "01_backward"

    def preview(label):
        folder = os.getenv("TRACEGRAPH_PREVIEW")
        if folder:
            path = Path(folder)
            path.mkdir(exist_ok=True, parents=True)
            page.screenshot(path=path / (label + ".png"), animations="disabled")

    def invoke(command, method, params):
        assert command == "dispatch" and "path" not in params and "sources" not in params
        if method == "import":
            params["path"] = str(PROJECT / "fixtures" / source / "events.jsonl")
        if method == "restore":
            params["path"] = str(next(directory.glob("*.tgcase")))
        if method in {"export", "seal"}:
            params["path"] = str(directory)
        frame = dict(protocol=1, request_id=next(seq), method=method, params=params)
        engine.stdin.write(json.dumps(frame) + "\n")
        engine.stdin.flush()
        response = json.loads(engine.stdout.readline())
        assert response["request_id"] == frame["request_id"] and response["protocol"] == 1
        if "error" in response:
            print(method, response["error"], flush=True)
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
      invoke: (cmd, {method, params}) => window.testInvoke(cmd, method, JSON.parse(JSON.stringify(params)))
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
        preview(f"demo-{width}")
    action("play")
    expect(page.locator(".node.faded").first).to_be_visible()
    action("next")
    action("reset-player")
    expect(page.locator(".node.faded")).to_have_count(0)
    action("group-view")
    page.locator('[data-action="group"]').first.click()
    page.locator('[data-action="pick-group"]').first.click()
    expect(nodes).to_have_count(10)
    action("path")
    expect(page.locator('[data-action="path"]')).to_have_attribute("aria-pressed", "true")
    action("prev")
    expect(page.locator('[data-action="path"]')).to_have_attribute("aria-pressed", "false")
    action("reset-player")
    action("tab-analysis")
    expect(page.locator(".detection").first).to_be_visible()
    action("scan")
    expect(page.locator('[data-action="scan"]')).to_have_text("返回当前图")
    action("analysis-paths")
    path = page.locator('[data-action="choose-path"]').first
    path.click()
    expect(path).to_have_attribute("aria-pressed", "true")
    preview("path")
    path.click()
    action("analysis-priority")
    expect(page.locator(".ranked")).to_have_count(10)
    action("analysis-settings")
    action("gnn")
    action("example-rule")
    page.locator('[data-action="anchors"]').fill("1000000, 1000100")
    action("apply-analysis")
    expect(page.locator(".calibration")).to_contain_text("100 μs")
    action("apply-clock")
    expect(page.locator(".clock input").first).to_have_value("100")
    page.keyboard.press("Escape")
    action("analysis-priority")
    expect(page.locator(".ranked").first).to_contain_text("GNN")
    action("tab-ask")
    action("question-1")
    action("ask")
    citation = page.locator('[data-action="citation"]').first
    expect(citation).to_be_visible()
    preview("assistant")
    citation.click()
    action("theme")
    action("language")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    page.set_viewport_size(dict(width=1024, height=680))
    preview("english")
    page.set_viewport_size(dict(width=1440, height=920))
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
    page.get_by_placeholder("Case-001").fill("SyntheticCase")
    page.locator("dialog .primary").click()
    expect(nodes).to_have_count(3)
    expect(page.locator(".caseButton")).to_contain_text("SyntheticCase")
    expect(page.locator(".verified")).to_be_visible()
    expect(page.locator(".event").first).to_have_attribute("data-event", "E-001")
    expect(page.locator(".workspace")).not_to_contain_text("H1")
    expect(page.locator('[data-action="toggle-raw"]')).to_be_disabled()
    action("tab-ask")
    expect(page.locator('.dockPane:visible input[type="checkbox"]')).to_be_disabled()
    action("tab-evidence")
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
    action("tab-analysis")
    action("analysis-paths")
    path.click()
    run = page.locator("footer [title]").last.get_attribute("title")
    action("export")
    action("only-path")
    action("minimal")
    for fmt in ("html", "pdf", "docx"):
        action("format-" + fmt)
    page.locator("dialog .primary").click()
    expect(page.locator(".toast")).to_contain_text("Redacted report exported")
    report = directory / ("TraceGraph-" + run[:12])
    query = json.loads((report / "query.json").read_text("utf-8"))
    assert query["scope"] == "selection" and query["privacy"] == "minimal"
    evidence = json.loads((report / "evidence.json").read_text("utf-8"))
    assert 1 < len(evidence) < 10 and all("t_us" not in e for e in evidence)
    for fmt in ("html", "pdf", "docx"):
        assert (report / ("report." + fmt)).is_file()
    action("cases")
    action("manage-secure")
    expect(page.locator('[data-action="storage-remove"]')).to_be_disabled()
    expect(page.locator('[data-action="storage-seal"]')).to_be_disabled()
    expect(page.locator('[data-action="storage-restore"]')).to_have_attribute("aria-pressed", "true")
    action("manage-history")
    page.locator('[data-action="history-run"]').first.click()
    expect(page.locator(".toast")).to_contain_text("Historical run verified")

    action("import")
    page.get_by_placeholder("Case-001").fill("Example")
    page.locator("dialog .primary").click()
    expect(page.locator(".caseButton")).to_contain_text("Example")
    action("tab-compare")
    page.locator('[data-action="other-case"]').select_option("SyntheticCase")
    action("compare")
    expect(page.locator('[data-action="open-other"]').first).to_be_visible()
    page.locator('[data-action="open-other"]').first.click()
    expect(page.locator(".caseButton")).to_contain_text("SyntheticCase")
    expect(page.locator(".workspace")).not_to_contain_text("H1")
    source = "11_other_host"
    action("import")
    page.locator("dialog select").first.select_option("Example")
    page.locator("dialog .primary").click()
    expect(nodes).to_have_count(1)
    action("cases")
    action("manage-history")
    action("diff")
    expect(page.locator(".diff .metrics strong").first).to_have_text("1")
    action("manage-audit")
    expect(page.locator(".auditList")).to_be_visible()
    action("attest")
    expect(page.get_by_test_id("attested")).to_contain_text("2 snapshots")
    page.locator(".manager summary").click()
    page.locator('[data-action="custodian"]').fill("ReviewDesk")
    action("transfer")
    expect(page.locator(".auditList")).to_contain_text("ReviewDesk")
    action("manage-secure")
    password = secrets.token_hex(12)
    for field in page.locator('dialog input[type="password"]').all():
        field.fill(password)
    action("managed")
    expect(page.locator(".toast")).to_contain_text("Encrypted archive saved.", timeout=15000)
    action("cases")
    action("manage-secure")
    action("storage-remove")
    page.locator("dialog input").fill("Wrong")
    expect(page.locator('[data-action="managed"]')).to_be_disabled()
    page.locator("dialog input").fill("Example")
    action("managed")
    expect(page.locator(".toast")).to_contain_text("Managed copies deleted.")
    action("cases")
    action("manage-secure")
    action("storage-restore")
    page.locator("dialog input").first.fill("Example")
    page.locator('dialog input[type="password"]').fill(password)
    action("managed")
    expect(page.locator(".toast")).to_contain_text("Case restored.", timeout=15000)
    expect(page.locator(".caseButton")).to_contain_text("Example")
    action("cases")
    action("manage-history")
    page.locator(".snapRow .lineItem:enabled").click()
    expect(nodes).to_have_count(3)
    expect(page.locator(".caseButton")).to_contain_text("History")
    action("cases")
    action("manage-secure")
    expect(page.locator('[data-action="storage-remove"]')).to_be_disabled()
    assert not errors, errors


if __name__ == "__main__":
    with TemporaryDirectory() as temp, sync_playwright() as playwright:
        binary = os.getenv("TRACEGRAPH_ENGINE")
        cmd = [binary] if binary else [os.getenv("TRACEGRAPH_PYTHON", sys.executable), "-m", "tracegraph"]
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
