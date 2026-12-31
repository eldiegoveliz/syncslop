'use strict';
const assert = require('node:assert/strict');
const {startFixture} = require('./dashboard_fixture.cjs');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

async function check(browser, width) {
  const fixture = await startFixture();
  fixture.setScenario('unshared');
  const status = fixture.status();
  status.peers = {};
  status.coordinator = {paired: true, server: 'https://example.invalid'};
  const page = await browser.newPage({viewport: {width, height: 900}});
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  let offline = false;
  await page.route('**/api/coordinator/status', route => offline
    ? route.fulfill({status: 400, json: {message: 'Check your private network'}})
    : route.fulfill({json: {title: 'Some changes need attention', detail: 'Review downloads',
        devices: {phone: {worker_recent: true}, laptop: {app_recent: true}},
        collections: [{name: 'downloads', pending_checks: 478, review: 'required', last_error: 'Deletion approval is needed'}],
        deliveries: [{path: 'fixture.txt', source: 'phone', destination: 'laptop', state: 'delivered'}]}}));
  try {
    await page.goto(fixture.url);
    await page.locator('#server-overview').getByText('Phone',{exact:true}).waitFor();
    assert.match(await page.locator('#sync-state').innerText(), /attention/);
    assert.doesNotMatch(await page.locator('body').innerText(), /No devices paired|Connect a device/);
    assert.match(await page.locator('#server-review-home').innerText(), /downloads/);
    assert.equal(await page.locator('#pending-count').isVisible(), false);
    assert.match(await page.locator('#pause-all').innerText(), /local folders/);
    await page.locator('#file-activity summary').click();
    await page.locator('#server-activity').getByText('fixture.txt').waitFor();
    for (const [panel, selector, pattern] of [['folders','#server-folders',/478 pending checks/],['setup','#server-devices',/Phone/]]) {
      await page.locator('[data-page="'+panel+'"]').click();
      assert.match(await page.locator(selector).innerText(), pattern);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    }
    // Private server conflict: each version has its own choice, and only the compared versions are sent.
    const sha = {phone: 'b'.repeat(64), laptop: 'a'.repeat(64)}, sent = [];
    const item = {id: '1'.repeat(32), path: 'reports/model.ods', reason: 'both_changed', action: 'both', resolvable: true, git_repository: ''};
    await page.route('**/api/coordinator/conflicts/*', async route => {
      const operation = route.request().url().split('/').pop(), body = route.request().postDataJSON();
      if (operation === 'list') return route.fulfill({json: {items: [item], total: 1, more: false}});
      if (operation === 'compare') return route.fulfill({json: {...item, current: true,
        phone: {kind: 'file', size: 2048, modified_at: 1766750000, sha256: sha.phone},
        laptop: {kind: 'file', size: 4096, modified_at: 1766760000, sha256: sha.laptop},
        copy_names: {phone: 'reports/model (phone copy).ods', laptop: 'reports/model (laptop copy).ods'}}});
      sent.push(body);
      const other = body.original === 'phone' ? 'laptop' : 'phone';
      return route.fulfill({json: {resolved: 'keep_both', path: item.path, original: body.original,
        copy: {device: other, path: 'reports/model (' + other + ' copy).ods'}, scheduled: true}});
    });
    for (const [chosen, other] of [['phone', 'laptop'], ['laptop', 'phone']]) {
      await page.evaluate(() => {reviewVersions('downloads');});
      await page.getByRole('button', {name: 'Compare', exact: true}).click();
      const version = page.locator('#version-review .row').filter({hasText: chosen === 'phone' ? /^Phone/ : /^Laptop/});
      const use = version.getByRole('button', {name: 'Use the ' + chosen + ' version', exact: true});
      await use.waitFor();
      assert.equal((await version.innerText()).includes('Newer'), chosen === 'laptop');
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      if (process.env.OUTPUT) await page.screenshot({path: process.env.OUTPUT + '/server-conflict-' + width + '.png'});
      let question = '';
      page.once('dialog', dialog => {question = dialog.message(); return dialog.accept();});
      await use.click();
      await page.locator('#version-review').getByText('The ' + chosen + ' version will be used').waitFor();
      assert.ok(question.includes('reports/model (' + other + ' copy).ods'), question);
      assert.deepEqual(sent.at(-1), {collection: 'downloads', id: item.id, keep: 'both', original: chosen, expected: {laptop: sha.laptop, phone: sha.phone}});
    }
    offline = true;
    await page.evaluate(() => pollServer(serverIdentity));
    await page.locator('[data-page="overview"]').click();
    assert.match(await page.locator('#sync-state').innerText(), /unavailable/);
    assert.doesNotMatch(await page.locator('body').innerText(), /Connected|No devices paired/);
    assert.deepEqual(errors, []);
    console.log('Server status and loss of connectivity passed at', width);
  } finally {
    await page.close();
    await new Promise(resolve => fixture.server.close(resolve));
  }
}
(async () => {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM, args:['--no-sandbox','--disable-dev-shm-usage']});
  try { for (const width of [1280,360]) await check(browser, width); }
  finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
