// Renames the live campaign to "wahrms" and publishes the change.
// Dry run by default; pass --apply to actually publish.
// Usage: node scripts/meta-ads/rename-campaign.mjs [--apply]

import { chromium } from 'playwright';
import os from 'node:os';
import path from 'node:path';

const apply = process.argv.includes('--apply');
const shot = path.join(os.tmpdir(), 'meta-ads-rename.png');
const URL =
  'https://adsmanager.facebook.com/adsmanager/manage/campaigns/edit/standalone?act=1612414910426125&business_id=1611991997000422&global_scope_id=1611991997000422&selected_campaign_ids=120252639767560627';

const browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
const page = browser
  .contexts()
  .flatMap((c) => c.pages())
  .find((p) => /adsmanager\.facebook\.com/.test(p.url()));
if (!page) throw new Error('Ads Manager page not found');

await page.bringToFront();
await page.goto(URL, { waitUntil: 'domcontentloaded', timeout: 90000 });
await page.waitForTimeout(8000);

const inputs = await page.locator('input').evaluateAll((els) =>
  els.map((e) => ({
    value: e.value,
    placeholder: e.placeholder,
    aria: e.getAttribute('aria-label'),
    type: e.type,
    visible: !!(e.offsetWidth || e.offsetHeight),
  }))
);
console.log('INPUTS_START');
console.log(JSON.stringify(inputs, null, 2));
console.log('INPUTS_END');

const handle = await page.evaluateHandle(() => {
  return [...document.querySelectorAll('input')].find(
    (i) => i.value === 'New Leads Campaign' && (i.offsetWidth || i.offsetHeight)
  );
});
const el = handle.asElement();
if (!el) throw new Error('Campaign name input not found');

await el.click({ clickCount: 3 });
await page.keyboard.press('Control+A');
await page.keyboard.type('wahrms');
await page.waitForTimeout(1000);

const newValue = await el.evaluate((e) => e.value);
console.log(`NEW_VALUE=${newValue}`);
await page.screenshot({ path: shot });
console.log(`DRY_RUN_SCREENSHOT=${shot}`);

if (!apply) {
  console.log('DRY_RUN: not publishing. Re-run with --apply to publish the rename.');
  process.exit(0);
}

const publish = page.getByRole('button', { name: 'Publish', exact: true });
console.log(`PUBLISH_BUTTONS=${await publish.count()}`);
await publish.first().click();
await page.waitForTimeout(2500);

const dialogPublish = page.getByRole('dialog').getByRole('button', { name: 'Publish', exact: true });
if (await dialogPublish.count()) {
  console.log('CONFIRM_DIALOG_PUBLISH');
  await dialogPublish.first().click();
}

await page.waitForTimeout(10000);
console.log(`FINAL_URL=${page.url()}`);
const body = await page.evaluate(() => document.body.innerText);
console.log('BODY_TAIL_START');
console.log(body.replace(/\n{2,}/g, '\n').slice(-2500));
console.log('BODY_TAIL_END');
await page.screenshot({ path: shot });
console.log(`FINAL_SCREENSHOT=${shot}`);
process.exit(0);
