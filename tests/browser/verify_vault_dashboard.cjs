#!/usr/bin/env node
'use strict';
// Run with Playwright installed, or --playwright-module /absolute/path/to/playwright-core.
// Optional: --browser /path/to/chromium --output-dir /tmp/dashboard-proof.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {startFixture} = require('./dashboard_fixture.cjs');
const args = process.argv.slice(2), option = name => {const index = args.indexOf(name); return index < 0 ? undefined : args[index + 1];};
const {chromium} = require(option('--playwright-module') || 'playwright');
const output = option('--output-dir');
if (output) fs.mkdirSync(output, {recursive: true});

async function check(browser, width) {
  const fixture = await startFixture(), page = await browser.newPage({viewport: {width, height: 900}}), errors = [];
  page.on('pageerror', error => errors.push(error.message));
  async function scenario(name) {fixture.setScenario(name); await page.goto(fixture.url, {waitUntil: 'networkidle'});}
  async function visibleText(selector, text) {await page.locator(selector).filter({hasText: text}).waitFor({state: 'visible'});}
  async function refresh() {await page.evaluate(() => refresh());}
  async function screenshot(name) {
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, name + ' overflows at ' + width);
    if (output) await page.screenshot({path: path.join(output, name + '-' + width + '.png'), fullPage: true});
  }
  try {
    await scenario('unconfigured');
    await visibleText('#sync-state', 'Choose a vault to start backup');
    assert.equal(await page.locator('#pending-count').innerText(), '0');
    assert.equal(await page.locator('#peers').innerText().then(text => text.includes('Connected')), false);
    await screenshot('unconfigured');
    await page.locator('#sync-next').click();
    await visibleText('#folders', 'No vault selected');
    await page.locator('[data-page="archives"]').click();
    await visibleText('#archive-setup', 'No vault is selected for: photos');
    await visibleText('#archive-outbox', 'No vault receipts confirmed');
    await page.getByRole('button', {name: 'Choose vault in Folders', exact: true}).click();
    await page.locator('#folders fieldset input').check();
    await page.getByRole('button', {name: 'Save folder settings', exact: true}).click();
    await visibleText('#notice', 'Folder settings saved');
    assert.deepEqual(fixture.actions.at(-1).args.collections[0].archive_targets, ['laptop']);

    // Direct sending must be configured in the first and only folder-save request.
    await scenario('new-receiver');
    await page.locator('[data-page="folders"]').click();
    await page.getByText('Add an existing folder', {exact: true}).click();
    const add = page.locator('#add-folder');
    await add.locator('[name=id]').fill('camera');
    await add.locator('[name=root]').fill('/disposable/phone/DCIM/Camera');
    assert.equal(await add.locator('[name=mode]').inputValue(), 'vault');
    assert.equal(await add.locator('[name=sender_bridge]').isChecked(), false);
    await add.locator('fieldset input').check();
    await add.getByRole('button', {name: 'Add folder', exact: true}).click();
    await visibleText('#notice', 'Vault-only folder added');
    assert.equal(fixture.actions.length, 1);
    assert.deepEqual(fixture.actions[0], {action: 'settings.save', args: {collections: [{id: 'camera', root: '/disposable/phone/DCIM/Camera', excludes: [], mode: 'vault', sender_bridge: false, archive_targets: ['laptop']}]}});

    // Preserve the existing two-way setup option with its required bridge.
    await scenario('new-receiver');
    await page.locator('[data-page="folders"]').click();
    await page.getByText('Add an existing folder', {exact: true}).click();
    await add.locator('[name=id]').fill('documents');
    await add.locator('[name=root]').fill('/disposable/documents');
    await add.locator('[name=mode]').selectOption('sync');
    assert.equal(await add.locator('[name=sender_bridge]').isDisabled(), true);
    await add.getByRole('button', {name: 'Add folder', exact: true}).click();
    await visibleText('#notice', 'Sync folder added');
    assert.equal(fixture.actions[0].args.collections[0].mode, 'sync');
    assert.equal(fixture.actions[0].args.collections[0].sender_bridge, true);

    await scenario('offline-vault');
    await visibleText('#sync-state', 'Files waiting for backup');
    assert.equal(await page.locator('#pending-count').innerText(), '6', 'Discovery must not be counted twice');
    await visibleText('#pending-detail', '3 sync changes · 3 items awaiting backup');
    await visibleText('#peers', '3 backup items waiting');
    await visibleText('#peers', 'Connection needs attention');
    await page.locator('#peers [data-peer]').click();
    await visibleText('#device-list', 'ConnectionRefusedError');
    await page.locator('[data-page="overview"]').click();
    assert.equal(await page.locator('#peers').innerText().then(text => text.includes('Connected')), false);
    await screenshot('offline-vault');
    await page.locator('#sync-next').click();
    await visibleText('#archive-outbox-summary', '3 items awaiting backup');
    await visibleText('#archive-outbox', '0 of 1 vault receipts confirmed');
    await page.locator('#archive-location').selectOption('laptop');
    await visibleText('#archive-browser-state', 'Family laptop is offline');
    assert.equal(await page.locator('#archives').innerText().then(text => text.includes('No archived versions')), false);
    await screenshot('offline-receipts');

    await scenario('collection-error');
    await visibleText('#sync-state', 'Sync needs attention');
    await visibleText('#sync-issues', 'Camera/private: Permission denied');
    await page.locator('[data-page="folders"]').click();
    await visibleText('#folders', 'Camera/private: Permission denied');
    await screenshot('collection-error');

    await scenario('unshared');
    await visibleText('#sync-state', 'Folder setup needed');
    await visibleText('#peers', 'Folders not shared here: photos');
    assert.equal(await page.locator('#sync-state').innerText().then(text => text.includes('caught up')), false);

    await scenario('confirmed');
    await visibleText('#sync-state', 'Backups confirmed');
    await page.locator('#sync-next').click();
    await visibleText('#archive-outbox', '1 of 1 vault receipts confirmed');
    await screenshot('confirmed-receipt');
    await page.locator('[data-page="folders"]').click();
    await page.locator('#folders .folder-settings summary').click();
    await page.locator('#folders select').selectOption('sync');
    page.once('dialog', dialog => dialog.dismiss());
    await page.getByRole('button', {name: 'Save folder settings', exact: true}).click();
    assert.equal(fixture.actions.length, 0, 'Cancelling the mode confirmation must not save');
    page.once('dialog', dialog => dialog.accept());
    await page.getByRole('button', {name: 'Save folder settings', exact: true}).click();
    await visibleText('#notice', 'Folder settings saved');
    assert.equal(fixture.actions.at(-1).args.collections[0].mode, 'sync');

    await scenario('recovery');
    await page.locator('#sync-next').click();
    const conflict = page.locator('#conflicts .conflict').first();
    const laptop = conflict.locator('.row').filter({hasText: '200 B'});
    assert.match(await laptop.innerText(), /saved here/);
    assert.doesNotMatch(await laptop.innerText(), /on this device now/);
    assert.match(await conflict.locator('.row').filter({hasText: '100 B'}).innerText(), /on this device now/);
    await page.getByText('Review exact paths', {exact: true}).click();
    await refresh();
    assert.equal(await page.locator('#deletion-approvals details').evaluate(element => element.open), true);
    await page.locator('#trash').getByRole('button', {name: 'Restore', exact: true}).click();
    await visibleText('#trash', 'Restore target already exists');
    await page.locator('#trash input[name=target]').fill('holiday-restored.jpg');
    await refresh();
    assert.equal(await page.locator('#trash input[name=target]').inputValue(), 'holiday-restored.jpg');
    await page.locator('#trash').getByRole('button', {name: 'Restore new copy', exact: true}).click();
    await visibleText('#notice', 'Restored holiday-restored.jpg');
    assert.deepEqual(fixture.actions.at(-1), {action: 'trash.restore', args: {id: 'trash-photo', target: 'holiday-restored.jpg'}});
    await screenshot('recovery');
    let question = '';
    page.once('dialog', dialog => {question = dialog.message(); return dialog.dismiss();});
    await laptop.getByRole('button').click();
    assert.match(question, /photos\/holiday\.jpg/);
    assert.match(question, /200 B/);
    assert.match(question, /trash/);
    assert.equal(fixture.actions.some(value => value.action === 'conflict.resolve'), false);
    page.once('dialog', dialog => dialog.accept());
    await laptop.getByRole('button').click();
    await visibleText('#conflicts', 'No conflicting files');
    assert.deepEqual(fixture.actions.at(-1).args, {collection: 'photos', path: 'holiday.jpg',
      version_id: 'laptop-version', expected_versions: ['phone-version', 'laptop-version']});

    const spanish = await browser.newPage({viewport: {width, height: 900}, locale: 'es-CL'});
    fixture.setScenario('recovery');
    await spanish.goto(fixture.url, {waitUntil: 'networkidle'});
    await spanish.locator('#sync-next').click();
    await spanish.locator('#conflicts-title').getByText('Elige una versión').waitFor();
    assert.equal(await spanish.locator('#conflicts').getByRole('button', {name: /^Usar esta versión/}).count(), 2);
    assert.match(await spanish.locator('#conflicts').innerText(), /está ahora en este dispositivo/);
    if (output) await spanish.screenshot({path: path.join(output, 'recovery-es-' + width + '.png'), fullPage: true});
    await spanish.close();

    await scenario('missing-storage');
    await visibleText('#sync-state', 'Waiting for this device storage');
    assert.equal(await page.locator('#pending-count').innerText(), '—');
    assert.equal(await page.locator('#sync-next').isHidden(), true);
    await scenario('preparing');
    await visibleText('#sync-state', 'Preparing your folders');
    await scenario('new-receiver');
    await visibleText('#sync-state', 'Choose devices to back up here');
    await scenario('ready-receiver');
    await visibleText('#sync-state', 'Archive vault ready');
    assert.deepEqual(errors, []);
    return {width, scenarios: 10, initial_direct_vault_save: true, confirmations: true, polling_preserves_choices: true, occupied_trash_rename: true, javascript_errors: 0, overflow: false};
  } finally {
    await page.close(); await new Promise(resolve => fixture.server.close(resolve));
  }
}
(async () => {
  const browser = await chromium.launch({headless: true, executablePath: option('--browser'), args: ['--no-sandbox']});
  try {const results = []; for (const width of [360, 1280]) results.push(await check(browser, width)); console.log(JSON.stringify({passed: true, checks: results}, null, 2));}
  finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
