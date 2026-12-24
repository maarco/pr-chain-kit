"""The board distinguishes a pending list request from a successful empty response."""
import pathlib
import subprocess

root = pathlib.Path(__file__).resolve().parents[2]
probe = r'''
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
(async () => {
 for (const type of ['prs', 'issues']) {
  const html = fs.readFileSync('chain/board/' + type + '.html', 'utf8');
  const start = html.indexOf('function listHtml()');
  const end = html.indexOf(type === 'prs' ? 'function attn(' : 'function kv(', start);
  const els = {q:{value:''}, tools:{}, list:{}, meta:{}};
  let response, cacheWrites = 0, prefetches = 0;
  const ctx = {document:{querySelectorAll:()=>[]}, $:id=>els[id], P:{flt:{},sort:'updated'},
   prs:[], items:[], loaded:false, which:'open', sel:null, seen:{}, markSeen(){}, esc:s=>String(s),
   FLT:[], SORT:{updated:'Updated'}, BoardActions:{buttons:()=>''},
   BoardCache:{read:()=>null,from:()=> ' from today',write(){cacheWrites++},prefetch(){prefetches++}},
   fetch:async()=>({json:async()=>response})};
  vm.createContext(ctx);
  vm.runInContext(html.slice(start, end), ctx);
  ctx.listHtml();
  assert.match(els.list.innerHTML, /Loading/, type + ': pending response');
  response = {state:'open', age:0, [type]:[]};
  await ctx.loadList();
  assert.match(els.list.innerHTML, /No (open )?(pull requests|issues)/i, type + ': successful empty response');
  assert.equal(cacheWrites, 1, type + ': empty list cached');
  assert.equal(prefetches, 1, type + ': details prefetched');
  assert.doesNotMatch(els.list.innerHTML, /Loading/, type + ': empty response is no longer loading');
  await ctx.loadList();
  assert.doesNotMatch(els.list.innerHTML, /Loading/, type + ': repeated empty response');
  response = {state:'closed', age:0, [type]:[]};
  await ctx.loadList();
  assert.match(els.list.innerHTML, /No (open )?(pull requests|issues)/i, type + ': stale response ignored');
 }
 console.log('board empty lists: pending, empty, repeat and stale response: ok');
})().catch(e => {console.error(e); process.exitCode = 1});
'''
subprocess.run(["node", "-e", probe], cwd=root, check=True)
