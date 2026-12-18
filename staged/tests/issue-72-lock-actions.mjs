import { createRequire } from 'node:module';
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';

const require = createRequire(import.meta.url);
const { chromium } = require('playwright');
const root = resolve(import.meta.dirname, '..');
const page = await readFile(resolve(root, 'chain/board/prs.html'));
const lock = { locked: true };
const control = { run: 'a'.repeat(32) };
const requests = [];
const pr = { n: 1580, title: 'Locked pull request', author: 'Example', branch: 'feature/locked', base: 'main', head: 'a'.repeat(40),
  url: 'https://example.invalid/pull/1580', state: 'OPEN', draft: false, created: new Date().toISOString(), updated: new Date().toISOString(),
  checks: { ok: 1, fail: 0, wait: 0, skip: 0, items: [] }, merge: 'CLEAN', mergeable: 'MERGEABLE', review: '', labels: [], add: 12, rem: 3,
  nfiles: 1, ncommits: 1, files: [], commits: [], issues: [], thread: [], body: 'A test pull request.', chain: { status: 'running', round: 1 }, screens: null,
  tok: 0, usd: 0, ledger: [], lock, control };
const row = { n: pr.n, title: pr.title, author: pr.author, branch: pr.branch, draft: false, state: 'OPEN', merge: 'CLEAN', review: '', labels: [],
  at: pr.updated, add: 24, rem: 3, files: 1, ok: 1, fail: 0, wait: 0, chain: 'await-human', ui: true, tok: 0, usd: 0, lock, control };
const server = createServer(async (req, res) => {
  const send = (status, type, body) => { res.writeHead(status, { 'content-type': type }); res.end(body); };
  const path = new URL(req.url, 'http://localhost').pathname;
  if (path === '/prs') return send(200, 'text/html', page);
  if (path === '/cache.js') return send(200, 'text/javascript', (await readFile(resolve(root, 'chain/board/cache.js'), 'utf8')).replace('__BOARD_REPO_SCOPE__', '"owner/repo"'));
  if (path === '/actions.js') return send(200, 'text/javascript', await readFile(resolve(root, 'chain/board/actions.js')));
  if (path === '/api/actions') return send(200, 'application/json', '[]');
  if (path === '/runs.js') return send(200, 'text/javascript', await readFile(resolve(root, 'chain/board/runs.js')));
  if (path === '/repo.js') return send(200, 'text/javascript', await readFile(resolve(root, 'chain/board/repo.js')));
  if (path === `/api/pr/${pr.n}/control` && req.method === 'POST') {
    let body = ''; for await (const part of req) body += part;
    requests.push(JSON.parse(body));
    return send(200, 'application/json', JSON.stringify({ id: 'b'.repeat(32), status: 'queued' }));
  }
  if (path === `/api/pr/${pr.n}/control/${control.run}/${'b'.repeat(32)}`)
    return send(200, 'application/json', JSON.stringify({ status: 'completed', detail: 'verified' }));
  if (path === '/api/prs') return send(200, 'application/json', JSON.stringify({ state: 'open', prs: [row], age: 0 }));
  if (path === `/api/pr/${pr.n}`) return send(200, 'application/json', JSON.stringify(pr));
  if (path === `/api/pr/${pr.n}/runs`) return send(200, 'application/json', JSON.stringify({ runs: [] }));
  if (path === '/api/repo') return send(200, 'application/json', JSON.stringify({}));
  return send(404, 'text/plain', 'not found');
});
await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH || '/usr/bin/chromium', args: ['--disable-gpu', '--disable-dev-shm-usage'] });
try {
  const pg = await browser.newPage({ viewport: { width: 390, height: 844 } });
  pg.on('pageerror', error => console.log('page error:', error.message));
  await pg.goto(`http://127.0.0.1:${server.address().port}/prs`);
  await pg.locator('.row .s').filter({ hasText: 'Locked' }).waitFor();
  const phoneStatus = pg.locator('.row .s');
  if (await phoneStatus.evaluate(el => el.scrollWidth > el.clientWidth)) throw new Error('phone lock status is clipped');
  await pg.setViewportSize({ width: 1440, height: 900 });
  await pg.locator('.row').click();
  await pg.getByText('PR lock active', { exact: true }).waitFor();
  for (const name of ['Stop Now', 'Save Work And Stop', 'Custom Message']) {
    await pg.getByRole('button', { name, exact: true }).waitFor();
  }
  pg.once('dialog', dialog => dialog.accept('Please review the tests'));
  await pg.getByRole('button', { name: 'Custom Message', exact: true }).click();
  await pg.getByRole('status').getByText('completed: verified').waitFor();
  if (requests[0]?.action !== 'message' || requests[0]?.message !== 'Please review the tests') throw new Error('message was not sent');
  pg.once('dialog', dialog => dialog.accept());
  await pg.getByRole('button', { name: 'Stop Now', exact: true }).click();
  await pg.getByRole('status').getByText('completed: verified').waitFor();
  if (requests[1]?.action !== 'stop' || requests[1]?.confirmed !== true) throw new Error('stop was not confirmed');
  await pg.evaluate(() => { const realNow = Date.now; let offset = 0; Date.now = () => realNow() + (offset += 31000); });
  pg.once('dialog', dialog => dialog.accept());
  await pg.getByRole('button', { name: 'Save Work And Stop', exact: true }).click();
  await pg.getByRole('status').getByText(/Timed out waiting for confirmation/).waitFor();
  if (requests[2]?.action !== 'save') throw new Error('save was not sent');
  await pg.waitForTimeout(1000);
  await pg.locator('#det').getByText('Description').waitFor();
  if (process.env.SKIP_SCREENSHOT !== '1') {
    await pg.screenshot({ path: process.argv[2] || resolve(root, 'docs/images/pr-lock-actions.png') });
    console.log('issue-72 screenshot saved: pr-lock-actions.png');
  }
} finally {
  await browser.close();
  server.close();
}
