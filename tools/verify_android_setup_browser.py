#!/usr/bin/env python3
"""Exercise both Android handoff modes against installed disposable peers."""
import argparse
from pathlib import Path
import sys
import time
from urllib.parse import urlencode

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))


def open_page(page, device, **params):
    status, ticket, _ = device.request('POST', '/api/ticket', {}, direct=True)
    assert status == 200
    suffix = '&' + urlencode(params) if params else ''
    page.goto(ticket['url'] + suffix)
    from playwright.sync_api import expect
    expect(page.locator('#status-checked')).to_contain_text('Updated at')
    expect(page).to_have_url(device.origin + '/')


def verify(fixture, browser, mode, width, captures):
    from playwright.sync_api import expect
    from tests.test_peer_app import eventually

    source = fixture.device('phone-' + mode)
    other = fixture.device('computer-' + mode, **({'collections': []} if mode == 'vault' else {}))
    context = browser.new_context(viewport={'width': width, 'height': 844}, is_mobile=True, has_touch=True)
    # Loopback cookies are shared across ports in one browser. The phone and
    # computer represent two physical devices with independent browser storage.
    other_context = browser.new_context(viewport={'width': 1024, 'height': 844})
    # Substitute only the OS share/clipboard boundary. Exercise the real local
    # page and verify the payload never contains its browser credential URL.
    for target in (context, other_context):
        target.add_init_script('''
            Object.defineProperty(navigator, 'share', {value: async data => { window.pairflowShared = data; }});
            Object.defineProperty(navigator, 'clipboard', {value: {
                readText: async () => window.pairflowPaste || '',
                writeText: async text => { window.pairflowCopied = text; }
            }});
        ''')
    phone, computer = context.new_page(), other_context.new_page()
    errors = []
    for page in (phone, computer):
        page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        theme, accent = ('dark', 'plum') if mode == 'vault' else ('light', 'icon')
        open_page(phone, source, guide=mode, appearance=theme, accent=accent)
        expect(phone.locator('html')).to_have_attribute('data-theme', theme)
        expect(phone.locator('html')).to_have_attribute('data-accent', accent)
        expected_accent = '#d0b2f5' if mode == 'vault' else '#2862b5'
        assert phone.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()") == expected_accent
        open_page(computer, other)
        title = phone.locator('#guide-title')
        next_step = phone.locator('#guide-next')
        guide = phone.locator('#phone-guide')
        expect(title).to_have_text('Connect the other device' if mode == 'sync' else 'Connect the backup device')
        expect(next_step).to_be_disabled()
        assert phone.evaluate('document.documentElement.scrollWidth === innerWidth')
        if captures:
            phone.screenshot(path=str(captures / (mode + '-connect.png')))

        guide.get_by_role('button', name='Pair a device', exact=True).click()
        phone.locator('#create-pairing').click()
        expect(phone.locator('#invitation')).to_be_visible()
        invite = phone.locator('#invite-code').input_value()
        phone.locator('#share-invite').click()
        assert phone.evaluate('window.pairflowShared') == {'text': invite}
        computer.locator('[data-page=setup]').click()
        computer.locator('#join-pair-card summary').click()
        from tests.test_peer_app import code_value, make_code
        stale = code_value(invite)
        stale['expires'] = int(time.time()) - 1
        computer.locator('#join-pairing textarea').fill(make_code(stale))
        computer.locator('#join-pairing button[type=submit]').click()
        expect(computer.locator('#notice')).to_contain_text('expired')
        assert not other.status()['peers'], 'Expired code must not pair a device'
        computer.evaluate('(code) => window.pairflowPaste = code', invite)
        computer.locator('#paste-pairing-invite').click()
        expect(computer.locator('#invite-review')).to_contain_text('Device name in this code:')
        assert not other.status()['peers'], 'Pasting must wait for explicit consent'
        computer.locator('#join-pairing button[type=submit]').click()
        expect(computer.locator('#reply')).to_be_visible()
        reply = computer.locator('#reply-code').input_value()
        computer.locator('#share-reply').click()
        assert computer.evaluate('window.pairflowShared') == {'text': reply}
        # Wrong-kind codes and local browser tickets never become actions.
        phone.locator('#confirm-pairing textarea').fill(invite)
        phone.locator('#confirm-pairing button[type=submit]').click()
        expect(phone.locator('#notice')).to_contain_text('Paste the reply')
        assert not source.status()['peers'], 'Reply confirmation is still required'
        phone.evaluate('(code) => window.pairflowPaste = code', reply)
        phone.locator('#paste-pairing-reply').click()
        expect(phone.locator('#reply-review')).to_contain_text('Device name in this code:')
        phone.locator('#confirm-pairing button[type=submit]').click()
        expect(phone.locator('#invitation')).not_to_be_visible()
        expect(next_step).to_be_enabled()
        next_step.click()
        folder_title = 'Choose a folder to sync' if mode == 'sync' else 'Choose what to back up'
        expect(title).to_have_text(folder_title)
        phone.locator('#guide-back').click()
        expect(phone.locator('#guide-progress')).to_contain_text('Step 1 of 3')
        next_step.click()
        phone.reload()
        expect(title).to_have_text(folder_title)
        expect(phone.locator('html')).to_have_attribute('data-theme', theme)

        payload = b'Android setup browser test file\n'
        if mode == 'vault':
            expect(next_step).to_be_disabled()
            guide.get_by_role('button', name='Use Camera folder').click()
            form = phone.locator('#add-folder')
            expect(form.locator('[name=root]')).to_have_value('/storage/emulated/0/DCIM/Camera')
            photos = source.base / 'photos'
            photos.mkdir()
            form.locator('[name=root]').fill(str(photos))
            expect(form.locator('[name=mode]')).to_have_value('vault')
            form.get_by_role('button', name='Add folder').click()
            expect(phone.locator('#notice')).to_have_text('Choose the device that will keep this backup.')
            form.locator('#add-folder-targets input').check()
            form.get_by_role('button', name='Add folder').click()
            expect(next_step).to_be_enabled()

            computer.locator('[data-page=archives]').click()
            computer.locator('#vault-source-options input').check()
            computer.locator('#save-vault-sources').click()
            eventually(lambda: other.status()['vault_sources'], description='saved vault consent')

            next_step.click()
            expect(title).to_have_text('Check your first backup')
            (photos / 'trial.txt').write_bytes(payload)
            eventually(lambda: source.status()['archive_archived_count'] == 1,
                       description='phone received the vault receipt')
            guide.get_by_role('button', name='Find backup receipts').click()
            phone.locator('#archive-outbox-refresh').click()
            expect(phone.locator('#archive-outbox')).to_contain_text('Received by vault')
            computer.locator('#archives-refresh').click()
            record = computer.locator('#archives .archive-record').filter(has_text='trial.txt')
            record.get_by_text('Restore a copy', exact=True).click()
            target = other.base / 'restored-trial.txt'
            record.locator('[name=target]').fill(str(target))
            record.get_by_role('button', name='Restore new copy').click()
            eventually(target.exists, description='test copy restored')
            assert target.read_bytes() == payload
        else:
            next_step.click()
            expect(title).to_have_text('Check your first sync')
            (source.files / 'trial.txt').write_bytes(payload)
            target = other.files / 'trial.txt'
            eventually(target.exists, description='test file reached matching folder')
            assert target.read_bytes() == payload
            target.write_bytes(payload + b'Edited on the other device.\n')
            eventually(lambda: (source.files / 'trial.txt').read_bytes() == target.read_bytes(),
                       description='edit synced back to the phone')

        expect(next_step).to_have_text('I checked the test file')
        if captures:
            phone.evaluate('window.scrollTo(0, 0)')
            phone.screenshot(path=str(captures / (mode + '-verify.png')))
        next_step.click()
        expect(guide).not_to_be_visible()
        expect(phone.locator('[data-panel=overview]')).to_be_visible()
        open_page(phone, source, view='folders', folder='camera' if mode == 'vault' else 'files',
                  appearance='system', accent='copper')
        expect(phone.locator('[data-panel=folders]')).to_be_visible()
        expect(phone.get_by_role('heading', name='camera' if mode == 'vault' else 'files', exact=True)).to_be_focused()
        expect(phone.locator('html')).to_have_attribute('data-accent', 'copper')
        phone.emulate_media(color_scheme='dark')
        expect(phone.locator('html')).to_have_attribute('data-theme', 'dark')
        open_page(phone, source, view='devices')
        expect(phone.locator('[data-panel=overview]')).to_be_visible()
        expect(phone.locator('#peers')).to_be_focused()
        assert not errors, errors
        return {'mode': mode, 'width': width, 'guided_pairing': True,
                'real_folder_saved': mode == 'vault', 'real_file_transfer_bytes': True,
                'edit_synced_back': mode == 'sync', 'real_restore_bytes': mode == 'vault',
                'appearance_handoff': True, 'folder_and_device_routes': True,
                'share_contains_code_only': True, 'paste_requires_confirmation': True,
                'expired_and_wrong_kind_codes_rejected': True,
                'javascript_errors': 0}
    finally:
        context.close()
        other_context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--playwright-path', type=Path)
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--browser-executable', type=Path)
    args = parser.parse_args()
    if args.playwright_path:
        sys.path.insert(0, str(args.playwright_path))
    from playwright.sync_api import sync_playwright
    from tests.test_peer_app import AppFixture

    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
    fixture = AppFixture()
    fixture.setUp()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=['--no-sandbox'], executable_path=args.browser_executable)
            try:
                verify(fixture, browser, 'sync', 390, args.output_dir)
                verify(fixture, browser, 'vault', 360, args.output_dir)
            finally:
                browser.close()
    finally:
        fixture.tearDown()
    print('Both guided browser flows, appearance handoff, and folder and device routes passed. Native Android screens were not exercised.')


if __name__ == '__main__':
    main()
