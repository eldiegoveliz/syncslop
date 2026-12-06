#!/usr/bin/env python3
"""Exercise shipped vault controls against disposable installed peer processes."""
import argparse
import json
import os
from pathlib import Path
import sys

SOURCE = Path(__file__).resolve().parents[1]


def verify(playwright, executable=None, output=None):
    from tests import test_peer_app
    from playwright.sync_api import expect

    fixture = test_peer_app.AppFixture()
    fixture.setUp()
    errors = []
    browser = None
    try:
        source = fixture.device('vault-browser-source')
        vault = fixture.device('vault-browser-destination', collections=[])
        fixture.pair(source, vault)
        source_id, vault_id = source.status()['device_id'], vault.status()['device_id']
        options = {'headless': True, 'args': ['--no-sandbox']}
        if executable:
            options['executable_path'] = str(executable)
        browser = playwright.chromium.launch(**options)
        pages = []
        for device in (source, vault):
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.on('pageerror', lambda error: errors.append(str(error)))
            status, ticket, _ = device.request('POST', '/api/ticket', {}, direct=True)
            assert status == 200
            page.goto(ticket['url'])
            page.wait_for_function("() => location.hash === '' && document.querySelector('#device-name').textContent.startsWith('vault-browser-')")
            pages.append(page)
        first, second = pages

        def load(page, prefix):
            page.locator('#' + prefix + '-refresh').click()
            page.wait_for_function("selector => !document.querySelector(selector).hasAttribute('aria-busy')", arg='#' + prefix)

        def records(device, endpoint='/api/archives'):
            status, value, _ = device.request('GET', endpoint + '?limit=100&offset=0')
            assert status == 200, value
            return value

        def find_record(page, path, prefix='archives'):
            root = page.locator('#' + prefix)
            for _ in range(4):
                item = root.locator('.archive-record').filter(has=page.get_by_role('heading', name=path, exact=True))
                if item.count():
                    return item
                next_button = page.locator('#' + prefix + '-next')
                assert next_button.is_enabled(), 'Version is missing from paged browser: ' + path
                next_button.click()
                page.wait_for_function("selector => !document.querySelector(selector).hasAttribute('aria-busy')", arg='#' + prefix)
            raise AssertionError('Could not reach version in paged browser')

        # A receiving-only save must survive a later folder-only save.
        first.locator('[data-page="archives"]').click()
        source_receiving = first.locator('#vault-source-options input[value="' + vault_id + '"]')
        source_receiving.check()
        first.locator('#save-vault-sources').click()
        test_peer_app.eventually(lambda: source.status()['vault_sources'] == [vault_id],
                                 description='source receiving consent saved by browser')
        first.locator('[data-page="folders"]').click()
        first.locator('#folders .folder-settings > summary').click()
        destination = first.locator('.archive-targets input[value="' + vault_id + '"]')
        destination.focus()
        destination.press('Space')
        expect(destination).to_be_checked()
        rules = first.locator('#folders textarea')
        rules.fill('*.temporary')
        first.evaluate('refresh()')
        expect(rules).to_be_focused()
        expect(rules).to_have_value('*.temporary')
        first.locator('[data-page="folders"]').focus()
        first.evaluate('refresh()')
        expect(destination).to_be_checked()
        expect(rules).to_have_value('*.temporary')
        first.get_by_role('button', name='Save folder settings', exact=True).click()
        test_peer_app.eventually(lambda: source.status()['collections'][0].get('archive_targets') == [vault_id],
                                 description='folder vault selection saved by browser')
        assert source.status()['vault_sources'] == [vault_id], 'Saving folders erased receiving consent'

        payload = b'captured original recovered through the actual browser controls\n'
        (source.files / 'original.txt').write_bytes(payload)
        test_peer_app.eventually(lambda: source.status().get('archive_pending_count', 0) >= 1,
                                 description='unconsented vault remains pending')
        assert records(vault)['total'] == 0, 'Vault accepted an archive before receiving consent'
        first.evaluate('refresh()')
        expect(first.locator('#sync-state')).to_have_text('Files waiting for backup')
        first.locator('[data-page="archives"]').click()
        load(first, 'archive-outbox')
        pending = find_record(first, 'original.txt', 'archive-outbox')
        assert '0 of 1 vault receipts confirmed' in pending.inner_text(), 'Pending version claimed a receipt'
        assert 'Received by vault' not in pending.inner_text()

        second.locator('[data-page="archives"]').click()
        consent = second.locator('#vault-source-options input[value="' + source_id + '"]')
        consent.focus()
        consent.press('Space')
        second.evaluate('refresh()')
        expect(consent).to_be_focused()
        expect(consent).to_be_checked()
        second.locator('[data-page="archives"]').focus()
        second.evaluate('refresh()')
        expect(consent).to_be_checked()
        second.locator('#save-vault-sources').click()
        test_peer_app.eventually(lambda: vault.status()['vault_sources'] == [source_id],
                                 description='destination consent saved by browser')
        assert vault.status()['collections'] == [], 'Receiving consent replaced folders'
        for index in range(26):
            (source.files / ('page-proof-' + str(index).zfill(2) + '.txt')).write_bytes(('version ' + str(index)).encode())
        test_peer_app.eventually(lambda: records(vault)['total'] == 27, timeout=60,
                                 description='all captured versions received without a matching synced folder')
        test_peer_app.eventually(lambda: source.status().get('archive_archived_count') == 27, timeout=60,
                                 description='all durable vault receipts confirmed')
        test_peer_app.eventually(lambda: source.status()['peers'][vault_id]['pending'] == 0
            and source.status().get('archive_pending_count') == 0,
            description='dedicated vault leaves no unshared ordinary pending work')
        first.evaluate('refresh()')
        expect(first.locator('#sync-state')).to_have_text('Backups confirmed')
        second.evaluate('refresh()')
        expect(second.locator('#sync-state')).to_have_text('Archive vault ready')
        expect(second.locator('#pause-all')).to_be_disabled()

        load(second, 'archives')
        expect(second.locator('#archives-page')).to_have_text('1–25 of 27')
        first_page = set(second.locator('#archives h3').all_text_contents())
        second.locator('#archives-next').click()
        expect(second.locator('#archives-page')).to_have_text('26–27 of 27')
        second_page = set(second.locator('#archives h3').all_text_contents())
        assert len(first_page | second_page) == 27 and not first_page & second_page, 'Archive pagination lost versions'
        second.locator('#archives-prev').click()
        expect(second.locator('#archives-page')).to_have_text('1–25 of 27')

        load(first, 'archive-outbox')
        expect(first.locator('#archive-outbox-page')).to_have_text('1–25 of 27')
        first.locator('#archive-outbox-next').click()
        expect(first.locator('#archive-outbox-page')).to_have_text('26–27 of 27')
        first.locator('#archive-outbox-prev').click()
        expect(first.locator('#archive-outbox-page')).to_have_text('1–25 of 27')
        assert 'Received by vault' in first.locator('#archive-outbox').inner_text()

        first.locator('#archive-location').select_option(vault_id)
        expect(first.locator('#archives-page')).to_have_text('1–25 of 27')
        remote = find_record(first, 'original.txt')
        assert remote.locator('.archive-purge').count() == 0, 'Source offers remote purge'
        remote.get_by_text('Restore a copy', exact=True).click()
        remote_target = fixture.base / 'remote-restored.txt'
        target_input = remote.locator('input[name="target"]')
        target_input.fill(str(remote_target))
        first.evaluate('refresh()')
        expect(target_input).to_be_focused()
        expect(target_input).to_have_value(str(remote_target))
        remote.get_by_role('button', name='Recover from this vault', exact=True).click()
        test_peer_app.eventually(lambda: remote_target.is_file() and remote_target.read_bytes() == payload,
                                 description='browser remote restore bytes')
        remote.get_by_role('button', name='Recover from this vault', exact=True).click()
        expect(first.locator('#notice')).to_have_class('error')
        assert remote_target.read_bytes() == payload, 'Restore overwrote an existing target'
        expect(remote.locator('.archive-error')).not_to_have_text('')

        local = find_record(second, 'original.txt')
        local.get_by_text('Version details', exact=True).click()
        assert source_id in local.inner_text() and 'SHA-256:' in local.inner_text()
        local.get_by_text('Restore a copy', exact=True).click()
        local_target = fixture.base / 'local-restored.txt'
        local.locator('input[name="target"]').fill(str(local_target))
        local.get_by_role('button', name='Restore new copy', exact=True).click()
        test_peer_app.eventually(lambda: local_target.is_file() and local_target.read_bytes() == payload,
                                 description='browser local restore bytes')

        # HTML constraint validation and the explicit server confirmation both apply.
        purge_requests = []
        second.on('request', lambda request: purge_requests.append(request.post_data) if request.url.endswith('/api/actions')
                  and request.post_data and 'archive.purge' in request.post_data else None)
        local.get_by_text('Permanently delete this archive', exact=True).click()
        confirm = local.locator('input[name="confirm"]')
        confirm.fill('DELETE')
        local.get_by_role('button', name='Permanently delete archive', exact=True).click()
        assert not confirm.evaluate('(input) => input.validity.valid')
        assert not purge_requests, 'Invalid purge text submitted a destructive action'
        assert records(vault)['total'] == 27
        confirm.fill('PURGE')
        local.get_by_role('button', name='Permanently delete archive', exact=True).click()
        test_peer_app.eventually(lambda: records(vault)['total'] == 26,
                                 description='explicit browser purge removes one version')
        assert purge_requests, 'Confirmed purge did not reach the real API'
        test_peer_app.eventually(lambda: any(record['path'] == 'original.txt'
            and record['targets'][vault_id]['state'] == 'purged'
            for record in records(source, '/api/archive-outbox')['records']),
            description='source learns explicit vault purge')
        load(first, 'archive-outbox')
        purged = find_record(first, 'original.txt', 'archive-outbox')
        assert 'Purged at vault' in purged.inner_text()
        assert '0 of 1 vault receipts confirmed' in purged.inner_text()

        consent = second.locator('#vault-source-options input[value="' + source_id + '"]')
        consent.uncheck()
        second.locator('#save-vault-sources').click()
        test_peer_app.eventually(lambda: vault.status()['vault_sources'] == [],
                                 description='receiving disabled through browser')
        assert records(vault)['total'] == 26, 'Disabling receiving deleted retained versions'
        assert vault.status()['engine_ready'], 'Disabling an empty passive vault stopped its engine'

        if output:
            output.mkdir(parents=True, exist_ok=True)
        for width in (390, 1280):
            for index, page in enumerate(pages):
                page.set_viewport_size({'width': width, 'height': 844})
                assert page.evaluate('() => document.documentElement.scrollWidth <= innerWidth + 1'), 'Archive controls overflow'
                page.locator('[data-page="archives"]').focus()
                assert page.locator('[data-page="archives"]').evaluate('(el) => document.activeElement === el')
                if output:
                    page.screenshot(path=str(output / ('vault-browser-' + str(index) + '-' + str(width) + '.png')), full_page=True)
                    page.locator('#archives').scroll_into_view_if_needed()
                    page.screenshot(path=str(output / ('vault-versions-' + str(index) + '-' + str(width) + '.png')))
        assert not errors, errors
        return {'browser_settings': True, 'destination_consent': True, 'pending_before_receipt': True,
                'archive_and_outbox_pagination': 27, 'dedicated_vault_caught_up': True, 'remote_and_local_restore_bytes': True,
                'refuse_overwrite': True, 'explicit_purge': True, 'purged_receipt_honest': True, 'disable_preserves_archives': True,
                'focus_and_unsaved_forms_preserved': True, 'responsive_widths': [390, 1280],
                'javascript_errors': 0}
    finally:
        if browser:
            browser.close()
        fixture.tearDown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE)
    parser.add_argument('--playwright-path', type=Path, help='Optional existing Python Playwright package directory')
    parser.add_argument('--browser-executable', type=Path, help='Optional Chromium executable; defaults to Playwright browser')
    parser.add_argument('--output-dir', type=Path, help='Optional screenshots outside published source')
    args = parser.parse_args()
    if args.playwright_path:
        sys.path.insert(0, str(args.playwright_path))
    os.environ['SYNCSLOP_APP_SOURCE'] = str(args.source.resolve())
    sys.path.insert(0, str(SOURCE))
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        result = verify(playwright, args.browser_executable, args.output_dir)
    print(json.dumps({'passed': True, 'checks': result}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
