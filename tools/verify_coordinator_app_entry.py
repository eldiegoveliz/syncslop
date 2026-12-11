"""Exercise the installed-app handoff on a disposable coordinator."""
import argparse
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
from threading import Thread

from playwright.sync_api import sync_playwright


def verify(source, browser_path):
    sys.path.insert(0, str(source))
    from monitor import Monitor, handler_for

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        monitor = Monitor(root / 'queue', root / 'work')
        monitor.devices.addresses['laptop'] = '127.0.0.1'
        setup = monitor.devices.issue('laptop')
        token = monitor.devices.redeem(setup['code'], '127.0.0.1')['token']
        http = ThreadingHTTPServer(('127.0.0.1', 0), None)
        host = '127.0.0.1:' + str(http.server_port)
        http.RequestHandlerClass = handler_for(monitor, (source / 'monitor.html').read_bytes(), host)
        worker = Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=browser_path)
                page = browser.new_page()
                origin = 'http://' + host
                for route in ('/', '/app/'):
                    page.goto(origin + route)
                    assert page.get_by_text('Pair a new device').is_visible()
                    assert not page.locator('#holds').count()
                for target, valid in [('http://127.0.0.1:12345/', True), ('https://example.invalid/', False)]:
                    ticket = monitor.sessions.ticket(token, '127.0.0.1')['ticket']
                    page.goto(origin + '/#login=' + ticket + '&return=' + target)
                    page.wait_for_selector('#holds', state='attached')
                    assert ticket not in page.url and page.url.startswith(origin + '/app/')
                    link = page.locator('#back-to-device')
                    if valid:
                        assert link.get_attribute('href') == target and link.is_visible()
                        page.reload()
                        link.wait_for()
                    else:
                        assert link.is_hidden()
                browser.close()
        finally:
            http.shutdown()
            http.server_close()
            worker.join()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--chromium', help='Use an installed Chromium executable')
    args = parser.parse_args()
    verify(args.source.resolve(), args.chromium)
    print('Verified app entry, private session, refresh and return navigation.')
