"""ブラウザ版の結合テスト。playwright と Chrome を使用し、実際の音声機器を開かない。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from sound_dairy.demo import demo_factories
from sound_dairy.engine import Engine
from sound_dairy.settings import Settings
from sound_dairy.web import WebApp, WebServer


def check(page, server):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.goto(server.url)
    def get(key):
        return page.locator("#" + key)

    expect(get("live-start")).to_be_enabled()
    for width in (375, 768, 1280):
        page.set_viewport_size({"width": width, "height": 820})
        assert page.evaluate("document.body.scrollWidth <= innerWidth"), width
    page.locator('[data-tab="models"]').click()
    expect(page.locator("#models-body tr")).to_have_count(6)
    page.locator('[data-tab="live"]').click()
    get("live-name").fill("会議テスト")
    get("dir-mic").select_option("ja-en")
    get("dir-pc").select_option("en-ja")
    get("live-start").click()
    expect(get("live-stop")).to_be_enabled()
    expect(page.locator("#live-transcript .translated")).to_have_count(2, timeout=9000)
    expect(page.locator("#live-transcript .tr").first).to_contain_text("meeting")
    if Path("build/qa").is_dir():
        page.screenshot(path="build/qa/live.png")
    get("mute-mic").click()
    expect(get("mute-mic")).to_have_attribute("aria-pressed", "true")
    get("live-pause").click()
    expect(get("live-pause")).to_have_text("再開")
    page.reload()
    expect(get("live-pause")).to_have_text("再開")
    expect(get("live-name")).to_have_value("会議テスト")
    expect(get("mute-mic")).to_have_attribute("aria-pressed", "true")
    expect(get("dir-pc")).to_have_value("en-ja")
    expect(page.locator("#live-transcript .translated")).to_have_count(2)
    get("caption-size").select_option("xl")
    get("caption-view").select_option("translation")
    expect(page.locator("#live-transcript .text").first).to_be_hidden()
    get("caption-focus").click()
    expect(get("tabs")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(get("tabs")).to_be_visible()
    get("live-pause").click()
    expect(get("live-pause")).to_have_text("一時停止")
    get("live-stop").click()
    expect(get("live-msg")).to_contain_text("保存しました")
    page.locator('[data-tab="history"]').click()
    expect(get("history-list")).to_contain_text("会議テスト")
    assert not errors, errors


def main():
    with TemporaryDirectory() as root, sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        settings = Settings(records_dir=root)
        app = WebApp(lambda emit: Engine(settings, root=Path(root), emit=emit, **demo_factories()), demo=True)
        server = WebServer(app, port=0)
        server.start()
        try:
            check(browser.new_page(), server)
        finally:
            browser.close()
            server.stop()
            app.close()
    print("ライブ字幕・再開・保存・履歴 OK")


if __name__ == "__main__":
    main()
