// Opens the standalone campaign editor for a campaign ID.
// Usage: node scripts/meta-ads/edit-campaign.mjs [campaignId]

import { chromium } from 'playwright';
import os from 'node:os';
import path from 'node:path';

const campaignId = process.argv[2] || '120252639767560627';
const shot = path.join(os.tmpdir(), 'meta-ads-campaign-editor.png');
const URL = `https://adsmanager.facebook.com/adsmanager/manage/campaigns/edit/standalone?act=1612414910426125&business_id=1611991997000422&global_scope_id=1611991997000422&selected_campaign_ids=${campaignId}`;

const browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
const page = browser
  .contexts()
  .flatMap((c) => c.pages())
  .find((p) => /adsmanager\.facebook\.com/.test(p.url()));
if (!page) throw new Error('Ads Manager page not found');

await page.bringToFront();
await page.goto(URL, { waitUntil: 'domcontentloaded', timeout: 90000 });
await page.waitForTimeout(9000);

console.log(`URL=${page.url()}`);
const body = await page.evaluate(() => document.body.innerText);
console.log('BODY_START');
console.log(body.replace(/\n{2,}/g, '\n').slice(0, 6000));
console.log('BODY_END');
await page.screenshot({ path: shot });
console.log(`SCREENSHOT=${shot}`);
process.exit(0);
