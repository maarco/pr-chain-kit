// Exercise the config page against a failed request and a successful retry.
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import assert from 'node:assert/strict';

let requests = 0;
const config = {running: {chains: 0, agents: 0}, threads: 1, models: {}, named: {}, profiles: [], prompts: []};
const server = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname === '/api/config') {
    requests++;
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify(requests === 1 || url.searchParams.has('fail') ? {error: 'Config unavailable'} : config));
  } else if (url.pathname.startsWith('/api/')) {
    res.setHeader('Content-Type', 'application/json');
    res.end('{}');
  } else {
    const file = url.pathname === '/config' ? 'config.html' : url.pathname.slice(1);
    if (!/^(config\.html|repo\.js|upgrade\.js)$/.test(file)) { res.writeHead(404).end(); return; }
    try {
      let data = await readFile(new URL('../chain/board/' + file, import.meta.url), 'utf8');
      if (file === 'config.html' && !url.searchParams.has('proof')) {
        data += `<script>setTimeout(() => {
          const error = document.querySelector('#config-error');
          if (!error || !error.textContent.includes('Config unavailable')) { document.body.dataset.result = 'missing error'; return; }
          const retry = document.querySelector('#config-retry');
          if (!retry) { document.body.dataset.result = 'missing retry'; return; }
          retry.click();
          setTimeout(() => { document.body.dataset.result = document.querySelector('#stages select') && error.hidden ? 'passed' : 'retry failed'; }, 500);
        }, 500)</script>`;
      }
      res.end(data);
    } catch { res.writeHead(404).end(); }
  }
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
async function browser(args) {
  const child = spawn(process.env.CHROMIUM || 'chromium', ['--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900', '--force-dark-mode', '--virtual-time-budget=3000', ...args], {stdio: ['ignore', 'pipe', 'ignore']});
  let output = '';
  child.stdout.on('data', chunk => { output += chunk; });
  const code = await new Promise((resolve, reject) => { child.on('error', reject); child.on('exit', resolve); });
  if (code !== 0) throw new Error(`Chromium exited with ${code}`);
  return output;
}
try {
  const base = `http://127.0.0.1:${server.address().port}`;
  const output = await browser(['--dump-dom', `${base}/config`]);
  assert.ok(output.includes('data-result="passed"'), 'config error and retry should work');
  requests = 0;
  await browser(['--screenshot=config-error-desktop-dark.png', `${base}/config?proof`]);
  console.log('config error and retry: passed; saved config-error-desktop-dark.png');
} finally { server.close(); }
