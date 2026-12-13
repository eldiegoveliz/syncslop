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
