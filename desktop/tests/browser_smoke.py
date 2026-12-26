"""Run from desktop after npm run build. Needs Python Playwright and Chromium.

Tests the shipped React bundle and actual engine via stdin/stdout. Replaces only
the native window bridge and dialogs. Use TRACEGRAPH_CHROMIUM for a local browser
and TRACEGRAPH_ENGINE to exercise a packaged sidecar instead of Python source.
TRACEGRAPH_PYTHON may name a separate interpreter for a source checkout.
TRACEGRAPH_PREVIEW optionally saves screenshots of the synthetic demo and local test fixtures.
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

    tape = None

    def invoke(command, method, params):
        nonlocal tape
        assert command == "dispatch" and "path" not in params and "sources" not in params
        if method == "save_replay":
            tape = params["model"]
            assert {"run", "frames", "version"} == set(tape)
            assert all(len(f) == 9 and all(isinstance(v, (float, int)) for v in f) for f in tape["frames"])
            assert "summary.pdf" not in json.dumps(tape)
            return {"ok": True}
        if method == "open_replay":
            assert tape and len(tape["frames"]) >= 2
            return {"model": tape}
        if method == "sign":
            params["path"] = str(directory)
        if method == "verify":
            params["path"] = str(next(directory.glob("TraceGraph-signed-*")))
        if method == "unwatch":
            return {"ok": True}
        if method in {"poll", "watch"}:
            params.pop("watch_id", None)
            params["path"] = str(PROJECT / "fixtures" / source / "events.jsonl")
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
        if method == "poll":
            response["result"]["watch_id"] = 42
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
    action("orbit")
    expect(page.locator(".orb")).to_have_count(10)
    expect(page.locator(".machine")).to_have_count(3)
    preview("orbit")
    action("studio")
    expect(page.locator(".observation")).to_have_count(11)
    preview("ledger")
    action("timeline-focus")
    expect(page.locator(".observation")).to_have_count(1)
    action("studio-scenario")
    action("trial-strict")
    action("trial")
    expect(page.get_by_test_id("trial").locator(".metrics strong").nth(1)).to_have_text("1")
    preview("scenario")
    action("studio-models")
    action("score")
    expect(page.locator(".studio .detection")).to_have_count(6, timeout=45000)
    action("model-transformer")
    expect(page.get_by_test_id("scores").locator(".lineItem").first).to_be_visible()
    preview("models")
    page.keyboard.press("Escape")
    action("rec")
    canvas = page.locator(".orbit")
    canvas.press("ArrowRight")
    expect(canvas).not_to_have_attribute("data-yaw", "-0.38")
    action("prev")
    action("pivot")
    expect(page.locator(".orbitFoot .percent")).to_have_text("145%")
    action("rec")
    action("save-orbit")
    expect(page.locator(".orbitHint")).to_contain_text("已保存")
    action("fit-orbit")
    expect(page.locator(".orbitFoot .percent")).to_have_text("100%")
    action("load-orbit")
    expect(page.locator(".orbitFoot .percent")).to_have_text("145%")
    action("reset-player")
    action("orbit")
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
    action("ask-wide")
    page.locator('[data-action="question"]').fill("2026-03-18 10:00-10:15 UTC")
    action("ask")
    page.locator(".response details summary").click()
    expect(page.locator(".response details button").first).to_be_visible()
    citation.click()
    action("theme")
    action("language")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    page.set_viewport_size(dict(width=1024, height=680))
    preview("english")
    assert page.locator(".player").evaluate("(node) => node.scrollWidth <= node.clientWidth + 2")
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
    page.keyboard.press("Escape")
    action("import")
    page.get_by_placeholder("Case-001").fill("ProtectedCase")
    action("encrypted")

    def login(username, repeat=False):
        page.locator('[data-action="user"]').fill(username)
        page.locator('[data-action="password"]').fill(password)
        if repeat:
            page.locator('[data-action="repeat"]').fill(password)

    login("owner", True)
    page.locator("dialog .primary").click()
    expect(page.locator('[data-action="lock"]')).to_be_visible(timeout=15000)
    action("cases")
    action("manage-access")
    page.locator(".manager summary").click()
    login("reviewer", True)
    action("grant")
    expect(page.locator(".manager .listBox").first).to_contain_text("reviewer", timeout=15000)
    page.locator(".manager summary").click()
    page.locator('[data-action="note-text"]').fill("Review at next handoff")
    action("note")
    expect(page.locator(".caseNote")).to_contain_text("Review at next handoff")
    preview("notes")
    page.keyboard.press("Escape")
    action("lock")
    expect(page.locator(".node")).to_have_count(0)
    expect(page.locator(".workspace")).not_to_contain_text("Review at next handoff")
    login("reviewer")
    action("unlock")
    expect(nodes).to_have_count(1, timeout=15000)
    expect(page.locator('[data-action="export"]')).to_be_disabled()
    expect(page.locator('[data-action="privacy"]')).to_have_count(0)
    action("lock")
    login("owner")
    action("unlock")
    expect(nodes).to_have_count(1, timeout=15000)
    action("import")
    page.locator("dialog select").first.select_option("ProtectedCase")
    source = "01_backward"
    action("follow")
    page.locator("dialog .primary").click()
    expect(page.get_by_test_id("live")).to_be_visible(timeout=15000)
    action("live-open")
    expect(page.locator(".event")).to_have_count(6)
    action("studio")
    action("studio-proof")
    page.locator('[data-action="sign-key"]').fill(password)
    page.locator('[data-action="sign-repeat"]').fill(password)
    action("sign")
    expect(page.get_by_test_id("proof")).to_contain_text("Report signed", timeout=15000)
    fingerprint = page.get_by_test_id("proof").locator("code").first.inner_text()
    page.locator('[data-action="fingerprint"]').fill(fingerprint)
    action("verify")
    expect(page.get_by_test_id("proof")).to_contain_text("Signature and fingerprint verified")
    page.keyboard.press("Escape")
    action("import")
    page.locator("dialog select").first.select_option("ProtectedCase")
    action("follow")
    action("background")
    page.locator("dialog .primary").click()
    expect(page.locator(".toast")).to_contain_text("Monitor started")
    action("cases")
    action("manage-jobs")
    expect(page.get_by_test_id("job")).to_contain_text("Running")
    action("job-toggle")
    expect(page.get_by_test_id("job")).to_contain_text("Paused")
    action("job-stop")
    expect(page.get_by_test_id("job")).to_have_count(0)
    page.keyboard.press("Escape")
    source = "01_backward"
    action("import")
    page.get_by_placeholder("Case-001").fill("FieldMap")
    page.locator("dialog select").nth(1).select_option("plugin")
    page.locator('[data-action="mapping"]').fill(json.dumps({
        "name": "fixture", "time_format": "us",
        "fields": {"time": "t", "action": "op", "host": "host", "id": "id",
                   "principal": "actor", "resource": "object", "scope": "host"},
    }))
    page.locator("dialog .primary").click()
    expect(page.locator(".caseButton")).to_contain_text("FieldMap")
    expect(page.locator(".event")).to_have_count(5)
    action("studio")
    expect(page.locator(".observation")).to_have_count(5)
    expect(page.locator(".ledger")).not_to_contain_text("H1")
    page.keyboard.press("Escape")
    action("cases")
    action("manage-access")
    login("custodian", True)
    page.locator('[data-action="confirm"]').fill("FieldMap")
    action("protect")
    expect(page.locator('[data-action="unlock"]')).to_be_visible(timeout=15000)
    login("custodian")
    action("unlock")
    expect(page.locator(".event")).to_have_count(5, timeout=15000)
    page.set_viewport_size(dict(width=1024, height=680))
    action("orbit")
    assert page.evaluate("""() => ['header', 'nav', '.graph .sectionTitle', '.orbitFoot']
        .every(q => { const n = document.querySelector(q); return n.scrollWidth <= n.clientWidth + 2 })""")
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
