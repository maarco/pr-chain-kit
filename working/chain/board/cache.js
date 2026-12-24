/* Per-tab, per-repository cache. Storage is best effort; memory remains usable when it is full. */
window.BoardCache = (() => {
 const scope = __BOARD_REPO_SCOPE__, mem = new Map(), pending = new Map(), versions = new Map();
 const key = k => 'pr-chain.cache.' + scope + '.' + k;
 function read(k) { if (mem.has(k)) return mem.get(k); try { const v=JSON.parse(sessionStorage.getItem(key(k))); if(v){mem.set(k,v);return v} } catch(_) {} return null }
 /* The time a value was read lives beside it, not in it: details that did not change must stay equal. `age` is the server's own cache. */
 function write(k,v) { if(!v || v.error) return; const at=Date.now()-(v.age||0)*1000; mem.set(k,v); mem.set(k+'.at',at);
  try { sessionStorage.setItem(key(k),JSON.stringify(v)); sessionStorage.setItem(key(k+'.at'),at) } catch(_) {} }
 /* " from 5:03 PM", with the date when that was another day, " from today" when the time is unknown. */
 function from(k) { const at=read(k+'.at'); if(!at) return ' from today'; const d=new Date(at);
  return ' from '+(d.toDateString()===new Date().toDateString()?'':d.toLocaleDateString([],{month:'short',day:'numeric'})+', ')+d.toLocaleTimeString([],{hour:'numeric',minute:'2-digit'}) }
 async function load(k,url,fresh=false) {
  if(!fresh && pending.has(k)) return pending.get(k);
  const version=(versions.get(k)||0)+1; versions.set(k,version);
  const task=(async()=>{ const response=await fetch(url); if(!response.ok) throw Error('request failed'); const value=await response.json();
   if(value.error) throw Error(value.error); if(versions.get(k)!==version) throw Error('superseded'); write(k,value); return value })();
  pending.set(k,task); try{return await task}finally{if(pending.get(k)===task)pending.delete(k)}
 }
 function prefetch(kind,ids) { let next=0; const todo=ids.filter(n=>!read(kind+':'+n));
  async function worker(){while(next<todo.length){const n=todo[next++];try{await load(kind+':'+n,'/api/'+kind+'/'+n)}catch(_){}}}
  for(let i=0;i<Math.min(4,todo.length);i++)worker();
 }
 return {read,write,from,load,prefetch};
})();
