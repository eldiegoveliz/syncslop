"""Exercise file approvals on two real installed peers using the shipped dashboard."""
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
from tests.test_peer_app import AppFixture, eventually


def verify(browser, fixture, source, receiver, width):
    name = f'review-{width}.txt'
    payload = name.encode()
    (source.files / name).write_bytes(payload)
    fixture.wait_bytes(receiver, name, payload)
    (source.files / name).unlink()
    eventually(lambda: receiver.status()['held_deletions'])
    status, ticket, _ = receiver.request('POST', '/api/ticket', {}, direct=True)
    assert status == 200
    page = browser.new_page(viewport={'width': width, 'height': 800})
    try:
        page.goto(ticket['url'] + ('&view=recovery' if width < 500 else ''))
        if width >= 500:
            page.get_by_role('button', name='Review file changes', exact=True).click()
        panel = page.locator('#deletion-approvals')
        panel.get_by_text('Review exact paths').click()
        panel.get_by_text(name, exact=True).wait_for()
        approve = panel.get_by_role('button', name='Approve these deletions')
        page.once('dialog', lambda dialog: dialog.dismiss())
        approve.click()
        assert (receiver.files / name).read_bytes() == payload
        page.once('dialog', lambda dialog: dialog.accept())
        approve.click()
        eventually(lambda: not (receiver.files / name).exists())
        eventually(lambda: any(record['path'] == name for record in receiver.status()['trash']))
        assert '#' not in page.url  # The one-time credential was consumed.
    finally:
        page.close()


if __name__ == '__main__':
    fixture = AppFixture()
    fixture.setUp()
    try:
        phone, laptop = fixture.device('phone'), fixture.device('laptop')
        for device, payload in ((phone, b'phone draft'), (laptop, b'laptop revision')):
            (device.files / 'draft.txt').write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            eventually(lambda: (device.base / 'data/bridge/objects' / digest[:2] / digest).is_file())
        fixture.pair(phone, laptop)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=sys.argv[1] if len(sys.argv) > 1 else None)
            try:
                eventually(lambda: phone.status()['conflicts'])
                status, ticket, _ = phone.request('POST', '/api/ticket', {}, direct=True)
                assert status == 200
                review = browser.new_page(viewport={'width': 390, 'height': 800})
                review.goto(ticket['url'] + '&view=recovery')
                choice = review.get_by_label('Version to keep for draft.txt')
                choice.select_option(index=1)
                selected = choice.input_value()
                version = next(v for v in phone.status()['conflicts'][0]['versions'] if v['id'] == selected)
                stale = phone.action('conflict.resolve', {'collection': 'files', 'path': 'draft.txt',
                    'version_id': selected, 'expected_versions': [selected]}, failed=True)
                assert 'versions changed' in stale['message']
                expected = b'phone draft' if version['origin'] == phone.status()['device_id'] else b'laptop revision'
                review.once('dialog', lambda dialog: dialog.accept())
                review.get_by_role('button', name='Keep selected').click()
                for device in (phone, laptop):
                    fixture.wait_bytes(device, 'draft.txt', expected)
                    eventually(lambda: not device.status()['conflicts'])
                review.close()
                verify(browser, fixture, laptop, phone, 390)
                verify(browser, fixture, phone, laptop, 1100)
            finally:
                browser.close()
    finally:
        fixture.tearDown()
    print('Mobile and desktop confirmed exact paths, cancellation, approval and recovery.')
