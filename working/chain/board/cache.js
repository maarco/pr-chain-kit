/* Per-tab, per-repository cache. Storage is best effort; memory remains usable when it is full. */
window.BoardCache = (() => {
 const scope = __BOARD_REPO_SCOPE__, mem = new Map(), pending = new Map(), versions = new Map();
 const key = k => 'pr-chain.cache.' + scope + '.' + k;
 function read(k) { if (mem.has(k)) return mem.get(k); try { const v=JSON.parse(sessionStorage.getItem(key(k))); if(v){mem.set(k,v);return v} } catch(_) {} return null }
 function write(k,v) { if(!v || v.error) return; mem.set(k,v); try { sessionStorage.setItem(key(k),JSON.stringify(v)) } catch(_) {} }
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
 return {read,write,load,prefetch};
})();
