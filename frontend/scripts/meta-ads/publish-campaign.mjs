// Publishes the currently open campaign editor draft.
// Usage: node scripts/meta-ads/publish-campaign.mjs

import { chromium } from 'playwright';
import os from 'node:os';
import path from 'node:path';

const shot = path.join(os.tmpdir(), 'meta-ads-publish.png');

const browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
const page = browser
  .contexts()
  .flatMap((c) => c.pages())
  .find((p) => /adsmanager\.facebook\.com\/adsmanager\/manage\/campaigns\/edit\/standalone/.test(p.url()));
if (!page) throw new Error('Campaign editor page not found');

const name = await page.locator('input[placeholder="Enter your campaign name here..."]').inputValue();
console.log(`NAME_IN_EDITOR=${name}`);

const publish = page.getByRole('button', { name: 'Publish', exact: true });
console.log(`PUBLISH_BUTTONS=${await publish.count()}`);
await publish.first().click();
await page.waitForTimeout(3000);

const dialog = page.getByRole('dialog');
if (await dialog.count()) {
  const dialogPublish = dialog.getByRole('button', { name: 'Publish', exact: true });
  if (await dialogPublish.count()) {
    console.log('CONFIRM_DIALOG');
    await dialogPublish.first().click();
  }
}

await page.waitForTimeout(12000);
console.log(`URL=${page.url()}`);
const body = await page.evaluate(() => document.body.innerText);
console.log('BODY_TAIL_START');
console.log(body.replace(/\n{2,}/g, '\n').slice(-3000));
console.log('BODY_TAIL_END');
await page.screenshot({ path: shot });
console.log(`SCREENSHOT=${shot}`);
process.exit(0);
