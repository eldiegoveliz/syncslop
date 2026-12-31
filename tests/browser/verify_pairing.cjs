#!/usr/bin/env node
'use strict';
// Started by tools/verify_pairing_browser.py with two disposable installed apps.
const assert = require('node:assert/strict');
const readline = require('node:readline');
const path = require('node:path');
const [module_, browserPath, output, firstUrl, secondUrl] = process.argv.slice(2);
const {chromium} = require(module_);
// The Python side stops and starts real apps when asked.
const lines = readline.createInterface({input: process.stdin});
const ask = text => new Promise(resolve => {lines.once('line', resolve); console.log(text);});

(async () => {
  const browser = await chromium.launch({executablePath: browserPath, args: ['--no-sandbox']});
  const errors = [];
  async function open(url, width) {
    const page = await (await browser.newContext({viewport: {width, height: 900}})).newPage();
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(url);
    await page.locator('[data-page=setup]').click();
    return page;
  }
  const text = (page, selector, value) => page.locator(selector).filter({hasText: value}).waitFor({timeout: 40000});
  const shot = async (page, name) => {
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, name + ' overflows');
    if (output) await page.screenshot({path: path.join(output, name + '.png'), fullPage: true});
  };
  // 390 px is the phone's browser; the other page is a computer.
  const phone = await open(firstUrl, 390);
  let computer = await open(secondUrl, 1200);
  await phone.locator('#create-pairing').click();
  await text(phone, '#invite-progress', 'Waiting for the other device');
  const code = await phone.locator('#invite-code').inputValue();
  await shot(phone, 'invitation');

  // The inviting device disappears before the code is used.
  await ask('stop-first');
  await computer.locator('#join-pair-card > summary').click();
  await computer.locator('#join-pairing textarea').fill(code);
  await computer.locator('#join-pairing [type=submit]').click();
  await text(computer, '#join-progress-text', 'could not reach');
  assert.equal(await computer.locator('#reply').isVisible(), true, 'The reply stays available as a fallback');
  assert.equal(await computer.locator('#join-progress-text').innerText().then(v => v.includes('Connected')), false);
  await text(computer, '#device-list', 'Waiting for first connection');
  await shot(computer, 'unreachable');

  await ask('start-first');
  await computer.locator('#retry-join').click();
  await text(computer, '#join-progress-text', 'Connected to');
  await text(phone, '#invite-progress', 'Connected to');
  assert.equal(await computer.locator('#reply').isVisible(), false);
  assert.equal(await phone.locator('#invite-code').inputValue(), '');
  await shot(computer, 'connected-computer');
  await shot(phone, 'connected-phone');
  assert.deepEqual(errors, []);
  await browser.close();
  console.log('done');
  lines.close();
})().catch(error => {console.error(error); process.exit(1);});
