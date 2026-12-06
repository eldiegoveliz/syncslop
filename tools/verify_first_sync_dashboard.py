#!/usr/bin/env python3
"""Exercise the first-sync dashboard on mobile and desktop with disposable files."""
import argparse
import json
from pathlib import Path
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from tests.test_initial_sync import FirstSyncFixture


def check(playwright, width, executable, output):
    fixture = FirstSyncFixture()
    browser = None
    errors = []
    try:
        address = fixture.serve()
        options = {'headless': True, 'args': ['--no-sandbox']}
        if executable:
            options['executable_path'] = str(executable)
        browser = playwright.chromium.launch(**options)
        page = browser.new_page(viewport={'width': width, 'height': 850})
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(address + '/#login=' + fixture.ticket, wait_until='networkidle')
        page.wait_for_function("!window.location.hash")
        button = page.locator('#initial-sync-controls button').filter(has_text='documents')
        button.wait_for(state='visible')
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), 'Dashboard overflows'
        button.click()
        page.locator('#initial-sync-dialog').wait_for(state='visible')
        summary = page.locator('#initial-sync-summary').inner_text()
        assert 'laptop' in summary.lower() and 'phone' in summary.lower()
        assert all(str(agent.root) in summary for agent in fixture.agents), 'Review omits a folder path'
        page.locator('#apply-initial-sync').click()
        page.locator('#initial-sync-error').filter(has_text='confirm').wait_for(state='visible')
        assert fixture.changes.operation is None, 'Unconfirmed review started a merge'
        if output:
            page.screenshot(path=str(output / ('first-sync-review-' + str(width) + '.png')), full_page=True)
        page.locator('#initial-sync-confirm').check()
        page.locator('#apply-initial-sync').click()
        page.locator('#initial-sync-dialog').wait_for(state='hidden')
        operation = fixture.wait()
        assert operation and operation['phase'] == 'completed', operation
        for agent in fixture.agents:
            assert (agent.root / 'laptop-only.txt').read_text() == 'synthetic laptop content'
            assert (agent.root / 'phone-only.txt').read_text() == 'synthetic phone content'
            assert (agent.root / 'shared.txt').read_text() == 'same on both devices'
            assert agent.trash.status()['entries'] == 0, 'Initial merge removed a file'
        plans = list((fixture.monitor.work / 'collections/documents/runs').glob('*/plan.json'))
        assert plans and all(item['action'] != 'quarantine' for path in plans
                             for item in json.loads(path.read_bytes())['operations'])
        # A refresh must show completion and remove the setup action for this baseline.
        page.reload(wait_until='networkidle')
        page.locator('#settings-status').filter(has_text='completed').wait_for(state='visible')
        assert page.locator('#initial-sync-controls button').count() == 0
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), 'Result overflows'
        if output:
            page.screenshot(path=str(output / ('first-sync-completed-' + str(width) + '.png')), full_page=True)
        page.locator('#sign-out').click()
        page.locator('#session-status').filter(has_text='Open this dashboard').wait_for(state='visible')
        assert page.locator('#initial-sync-controls button').count() == 0, 'Signed-out page offers setup'
        assert not errors, errors
        return {'width': width, 'confirmed_review': True, 'both_roots_verified': True,
                'initial_deletions': 0, 'restart_state_verified': True, 'javascript_errors': 0}
    finally:
        if browser:
            browser.close()
        fixture.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', type=Path, help='Optional installed Chromium executable')
    parser.add_argument('--output-dir', type=Path, help='Optional screenshot directory outside published source')
    args = parser.parse_args()
    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        parser.error('Install Playwright and Chromium to run this optional browser check')
    with sync_playwright() as playwright:
        results = [check(playwright, width, args.browser, args.output_dir) for width in (360, 1280)]
    print(json.dumps({'passed': True, 'checks': results}, indent=2))


if __name__ == '__main__':
    main()
