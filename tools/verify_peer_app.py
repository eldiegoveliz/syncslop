#!/usr/bin/env python3
"""Run installed, offline-capable two-device app proofs on the actual host OS."""
import argparse
import json
import os
from pathlib import Path
import sys
import unittest


def verify_browser(test_peer_app, executable):
    """Drive the shipped dashboard JS, cookies and pairing forms in Chromium."""
    from playwright.sync_api import sync_playwright
    fixture = test_peer_app.AppFixture()
    fixture.setUp()
    errors = []
    try:
        left, right = fixture.device("browser-left"), fixture.device("browser-right")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(executable) if executable else None,
                                                 args=["--no-sandbox"])
            try:
                pages = []
                for device in (left, right):
                    page = browser.new_page(viewport={"width": 1100, "height": 850})
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    status, ticket, _ = device.request("POST", "/api/ticket", {}, direct=True)
                    assert status == 200
                    page.goto(ticket["url"])
                    page.wait_for_function("() => location.hash === '' && document.querySelector('#device-name').textContent.startsWith('browser-')")
                    page.locator('[data-page="setup"]').click()
                    pages.append(page)
                first, second = pages
                first.locator("#create-pairing").click()
                first.wait_for_function("() => document.querySelector('#invite-code').value.startsWith('syncslop1:')")
                invitation = first.locator("#invite-code").input_value()
                second.get_by_text("Join a device", exact=True).click()
                second.locator('#join-pairing textarea[name="code"]').fill(invitation)
                second.locator("#join-pairing button").click()
                second.wait_for_function("() => document.querySelector('#reply-code').value.startsWith('syncslop1:')")
                first.locator('#confirm-pairing textarea[name="code"]').fill(second.locator("#reply-code").input_value())
                first.locator("#confirm-pairing button").click()
                test_peer_app.eventually(lambda: bool(left.status()["peers"]), description="browser pairing completion")
                (left.files / "browser-watched.txt").write_bytes(b"real dashboard paired bytes")
                fixture.wait_bytes(right, "browser-watched.txt", b"real dashboard paired bytes")
                second.locator('[data-page="folders"]').click()
                second.locator("#folders").get_by_role("button", name="Pause", exact=True).click()
                second.locator("#folders").get_by_role("button", name="Resume", exact=True).wait_for()
                (left.files / "browser-paused.txt").write_bytes(b"browser pause preserved bytes")
                test_peer_app.eventually(lambda: any(p["pending"] for p in left.status()["peers"].values()),
                                         description="browser paused pending bytes")
                assert not (right.files / "browser-paused.txt").exists()
                second.locator("#folders").get_by_role("button", name="Resume", exact=True).click()
                fixture.wait_bytes(right, "browser-paused.txt", b"browser pause preserved bytes")
                for page in pages:
                    page.set_viewport_size({"width": 390, "height": 844})
                    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1")
                assert not errors, "Dashboard JavaScript raised a page error"
            finally:
                browser.close()
        return {"dashboard_javascript": True, "browser_pairing": True,
                "native_watched_transfer": True, "browser_pause_resume": True, "mobile_overflow": False}
    finally:
        fixture.tearDown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--engine-source", type=Path, help="Only for an unmerged development source bundle")
    parser.add_argument("--native-windows", action="store_true", help="Require native Windows execution")
    parser.add_argument("--test", help="Run one named InstalledAppTests method while developing")
    parser.add_argument("--browser", action="store_true", help="Also exercise dashboard JS using installed Playwright")
    parser.add_argument("--browser-only", action="store_true", help="Run only the dashboard browser proof")
    parser.add_argument("--browser-executable", type=Path)
    parser.add_argument("--playwright-path", type=Path, help="Optional existing Python Playwright package directory")
    args = parser.parse_args()
    if args.native_windows and os.name != "nt":
        parser.error("Native Windows app proof requires an actual Windows host")
    os.environ["SYNCSLOP_APP_SOURCE"] = str(args.source.resolve())
    if args.engine_source:
        os.environ["SYNCSLOP_PEER_CORE_SOURCE"] = str(args.engine_source.resolve())
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if args.playwright_path:
        sys.path.insert(0, str(args.playwright_path))
    import test_peer_app
    suite = (unittest.TestSuite([test_peer_app.InstalledAppTests(args.test)]) if args.test else
             unittest.defaultTestLoader.loadTestsFromTestCase(test_peer_app.InstalledAppTests))
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite() if args.browser_only else suite)
    browser_result = verify_browser(test_peer_app, args.browser_executable) if args.browser or args.browser_only else None
    print(json.dumps({"platform": sys.platform, "native_windows": os.name == "nt",
                      "installed_app_tests": result.testsRun, "failures": len(result.failures),
                      "errors": len(result.errors), "skipped": len(result.skipped),
                      "success": result.wasSuccessful(), "browser": browser_result}))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
