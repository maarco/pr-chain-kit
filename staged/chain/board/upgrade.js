// Managed release upgrade banner, confirmation dialog, and breaking-change config migration wizard.
(() => {
  if (window.__prChainUpgrade) return;
  // "updated" stays as the status after every finished upgrade, so it means "still restarting" only while this board
  // runs an older release than the installed one (#323).
  const awaitingRestart = d => Boolean(d && (d.restart_pending || d.status === 'activating'
    || (d.status === 'updated' && d.running_version && d.installed_version && d.running_version !== d.installed_version)));
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const style = document.createElement('style');
  style.textContent = `
#upgrade-banner{display:none;margin:0 0 10px;padding:9px 12px;border-radius:var(--r,0.625rem);background:var(--card,oklch(0.185 0 0));color:var(--fg,oklch(0.985 0 0));font:12px/1.45 var(--sans,system-ui,sans-serif);gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}
#upgrade-banner.show{display:flex}
#upgrade-banner .ub-txt{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;min-width:0;overflow-wrap:anywhere}
#upgrade-banner .ub-tag{font:600 10.5px var(--mono,monospace);letter-spacing:.08em;text-transform:uppercase;color:var(--hi,#78be21)}
#upgrade-banner.warn .ub-tag{color:var(--warn,oklch(0.769 0.188 70.08))}
#upgrade-banner.bad .ub-tag{color:var(--bad,oklch(0.704 0.191 22.216))}
#upgrade-banner .ub-sub{color:var(--muted,oklch(0.62 0 0));font-size:11.5px}
#upgrade-banner .ub-act{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
#upgrade-banner button,#upgrade-dialog button{background:none;border:0;padding:4px 8px;border-radius:6px;font:500 11.5px var(--sans,system-ui,sans-serif);color:var(--muted,oklch(0.62 0 0));cursor:pointer}
#upgrade-banner button:hover,#upgrade-dialog button:hover{color:var(--fg,oklch(0.985 0 0));background:var(--raise,oklch(0.269 0 0))}
#upgrade-banner button.primary,#upgrade-dialog button.primary{background:var(--hi,#78be21);color:var(--bg,oklch(0.145 0 0));font-weight:600;padding:5px 12px}
#upgrade-banner button.primary:hover,#upgrade-dialog button.primary:hover{filter:brightness(1.08)}
#upgrade-banner button:disabled,#upgrade-dialog button:disabled{opacity:.45;cursor:default;pointer-events:none}
#upgrade-dialog{border:0;padding:0;border-radius:var(--r,0.625rem);background:var(--card,oklch(0.185 0 0));color:var(--fg,oklch(0.985 0 0));width:min(680px,calc(100vw - 24px));max-height:calc(100dvh - 32px);font:12.5px/1.5 var(--sans,system-ui,sans-serif);box-shadow:0 20px 60px oklch(0 0 0 / .6)}
#upgrade-dialog[open]{display:flex;flex-direction:column}
#upgrade-dialog:modal{overscroll-behavior:contain}
#upgrade-dialog::backdrop{overflow:hidden;overscroll-behavior:contain;background:oklch(0 0 0 / .68)}
.ud-hd{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;padding:16px 18px 10px}
.ud-hd h1{margin:0;font-size:16px;font-weight:600;letter-spacing:-.01em;line-height:1.3}
.ud-sub{margin:4px 0 0;color:var(--muted,oklch(0.62 0 0));font-size:11.5px}
.ud-body{padding:6px 18px 14px;overflow-y:auto;display:flex;flex-direction:column;gap:14px;min-height:0}
.ud-sec h2{margin:0 0 8px;font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:var(--faint,oklch(0.44 0 0));font-weight:500}
.ud-note{margin:0;color:var(--mid,oklch(0.82 0 0));font-size:12px}
.ud-list{margin:0;padding-left:18px;color:var(--mid,oklch(0.82 0 0));display:flex;flex-direction:column;gap:4px}
.ud-item{background:var(--well,oklch(0.165 0 0));border-radius:6px;padding:10px 12px;display:flex;flex-direction:column;gap:6px}
.ud-item .ud-it{font-weight:600;color:var(--fg,oklch(0.985 0 0))}
.ud-item .ud-id{font-size:11.5px;color:var(--muted,oklch(0.62 0 0));overflow-wrap:anywhere}
.ud-item .ud-meta{font:11px var(--mono,monospace);color:var(--faint,oklch(0.44 0 0));overflow-wrap:anywhere}
.ud-item label{display:flex;flex-direction:column;gap:4px;font-size:11.5px;color:var(--mid,oklch(0.82 0 0))}
.ud-item input,.ud-item select,.ud-item textarea{background:var(--bg,oklch(0.145 0 0));border:0;border-radius:6px;color:var(--fg,oklch(0.985 0 0));font:12px var(--mono,monospace);padding:6px 9px;width:100%}
.ud-item input[type=checkbox]{width:auto;accent-color:var(--hi,#78be21)}
.ud-item .ud-chk{flex-direction:row;align-items:center;gap:8px}
.ud-item .ud-err{color:var(--bad,oklch(0.704 0.191 22.216));font-size:11px}
.ud-diff{margin:0;padding:10px;border-radius:6px;background:var(--bg,oklch(0.145 0 0));color:var(--mid,oklch(0.82 0 0));font:11px/1.5 var(--mono,monospace);overflow-x:auto;white-space:pre-wrap;word-break:break-word;max-height:200px}
.ud-errbox{color:var(--bad,oklch(0.704 0.191 22.216));font:11.5px var(--mono,monospace);overflow-wrap:anywhere}
.ud-ft{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:10px 18px 14px;flex-wrap:wrap}
.ud-guard{font-size:11px;color:var(--warn,oklch(0.769 0.188 70.08));visibility:hidden;min-height:1.4em}
.ud-guard.show{visibility:visible}
.ud-btns{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-left:auto}
@media(max-width:520px){#upgrade-dialog{width:calc(100vw - 16px)}.ud-hd,.ud-body,.ud-ft{padding-left:14px;padding-right:14px}}
`;
  document.head.append(style);

  const banner = document.createElement('section');
  banner.id = 'upgrade-banner';
  banner.setAttribute('aria-label', 'Software updates');
  const anchor = document.querySelector('#repotitle') || document.querySelector('.top');
  if (anchor) {
    anchor.after(banner);
  } else if (document.body) {
    document.body.prepend ? document.body.prepend(banner) : document.body.append(banner);
  }

  const dialog = document.createElement('dialog');
  dialog.id = 'upgrade-dialog';
  dialog.setAttribute('aria-labelledby', 'upgrade-dialog-title');
  document.body.append(dialog);

  let state = null;
  let dirty = false;
  let pendingDiscard = false;
  let busy = false;
  let pollTimer = null;
  let fastPoll = false;
  let sawRestart = false;
  let fieldValues = {};
  let rawTomlDraft = null;
  let lastPreview = null;
  let submitError = '';

  const dismissKey = ver => `pr-chain:upgrade-dismiss:${ver || ''}`;
  const seenPromptKey = ver => `pr-chain:upgrade-prompted:${ver || ''}`;

  function schedulePoll(fast) {
    if (pollTimer && fastPoll === fast) return;
    if (pollTimer) clearInterval(pollTimer);
    fastPoll = fast;
    pollTimer = setInterval(refresh, fast ? 2000 : 30000);
  }

  function initFieldValues(d) {
    const mig = (d && d.migration) || {};
    const next = {};
    for (const ch of mig.changes || []) {
      if (ch.kind === 'remove') continue;
      const val = ch.suggested_value !== undefined && ch.suggested_value !== null ? ch.suggested_value : (ch.default ?? '');
      next[ch.id] = val;
    }
    for (const f of mig.features || []) {
      const val = f.current_value !== undefined && f.current_value !== null ? f.current_value : (f.default ?? '');
      next[f.id] = val;
    }
    fieldValues = next;
    rawTomlDraft = null;
    lastPreview = null;
    dirty = false;
    pendingDiscard = false;
    submitError = '';
  }

  function renderBanner(d) {
    if (!d || !d.managed) {
      banner.className = '';
      banner.innerHTML = '';
      return;
    }
    const st = d.status || '';
    const ver = d.available_version || d.staged_version || '';
    const cur = d.running_version || d.installed_version || '';
    const dismissed = ver && sessionStorage.getItem(dismissKey(ver)) === '1';

    if (awaitingRestart(d)) {
      banner.className = 'show';
      banner.innerHTML = `<div class="ub-txt"><span class="ub-tag">Upgrading</span><span>${st === 'activating' ? `Activating ${esc(ver)}` : `Upgraded to ${esc(d.installed_version || ver)}`}</span><span class="ub-sub">Waiting for board restart…</span></div>`;
      return;
    }
    if (st === 'draining') {
      const n = Number(d.active_chains || 0);
      const request = d.upgrade_request || {};
      const repoSlug = typeof request.repo_slug === 'string' ? request.repo_slug : '';
      const loops = (Array.isArray(d.loops) ? d.loops : []).filter(loop =>
        !repoSlug || String(loop.slug || '').toLowerCase() === repoSlug.toLowerCase());
      const waiting = loops.map(loop => {
        const count = Math.max(0, Number(loop.active_chains || 0));
        const prs = (Array.isArray(loop.pr) ? loop.pr : []).filter(pr => Number.isSafeInteger(pr) && pr > 0);
        const ids = prs.map(pr => `PR #${pr}`).join(', ');
        return `${loop.slug || repoSlug || 'loop'} (${ids ? `${ids}; ` : ''}${count} active chain${count === 1 ? '' : 's'})`;
      });
      const elapsed = Math.max(0, Math.floor(Date.now() / 1000 - Number(request.requested_at || Date.now() / 1000)));
      const minutes = Math.floor(elapsed / 60);
      const elapsedTxt = minutes ? `${minutes} min elapsed` : 'less than 1 min elapsed';
      const detail = waiting.length ? `Waiting on ${waiting.join(', ')}`
        : `Waiting on ${repoSlug || 'managed loops'} (${n} active chain${n === 1 ? '' : 's'})`;
      banner.className = 'show warn';
      banner.innerHTML = `<div class="ub-txt"><span class="ub-tag">Draining</span><span>Upgrade to ${esc(ver)} queued</span><span class="ub-sub">${esc(detail)} · ${esc(elapsedTxt)}</span></div>`
        + `<div class="ub-act"><button type="button" id="ub-cancel">Cancel Drain</button></div>`;
      const cbtn = banner.querySelector('#ub-cancel');
      if (cbtn) cbtn.addEventListener('click', () => cancelDrain());
      return;
    }
    if (st === 'needs-migration') {
      banner.className = 'show warn';
      banner.innerHTML = `<div class="ub-txt"><span class="ub-tag">Breaking Upgrade</span><span>${esc(cur)} → ${esc(ver)} requires config changes</span>${d.summary ? `<span class="ub-sub">${esc(d.summary)}</span>` : ''}</div>`
        + `<div class="ub-act"><button type="button" class="primary" id="ub-open">Configure &amp; Upgrade</button></div>`;
      const obtn = banner.querySelector('#ub-open');
      if (obtn) obtn.addEventListener('click', () => open());
      return;
    }
    if (st === 'available' && ver && !dismissed) {
      banner.className = 'show';
      banner.innerHTML = `<div class="ub-txt"><span class="ub-tag">Update Available</span><span>${esc(cur)} → ${esc(ver)}</span>${d.summary ? `<span class="ub-sub">${esc(d.summary)}</span>` : ''}</div>`
        + `<div class="ub-act"><button type="button" class="primary" id="ub-open">Upgrade</button><button type="button" id="ub-dismiss">Later</button></div>`;
      const obtn = banner.querySelector('#ub-open');
      if (obtn) obtn.addEventListener('click', () => open());
      const dbtn = banner.querySelector('#ub-dismiss');
      if (dbtn) dbtn.addEventListener('click', () => { sessionStorage.setItem(dismissKey(ver), '1'); renderBanner(state); });
      return;
    }
    if (st === 'error' && d.error) {
      banner.className = 'show bad';
      banner.innerHTML = `<div class="ub-txt"><span class="ub-tag">Update Error</span><span>${esc(d.error)}</span></div>`
        + `<div class="ub-act"><button type="button" id="ub-retry">Check Again</button></div>`;
      const rbtn = banner.querySelector('#ub-retry');
      if (rbtn) rbtn.addEventListener('click', () => checkNow());
      return;
    }
    banner.className = '';
    banner.innerHTML = '';
  }

  function fieldControlHtml(item, val, err) {
    const id = `upg-f-${esc(item.id)}`;
    const kind = item.type || 'string';
    let ctl = '';
    if (kind === 'select' && Array.isArray(item.options) && item.options.length) {
      ctl = `<select id="${id}" data-fid="${esc(item.id)}">${item.options.map(o => `<option value="${esc(o)}"${String(val) === String(o) ? ' selected' : ''}>${esc(o)}</option>`).join('')}</select>`;
    } else if (kind === 'boolean') {
      ctl = `<label class="ud-chk"><input id="${id}" type="checkbox" data-fid="${esc(item.id)}"${val === true || val === 'true' ? ' checked' : ''}><span>Enable ${esc(item.key || item.title)}</span></label>`;
    } else if (kind === 'number') {
      ctl = `<input id="${id}" type="number" step="any" data-fid="${esc(item.id)}" value="${esc(val ?? '')}">`;
    } else if (kind === 'list') {
      const txt = Array.isArray(val) ? val.join(', ') : String(val ?? '');
      ctl = `<input id="${id}" type="text" data-fid="${esc(item.id)}" value="${esc(txt)}" placeholder="comma-separated values">`;
    } else {
      ctl = `<input id="${id}" type="text" data-fid="${esc(item.id)}" value="${esc(val ?? '')}">`;
    }
    const cur = item.current_value !== undefined && item.current_value !== null ? `<div class="ud-meta">Current: ${esc(JSON.stringify(item.current_value))}</div>` : '';
    const keyLine = item.old_key && item.key ? `<div class="ud-meta">${esc(item.old_key)} → ${esc(item.key)}</div>` : (item.key ? `<div class="ud-meta">${esc(item.key)}</div>` : '');
    return `<div class="ud-item"><div class="ud-it">${esc(item.title)}</div>`
      + (item.description ? `<div class="ud-id">${esc(item.description)}</div>` : '')
      + keyLine + cur
      + (item.kind === 'remove' ? '<div class="ud-meta">This removed setting will be deleted from pr-chain.toml.</div>' : (kind === 'boolean' ? ctl : `<label for="${id}">Value${ctl}</label>`))
      + (err ? `<div class="ud-err">${esc(err)}</div>` : '') + '</div>';
  }

  function renderDialog() {
    if (!state) return;
    const d = state;
    const ver = d.available_version || d.staged_version || '';
    const cur = d.running_version || d.installed_version || '';
    const mig = d.migration || {};
    const breaking = Boolean(d.breaking || mig.breaking || d.status === 'needs-migration');
    const changes = mig.changes || [];
    const features = mig.features || [];
    const notes = mig.notes || d.notes || [];
    const errs = (lastPreview && lastPreview.errors) || {};

    if (!breaking) {
      dialog.innerHTML = `<div class="ud-hd"><div><h1 id="upgrade-dialog-title">Upgrade to ${esc(ver)}</h1>`
        + `<p class="ud-sub">${esc(cur)} → ${esc(ver)}${d.summary ? ` · ${esc(d.summary)}` : ''}</p></div>`
        + `<button type="button" id="ud-close" aria-label="Close">Close</button></div>`
        + `<div class="ud-body">`
        + `<p class="ud-note">Existing configuration will stay intact. This repository's active chains will finish before the upgrade restarts the loop and board. Approved PRs can still land while the upgrade waits.</p>`
        + (notes.length ? `<div class="ud-sec"><h2>Release Notes</h2><ul class="ud-list">${notes.map(n => `<li>${esc(n)}</li>`).join('')}</ul></div>` : '')
        + (features.length ? `<div class="ud-sec"><h2>New Optional Features</h2>${features.map(f => `<div class="ud-item"><div class="ud-it">${esc(f.title)}</div><div class="ud-id">${esc(f.description || '')}</div>${f.key ? `<div class="ud-meta">${esc(f.key)} (default: ${esc(JSON.stringify(f.default))})</div>` : ''}</div>`).join('')}</div>` : '')
        + (submitError ? `<div class="ud-errbox">${esc(submitError)}</div>` : '')
        + `</div>`
        + `<div class="ud-ft"><div class="ud-btns"><button type="button" id="ud-cancel">Cancel</button>`
        + `<button type="button" class="primary" id="ud-confirm" autofocus${busy ? ' disabled' : ''}>OK, Drain &amp; Upgrade</button></div></div>`;
      bindDialogControls(false);
      return;
    }

    const showRaw = Boolean(mig.config_error && !changes.length);
    const diffBlock = lastPreview
      ? `<div class="ud-sec"><h2>Config Diff Preview</h2>`
        + (lastPreview.config_error ? `<div class="ud-errbox">${esc(lastPreview.config_error)}</div>` : '')
        + `<pre class="ud-diff">${esc(lastPreview.diff || 'No changes to pr-chain.toml.')}</pre></div>`
      : '';

    dialog.innerHTML = `<div class="ud-hd"><div><h1 id="upgrade-dialog-title">Configure Upgrade to ${esc(ver)}</h1>`
      + `<p class="ud-sub">${esc(cur)} → ${esc(ver)} · breaking configuration changes require review before draining</p></div>`
      + `<button type="button" id="ud-close" aria-label="Close">Close</button></div>`
      + `<div class="ud-body">`
      + (d.summary ? `<p class="ud-note">${esc(d.summary)}</p>` : '')
      + (mig.config_error ? `<div class="ud-errbox">Config compatibility check: ${esc(mig.config_error)}</div>` : '')
      + (changes.length ? `<div class="ud-sec"><h2>Required Config Changes</h2>${changes.map(ch => fieldControlHtml(ch, fieldValues[ch.id], errs[ch.id])).join('')}</div>` : '')
      + (showRaw ? `<div class="ud-sec"><h2>Configuration File Override</h2><div class="ud-item"><label for="upg-raw">Updated pr-chain.toml<textarea id="upg-raw" rows="8">${esc(rawTomlDraft ?? '')}</textarea></label></div></div>` : '')
      + (features.length ? `<div class="ud-sec"><h2>New Features</h2>${features.map(f => fieldControlHtml(f, fieldValues[f.id], errs[f.id])).join('')}</div>` : '')
      + (notes.length ? `<div class="ud-sec"><h2>Release Notes</h2><ul class="ud-list">${notes.map(n => `<li>${esc(n)}</li>`).join('')}</ul></div>` : '')
      + diffBlock
      + (submitError ? `<div class="ud-errbox">${esc(submitError)}</div>` : '')
      + `</div>`
      + `<div class="ud-ft">`
      + `<span id="ud-guard" class="ud-guard${pendingDiscard ? ' show' : ''}">Unsaved migration edits will be lost.</span>`
      + `<div class="ud-btns">`
      + (pendingDiscard ? `<button type="button" id="ud-discard" aria-describedby="ud-guard">Discard Edits</button>` : '')
      + `<button type="button" id="ud-preview"${busy ? ' disabled' : ''}>Preview Diff</button>`
      + `<button type="button" id="ud-cancel">Cancel</button>`
      + `<button type="button" class="primary" id="ud-apply" autofocus${busy ? ' disabled' : ''}>Apply Config, Drain &amp; Upgrade</button>`
      + `</div></div>`;
    bindDialogControls(true);
  }

  function requestClose() {
    if (dirty && !pendingDiscard) {
      pendingDiscard = true;
      renderDialog();
      const dbtn = dialog.querySelector('#ud-discard');
      if (dbtn) dbtn.focus();
      return;
    }
    dirty = false;
    pendingDiscard = false;
    dialog.close('cancel');
  }

  function bindDialogControls(isBreaking) {
    const closeBtn = dialog.querySelector('#ud-close');
    const cancelBtn = dialog.querySelector('#ud-cancel');
    const discardBtn = dialog.querySelector('#ud-discard');
    if (closeBtn) closeBtn.addEventListener('click', requestClose);
    if (cancelBtn) cancelBtn.addEventListener('click', requestClose);
    if (discardBtn) discardBtn.addEventListener('click', () => { dirty = false; pendingDiscard = false; dialog.close('discard'); });
    if (!isBreaking) {
      const okBtn = dialog.querySelector('#ud-confirm');
      if (okBtn) okBtn.addEventListener('click', () => confirmUpgrade());
      return;
    }
    const prevBtn = dialog.querySelector('#ud-preview');
    const applyBtn = dialog.querySelector('#ud-apply');
    if (prevBtn) prevBtn.addEventListener('click', () => previewMigration());
    if (applyBtn) applyBtn.addEventListener('click', () => submitMigration());
    if (dialog.querySelectorAll) {
      for (const el of dialog.querySelectorAll('[data-fid]')) {
        const update = () => {
          const fid = el.getAttribute('data-fid');
          fieldValues[fid] = el.type === 'checkbox' ? Boolean(el.checked) : el.value;
          dirty = true;
          pendingDiscard = false;
        };
        el.addEventListener('input', update);
        el.addEventListener('change', update);
      }
      const rawEl = dialog.querySelector('#upg-raw');
      if (rawEl) rawEl.addEventListener('input', () => { rawTomlDraft = rawEl.value; dirty = true; pendingDiscard = false; });
    }
  }

  dialog.addEventListener('cancel', ev => {
    if (dirty && !pendingDiscard) {
      ev.preventDefault();
      pendingDiscard = true;
      renderDialog();
      const dbtn = dialog.querySelector('#ud-discard');
      if (dbtn) dbtn.focus();
    }
  });

  dialog.addEventListener('close', () => {
    const val = dialog.returnValue;
    dialog.returnValue = '';
    dirty = false;
    pendingDiscard = false;
    if (val === 'cancel' || val === 'discard' || val === '') {
      const ver = state && (state.available_version || state.staged_version);
      if (ver) sessionStorage.setItem(seenPromptKey(ver), '1');
    }
  });

  async function postJson(url, payload) {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    });
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function open() {
    if (!state) return;
    initFieldValues(state);
    renderDialog();
    if (!dialog.open) dialog.showModal();
  }

  async function confirmUpgrade() {
    if (!state || busy) return null;
    busy = true;
    submitError = '';
    renderDialog();
    try {
      const data = await postJson('/api/updates/upgrade', { version: state.available_version || state.staged_version });
      dirty = false;
      if (dialog.open) dialog.close('upgrade');
      render(data);
      return data;
    } catch (err) {
      submitError = String(err.message || err);
      renderDialog();
      return null;
    } finally {
      busy = false;
    }
  }

  async function cancelDrain() {
    try {
      const data = await postJson('/api/updates/cancel', {});
      render(data);
      return data;
    } catch (err) {
      submitError = String(err.message || err);
      return null;
    }
  }

  async function previewMigration(overrideAnswers) {
    if (!state) return null;
    const answers = overrideAnswers || fieldValues;
    const payload = { version: state.available_version || state.staged_version, answers };
    if (rawTomlDraft !== null && rawTomlDraft.trim() !== '') payload.raw_toml = rawTomlDraft;
    const res = await fetch('/api/updates/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    lastPreview = await res.json();
    submitError = lastPreview.error || '';
    renderDialog();
    return lastPreview;
  }

  async function submitMigration(overrideAnswers) {
    if (!state || busy) return null;
    busy = true;
    submitError = '';
    renderDialog();
    try {
      const answers = overrideAnswers || fieldValues;
      const payload = { version: state.available_version || state.staged_version, answers };
      if (rawTomlDraft !== null && rawTomlDraft.trim() !== '') payload.raw_toml = rawTomlDraft;
      const data = await postJson('/api/updates/migrate', payload);
      dirty = false;
      if (dialog.open) dialog.close('migrate');
      render(data);
      return data;
    } catch (err) {
      submitError = String(err.message || err);
      renderDialog();
      return null;
    } finally {
      busy = false;
    }
  }

  async function checkNow() {
    try {
      const data = await postJson('/api/updates/check', {});
      render(data);
      return data;
    } catch (err) {
      return { error: String(err.message || err) };
    }
  }

  async function setAutoEnabled(enabled) {
    try {
      const data = await postJson('/api/updates/settings', { enabled: Boolean(enabled) });
      render(data);
      return data;
    } catch (err) {
      return { error: String(err.message || err) };
    }
  }

  function render(d) {
    const prevRunning = state && state.running_version;
    state = d;
    renderBanner(d);
    if (window.__prChainUpdatesListener) {
      try { window.__prChainUpdatesListener(d); } catch (e) {}
    }
    const active = d && (d.status === 'draining' || d.status === 'activating' || d.restart_pending);
    if (awaitingRestart(d)) sawRestart = true;
    if (sawRestart && prevRunning && d && d.running_version && d.running_version !== prevRunning) {
      location.reload();
      return;
    }
    schedulePoll(Boolean(active));
    const ver = d && (d.available_version || d.staged_version);
    if (d && d.managed && d.status === 'needs-migration' && ver && !dialog.open && sessionStorage.getItem(seenPromptKey(ver)) !== '1') {
      sessionStorage.setItem(seenPromptKey(ver), '1');
      open();
    }
  }

  async function refresh() {
    try {
      const res = await fetch('/api/updates');
      if (!res.ok) return;
      const d = await res.json();
      render(d);
    } catch (e) {
      if (sawRestart) {
        setTimeout(() => location.reload(), 1500);
      }
    }
  }

  window.__prChainUpgrade = {
    render,
    open,
    refresh,
    confirmUpgrade,
    cancelDrain,
    previewMigration,
    submitMigration,
    checkNow,
    setAutoEnabled,
  };

  refresh();
  schedulePoll(false);
})();
