"""Empty GitHub lists settle after loading, including when switching states."""
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
PROBE = r"""
const fs = require('fs');
const assert = require('assert');
const kind = process.argv[2];
const html = fs.readFileSync(process.argv[1], 'utf8');
const start = html.indexOf('function listHtml(){');
const end = html.indexOf('\nfunction ', html.indexOf('async function loadList(', start));
const code = html.slice(start, end);
const switchLine = html.match(/\$\('sw'\)\.onclick=.*;/)[0];
const elements = Object.fromEntries(['q','tools','list','meta','sw'].map(id => [id, {value:'', innerHTML:'', textContent:''}]));
const $ = id => elements[id];
const document = {querySelectorAll: () => []};
const P = {sort:'updated', flt:{}, which:'open'};
const seen = {}, FLT = [], SORT = {updated:'Updated'};
const esc = s => String(s), markSeen = () => {}, save = () => {};
let cacheWrites = 0, prefetches = 0;
const BoardActions = {buttons: () => ''};
const BoardCache = {read: () => null, from: () => ' from today', write(){cacheWrites++},prefetch(){prefetches++}};
let which = 'open', prs = [], items = [], sel = null;
let pending = [];
const fetch = () => new Promise(resolve => pending.push(resolve));
function reply(data) { pending.shift()({json: async () => data}); }
const api = new Function('$','document','P','seen','FLT','SORT','esc','markSeen','save','fetch','BoardCache','BoardActions',
  `let which='open', prs=[], items=[], sel=null; ${code}\n${switchLine}
   return {listHtml, loadList, switchTo: s => $('sw').onclick({target:{dataset:{s}}})};`)
  ($,document,P,seen,FLT,SORT,esc,markSeen,save,fetch,BoardCache,BoardActions);
(async () => {
  api.listHtml();
  assert.match(elements.list.innerHTML, /Loading/);
  const first = api.loadList();
  reply({state:'open', [kind]:[], age:0});
  await first;
  assert.match(elements.list.innerHTML, kind === 'prs' ? /No open pull requests/ : /No open issues/);
  assert.equal(cacheWrites, 1, kind + ': empty list cached');
  assert.equal(prefetches, 1, kind + ': details prefetched');
  const again = api.loadList();
  reply({state:'open', [kind]:[], age:0});
  await again;
  assert.doesNotMatch(elements.list.innerHTML, /Loading/);
  api.switchTo('closed');
  assert.match(elements.list.innerHTML, /Loading/);
  reply({state:'closed', [kind]:[], age:0});
  await new Promise(resolve => setImmediate(resolve));
  assert.match(elements.list.innerHTML, kind === 'prs' ? /No closed pull requests/ : /No closed issues/);
  console.log(kind + ' empty list: ok');
})().catch(e => { console.error(e); process.exitCode = 1; });
"""

for kind in ("prs", "issues"):
    subprocess.run(["node", "-e", PROBE, str(ROOT / "chain/board" / f"{kind}.html"), kind], check=True)
