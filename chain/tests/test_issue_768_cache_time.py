"""The board names the time its cached data was read while it loads the new one (#768)."""
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
PROBE = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const [root, kind] = process.argv.slice(1), one = kind === 'prs' ? 'pr' : 'issue';
let now = new Date(2026, 11, 23, 17, 10).getTime();
class Clock extends Date { constructor(...a) { a.length ? super(...a) : super(now) } static now() { return now } }
const time = t => new Date(t).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
const day = t => new Date(t).toLocaleDateString([], {month: 'short', day: 'numeric'});
const storage = new Map();
const tab = () => { const ctx = {window: {}, Date: Clock, fetch: async () => ({ok: true, json: async () => ({n: 7})}),
    sessionStorage: {getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v)}};
  vm.runInNewContext(fs.readFileSync(root + '/chain/board/cache.js', 'utf8').replace('__BOARD_REPO_SCOPE__', '"owner/repo"'), ctx);
  return ctx.window.BoardCache };
const html = fs.readFileSync(root + '/chain/board/' + kind + '.html', 'utf8');
const shown = async (cache, name, reply, response={error: 'stop here'}, empty=false) => {   // the message while the request runs, and after its answer
  const texts = [], meta = {set textContent(v) { texts.push(v) }, set innerHTML(v) { texts.push(v) }};
  const el = {scrollTop: 0, classList: {add() {}, remove() {}}, offsetWidth: 0};
  const start = html.indexOf('async function ' + name + '('), end = html.indexOf('\nfunction ', start);
  await new Function('$', 'BoardCache', 'fetch', 'Runs', 'redraws', 'empty', `let listStarted=0,listApplied=0,which='open',sel=7,det={n:7},prs=empty?[]:[1],items=empty?[]:[1],detailLoadSequence=0,detailRefreshTimer=null;
    const esc=String,markSeen=()=>{},redraw=()=>{},listHtml=()=>{},clearDetailRefresh=()=>{detailRefreshTimer=null},scheduleDetailRefresh=()=>{};listHtml.loaded=true;const detHtml=()=>redraws.push(1);
    ${html.slice(start, end)}; return ${name}()`)(id => id === 'meta' ? meta : el, {...cache, prefetch() {}, ...(reply || {})},
    async () => ({json: async () => response}), {load() {}}, shown.redraws = [], empty);
  return texts };
(async () => {
  const cache = tab(), list = kind + ':list:open', detail = one + ':7';
  assert.deepEqual((await shown(cache, 'loadList'))[0], 'Showing cached list from today while updating…', 'unknown list time: today');
  assert.deepEqual((await shown(tab(), 'loadList', undefined, undefined, true))[0], 'Showing cached list from today while updating…', 'empty cached list with unknown time: today');
  const missing = {load: async () => { throw Error('request failed') }};
  assert.equal((await shown(tab(), 'loadDet', missing)).at(-1), 'Showing cached details from today · refresh failed');

  cache.write(list, {state: 'open', [kind]: [], age: 420});   // GitHub was read 7 minutes before the server answered
  cache.write(detail, {n: 7});
  const read = now - 420e3, saved = now;
  now += 5 * 60e3;
  assert.equal((await shown(cache, 'loadList', undefined, undefined, true))[0], `Showing cached list from ${time(read)} while updating…`);
  const texts = await shown(cache, 'loadDet', undefined, {n: 7});
  assert.equal(texts[0], `Showing cached details from ${time(saved)} · updating…`);
  assert.equal(texts.at(-1), 'Details updated just now', 'identical detail request succeeded');
  assert.equal(shown.redraws.length, 0, 'the same details are not drawn again because of the time');

  const failed = {load: async () => { throw Error('request failed') }};
  assert.equal((await shown(tab(), 'loadDet', failed)).at(-1), `Showing cached details from ${time(now)} · refresh failed`);

  now += 86400e3;   // the tab slept until the next day; a reload reads the time from the tab's storage
  assert.equal((await shown(tab(), 'loadList'))[0], `Showing cached list from ${day(read)}, ${time(read)} while updating…`);
  console.log(kind + ' cache time: ok');
})().catch(e => { console.error(e); process.exitCode = 1 });
"""

for kind in ("prs", "issues"):
    subprocess.run(["node", "-e", PROBE, str(ROOT), kind], check=True)
