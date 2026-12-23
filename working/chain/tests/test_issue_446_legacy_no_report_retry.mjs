import fs from 'node:fs';

const page = fs.readFileSync(new URL('../board/issues.html', import.meta.url), 'utf8');
const attentionSource = page.slice(page.indexOf('function issueAttn(d)'), page.indexOf('function detHtml()'));
const issueAttn = new Function('esc', 'since', `${attentionSource}; return issueAttn;`)(
  value => String(value), value => String(value),
);
const box = issueAttn({
  n: 77,
  state: 'OPEN',
  labels: [],
  chain: {
    status: 'BUILD-FAILED',
    why: 'builder said: NO-REPORT',
    updated: '2026-12-16T00:00:00',
    retry: {
      auto_retry: true,
      on_issue_edit: false,
      on_main_change: false,
      main_change_hours: null,
      retries_left: null,
      cooldown_seconds: 420,
    },
  },
});

if (!box.includes('The chain can retry this issue automatically after the 7 minute launch cooldown.')) {
  throw new Error(`legacy no-report detail omits its automatic retry: ${box}`);
}
if (!box.includes('pr-chain issue 77')) {
  throw new Error('legacy no-report detail omits its manual retry command');
}

const migratedBox = issueAttn({
  n: 78,
  state: 'OPEN',
  labels: [],
  chain: {
    status: 'BUILD-ERROR',
    why: 'builder said: NO-REPORT',
    updated: '2026-12-16T00:00:00',
    retry: {auto_retry: true, cooldown_seconds: 420},
  },
});
if (!migratedBox.includes('The chain can retry this issue automatically after the 7 minute launch cooldown.')) {
  throw new Error(`migrated no-report detail omits its automatic retry: ${migratedBox}`);
}

console.log('PASS: legacy no-report detail explains the launch retry cooldown');
