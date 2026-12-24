/* Buttons execute only named built-ins or commands explicitly configured on the server. */
window.BoardActions = (() => {
 let actions=[];
 const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const icons={
  run:'<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="6 3 20 12 6 21 6 3"/></svg>',
  land:'<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14"/><path d="m19 12-7 7-7-7"/></svg>',
  accept:'<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>',
  build:'<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14"/><path d="M5 12h14"/></svg>'
 };
 async function load(refresh){try{const r=await fetch('/api/actions');actions=await r.json();if(refresh)refresh()}catch(_){}}
 function buttons(scope,n){return actions.filter(a=>a.scope===scope).map(a=>{
  const icon=scope==='global'?'':(icons[a.id]||'');
  return `<button type="button" class="board-action" data-action="${esc(a.id)}"${n?` data-number="${Number(n)}"`:''} aria-label="${esc(a.label)}" title="${esc(a.label+': '+a.help)}">${icon}<span>${esc(a.label)}</span></button>`
 }).join('')}
 function show(text){let el=document.getElementById('action-result');if(!el){el=document.createElement('div');el.id='action-result';el.setAttribute('role','status');el.title='Click to dismiss';el.onclick=()=>{el.hidden=true};document.body.append(el)}el.textContent=text;el.hidden=false}
 async function click(e){const b=e.target.closest('[data-action]');if(!b)return;e.stopPropagation();e.preventDefault();
  const a=actions.find(x=>x.id===b.dataset.action),n=b.dataset.number?Number(b.dataset.number):null;if(!a)return;
  if(a.id!=='pick'&&!confirm(`${a.label}${n?' #'+n:''}? ${a.help}`))return;
  b.disabled=true;show(`${a.label}: starting…`);
  try{const r=await fetch('/api/actions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:a.id,number:n})}),j=await r.json();if(!r.ok||j.error)throw Error(j.error||'could not start');show(`${a.label}: running…`);
   while(true){await new Promise(resolve=>setTimeout(resolve,1000));const s=await (await fetch('/api/actions/'+j.id)).json();if(s.error)throw Error(s.error);if(s.status!=='running'){show(`${a.label}: ${s.status}${s.exit_code==null?'':' (exit '+s.exit_code+')'}\n${s.output||''}`);break}}
  }catch(err){show(`${a.label}: ${err.message}`)}finally{b.disabled=false}
 }
 document.addEventListener('click',click);
 return {load,buttons};
})();
