import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';

const root = process.cwd();
const api = {
  today: 0, today_usd: 0, total: 640000, usd: 0, usd_today: 0, since: '2026-11-30',
  days: [], models: [], prs: [], unpriced: 1, runs: 1, unlinked: 0, rates: {}, rates_at: '',
  issues: [{
    n: 73, title: 'Per-issue spend budget', state: 'OPEN', tok: 640000, today: 0, usd: 0,
    actual_usd: null, prs: [], build: 640000, unpriced: 1, budget: { size: 'large', kind: 'estimate', usd: 25, tokens: 1250000 },
  }],
  budget_summary: { open_issues: 1, estimated_usd: 25, actual_usd: null },
};

const server = createServer(async (req, res) => {
  if (req.url === '/api/spend') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(api));
    return;
  }
  const file = req.url === '/spend' || req.url === '/' ? 'chain/board/spend.html' : `chain/board/${req.url.slice(1)}`;
  try {
    const body = await readFile(resolve(root, file));
    res.writeHead(200, { 'content-type': file.endsWith('.js') ? 'text/javascript' : 'text/html' });
    res.end(body);
  } catch {
    res.writeHead(404);
    res.end('not found');
  }
});

await new Promise((done) => server.listen(0, '127.0.0.1', done));
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.goto(`http://127.0.0.1:${server.address().port}/spend`, { waitUntil: 'load' });
  await page.getByText('unknown/$25.00').waitFor();
  await page.screenshot({ path: 'docs/images/issue-73-spend-budget.png', fullPage: true });
  console.log('saved docs/images/issue-73-spend-budget.png');
} finally {
  await browser.close();
  server.close();
}
