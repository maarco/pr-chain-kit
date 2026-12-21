import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(fileURLToPath(new URL('..', import.meta.url)));
const page = readFileSync(join(root, 'chain/board/spend.html'), 'utf8');
const screenshot = join(root, 'docs/images/84-compute-spend.png');
const fixture = {
  compute_enabled: true, today: 1250, usd_today: 0.12, compute_usd_today: 0.04, compute_unknown_today: 0,
  since: '2026-11-29', total: 1250, usd: 0.12, compute_usd: 0.05, compute_unknown: 1,
  days: [], models: [], rates: {}, rates_at: '', unpriced: 0, runs: 1, unlinked: 1,
  prs: [{ n: 84, title: 'Compute cost example', state: 'OPEN', chain: 'READY', issues: [], tok: 1250,
    today: 1250, usd: 0.12, usd_today: 0.12, compute_unknown: 1, compute_runs: 2,
    compute_stages: [{ role: 'review', instance_type: 'small', secs: 120, storage_gb: 80, compute_usd: 0.05 }],
    unpriced: 0, runs: 1, missing: 0, last: '2026-11-30T10:00:00', models: { fixture: [1250, 0.12] } }],
  issues: [],
};
const staged = page.replace('load();setInterval(load,30000);', `D=${JSON.stringify(fixture)};paint();`)
  .replace('<script src="/repo.js" defer></script>', '');
if (staged === page) throw new Error('Spend page proof injection point changed');
const temp = mkdtempSync(join(tmpdir(), 'issue-84-spend-'));
mkdirSync(join(root, 'docs/images'), { recursive: true });
try {
  const html = join(temp, 'spend.html');
  writeFileSync(html, staged);
  execFileSync(process.env.CHROMIUM || 'chromium', [
    '--headless', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
    '--hide-scrollbars', '--window-size=1440,900', `--screenshot=${screenshot}`, `file://${html}`,
  ], { stdio: 'ignore' });
} finally {
  rmSync(temp, { recursive: true, force: true });
}
console.log('PASS screenshot: docs/images/84-compute-spend.png');
