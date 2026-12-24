// Render the board with a successful empty response; no running stack is needed.
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {spawn} from 'node:child_process';

const server = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname === '/api/prs') {
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({state: url.searchParams.get('state'), prs: [], age: 0}));
  } else if (url.pathname.startsWith('/api/')) {
    res.setHeader('Content-Type', 'application/json');
    res.end('{}');
  } else {
    const file = url.pathname === '/prs' ? 'prs.html' : url.pathname.slice(1);
    if (!/^(prs\.html|runs\.js|repo\.js|upgrade\.js)$/.test(file)) { res.writeHead(404).end(); return; }
    try { res.end(await readFile(new URL('../chain/board/' + file, import.meta.url))); }
    catch { res.writeHead(404).end(); }
  }
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
try {
  const port = server.address().port;
  const browser = spawn(process.env.CHROMIUM || 'chromium', [
    '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900',
    '--force-dark-mode', '--virtual-time-budget=3000', '--screenshot=empty-pull-requests.png',
    `http://127.0.0.1:${port}/prs`,
  ], {stdio: 'ignore'});
  const code = await new Promise((resolve, reject) => { browser.on('error', reject); browser.on('exit', resolve); });
  if (code !== 0) throw new Error(`Chromium exited with ${code}`);
  console.log('Saved empty-pull-requests.png');
} finally { server.close(); }
