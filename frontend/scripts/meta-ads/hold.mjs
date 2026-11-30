// Launches the dedicated Meta Chrome and stays alive so the browser process
// is not cleaned up when the shell command returns. Run in the background.
// Usage: node scripts/meta-ads/hold.mjs

import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const PORT = 9222;
const PROFILE = path.join(process.env.LOCALAPPDATA || os.homedir(), 'WaCRM', 'meta-ads-profile');
const CHROME = process.env.META_CHROME || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const HEADLESS = process.env.META_HEADLESS === '1';
const LOG = path.join(os.tmpdir(), 'meta-ads-chrome.log');
const URL =
  'https://adsmanager.facebook.com/adsmanager/manage/campaigns?act=1612414910426125&business_id=1611991997000422&global_scope_id=1611991997000422';

async function cdpUp() {
  try {
    const res = await fetch(`http://127.0.0.1:${PORT}/json/version`, { signal: AbortSignal.timeout(1500) });
    return res.ok;
  } catch {
    return false;
  }
}

if (await cdpUp()) {
  console.log('ALREADY_RUNNING');
  process.exit(0);
}

if (!fs.existsSync(CHROME)) {
  console.error(`Chrome not found at ${CHROME}`);
  process.exit(1);
}

fs.mkdirSync(PROFILE, { recursive: true });
fs.writeFileSync(LOG, '');

const out = fs.openSync(LOG, 'a');
const child = spawn(
  CHROME,
  [
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${PROFILE}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-blink-features=AutomationControlled',
    ...(HEADLESS ? ['--headless=new', '--window-size=1920,1080'] : ['--start-maximized']),
    URL,
  ],
  { stdio: ['ignore', out, out] }
);

child.on('exit', (code, signal) => {
  console.log(`CHROME_EXIT code=${code} signal=${signal}`);
  process.exit(0);
});

for (let i = 0; i < 40; i++) {
  await new Promise((r) => setTimeout(r, 500));
  if (await cdpUp()) break;
}

if (!(await cdpUp())) {
  console.error('CDP port did not open.');
  console.error(fs.readFileSync(LOG, 'utf8').slice(-2000));
  process.exit(1);
}

console.log(`READY pid=${child.pid}`);
console.log(`LOG=${LOG}`);
// Keep the parent (and therefore Chrome) alive for the session.
setInterval(() => {}, 1 << 30);
