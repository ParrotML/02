"""Optional end-to-end Chromium check. Uses only temporary offline storage."""

import os
import socket
import time
import threading
import tempfile

import uvicorn
from playwright.sync_api import sync_playwright

from app.main import create_app


def check():
    os.environ["APP_ENV"] = "development"
    with (
        tempfile.TemporaryDirectory() as data,
        socket.socket() as sock,
        sync_playwright() as playwright,
    ):
        sock.bind(("127.0.0.1", 0))
        app = create_app(data, online=False)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        task = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        task.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            browser = playwright.chromium.launch(
                executable_path=os.getenv("CHROMIUM_PATH")
            )
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto("http://127.0.0.1:" + str(sock.getsockname()[1]))
            page.wait_for_selector(".card")
            assert page.locator(".card").count() == 6
            for width, height in [(1350, 960), (390, 844)]:
                page.set_viewport_size({"width": width, "height": height})
                assert page.evaluate("document.body.scrollWidth<=innerWidth")
            page.locator(".card").first.click()
            page.click("#dismiss")
            page.click("#settings")
            page.fill("[name=margin_cap]", "88")
            page.check("[name=auto_trade_enabled]")
            page.click(".primary")
            page.wait_for_selector("dialog", state="hidden")
            page.click('nav a[href="#paper"]')
            page.click("[data-action=pause]")
            page.click("#settings")
            page.wait_for_selector("dialog[open] #config")
            assert page.input_value("[name=margin_cap]") == "88"
            assert not page.is_checked("[name=auto_trade_enabled]")
            page.on("dialog", lambda d: d.accept("RESET"))
            page.click("[data-action=reset]")
            page.wait_for_selector("dialog", state="hidden")
            assert (
                page.request.get(page.url.split("#")[0] + "api/snapshot").json()[
                    "wallet"
                ]["session"]
                == 2
            )
            page.click('nav a[href="#feeds"]')
            page.wait_for_selector("#feedMetrics b")
            assert not errors, errors
            browser.close()
        finally:
            server.should_exit = True
            task.join(timeout=5)
        assert not task.is_alive()


if __name__ == "__main__":
    check()
