"""Optional Playwright smoke test for the static reviewer. Uses two synthetic items only."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

from review_labels import VERSION, digest, read_sheet


def test_form(page, root):
    url = Path(__file__).with_name("review.html").resolve().as_uri()
    network, errors = [], []
    page.on("request", lambda r: network.append(r.url) if r.url.startswith(("http:", "https:")) else None)
    page.on("pageerror", lambda error: errors.append(str(error)))
    obs = dict(position="target", delta_us=0, uncertainty_us=0, op="read",
               host="alias", actor="demo", obj="obj")
    evidence = dict(limited=False, observations=[obs])
    items = [dict(token=str(i)*32, vote=None, reason="", evidence=evidence) for i in (1, 2)]
    tasks = {r["token"]: dict(digest=digest(r["evidence"]), event_id=str(i)) for i, r in enumerate(items)}
    sheet = root / "sample.json"
    sheet.write_text(json.dumps(dict(version=VERSION, reviewer="", items=items)), encoding="utf-8")

    def load(path):
        page.goto(url)
        page.locator("#file").set_input_files(path)
        page.locator("#workspace").wait_for(state="visible")

    def download(button, dest):
        with page.expect_download() as result:
            page.locator(button).click()
        result.value.save_as(dest)

    load(sheet)
    page.locator("#finish").click()
    assert "代号" in page.locator("#message").text_content()
    page.locator("#reviewer").fill("Test")
    page.locator("#finish").click()
    assert "未完成" in page.locator("#message").text_content()
    page.locator("#prev").click()
    page.locator("[data-vote=unknown]").click()
    page.locator("#reason").fill("仅有一条合成记录")
    page.set_viewport_size({"width": 375, "height": 825})
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    draft = root / "draft.json"
    download("#draft", draft)
    load(draft)
    assert "2 / 2" in page.locator("#counter").text_content()
    page.locator("[data-vote=normal]").click()
    page.locator("#reason").fill("测试标注")
    final = root / "complete.json"
    download("#finish", final)
    assert read_sheet(final, tasks) == ("test", {"0": "unknown", "1": "normal"})
    assert not errors and not network


if __name__ == "__main__":
    with sync_playwright() as pw, TemporaryDirectory() as tmp:
        browser = pw.chromium.launch(executable_path=os.getenv("TRACEGRAPH_CHROMIUM"))
        try:
            test_form(browser.new_page(), Path(tmp))
        finally:
            browser.close()
    print("PASS offline review, incomplete guard, mobile width, draft resume and evidence digests")
