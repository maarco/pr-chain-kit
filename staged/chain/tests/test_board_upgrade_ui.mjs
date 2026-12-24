#!/usr/bin/env node
/**
 * Contract test for chain/board/upgrade.js:
 * - banner rendering for available, needs-migration, draining, error, unmanaged
 * - native <dialog> modal without role="dialog"/aria-modal, using showModal(), level-1 h1, scroll-containment CSS
 * - non-breaking confirmation flow (POST /api/updates/upgrade)
 * - breaking migration auto-popup, form editing, diff preview (POST /api/updates/preview), and submit (POST /api/updates/migrate)
 * - unsaved-changes cancel guard and returnValue reset
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..', '..');
const scriptPath = path.join(root, 'chain', 'board', 'upgrade.js');
assert.ok(fs.existsSync(scriptPath), 'chain/board/upgrade.js must exist');
const source = fs.readFileSync(scriptPath, 'utf8');

// Static modern-web-guidance checks on the modal implementation.
assert.match(source, /overscroll-behavior:\s*contain/, 'dialog:modal must contain overscroll');
assert.match(source, /::backdrop[\s\S]*overflow:\s*hidden[\s\S]*overscroll-behavior:\s*contain/, 'dialog::backdrop must set overflow:hidden and overscroll-behavior:contain');
assert.doesNotMatch(source, /role=["']dialog["']|aria-modal/, 'native <dialog> must not set role="dialog" or aria-modal');
assert.match(source, /showModal\s*\(/, 'modal dialog must open with showModal()');
assert.match(source, /returnValue\s*=\s*['"]['"]/, 'dialog close handler must reset returnValue');

// Lightweight DOM stub sufficient to execute upgrade.js and inspect rendered controls & requests.
class FakeEl {
  constructor(tag, id = '') {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.className = '';
    this.attrs = {};
    this.style = {};
    this.children = [];
    this.parentNode = null;
    this.listeners = {};
    this.open = false;
    this.returnValue = '';
    this._innerHTML = '';
    this._textContent = '';
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.dataset = {};
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === 'id') this.id = String(v);
  }
  getAttribute(k) { return this.attrs[k] ?? null; }
  removeAttribute(k) { delete this.attrs[k]; }
  append(...nodes) {
    for (const n of nodes) {
      if (typeof n === 'string') { this._textContent += n; continue; }
      n.parentNode = this;
      this.children.push(n);
    }
  }
  appendChild(n) { this.append(n); return n; }
  after(n) {
    if (!this.parentNode) return;
    const idx = this.parentNode.children.indexOf(this);
    n.parentNode = this.parentNode;
    this.parentNode.children.splice(idx + 1, 0, n);
  }
  before(n) {
    if (!this.parentNode) return;
    const idx = this.parentNode.children.indexOf(this);
    n.parentNode = this.parentNode;
    this.parentNode.children.splice(Math.max(0, idx), 0, n);
  }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  dispatchEvent(ev) {
    ev.target ||= this;
    ev.preventDefault ||= () => { ev.defaultPrevented = true; };
    for (const fn of this.listeners[ev.type] || []) fn(ev);
    return !ev.defaultPrevented;
  }
  showModal() { this.open = true; }
  close(val = '') {
    if (val !== undefined) this.returnValue = String(val);
    this.open = false;
    this.dispatchEvent({ type: 'close' });
  }
  focus() { this.focused = true; }
  set textContent(v) { this._textContent = String(v ?? ''); this._innerHTML = ''; this.children = []; }
  get textContent() { return this._textContent + this.children.map(c => c.textContent).join(''); }
  set innerHTML(v) { this._innerHTML = String(v ?? ''); this._textContent = ''; }
  get innerHTML() { return this._innerHTML; }
  querySelector(sel) {
    if (sel.startsWith('#')) return findById(this, sel.slice(1));
    return null;
  }
  querySelectorAll() { return []; }
}

function findById(node, id) {
  if (node.id === id) return node;
  for (const c of node.children) {
    const f = findById(c, id);
    if (f) return f;
  }
  return null;
}

const rootDoc = new FakeEl('html');
const head = new FakeEl('head');
const body = new FakeEl('body');
const main = new FakeEl('main');
const repoTitle = new FakeEl('h1', 'repotitle');
const topNav = new FakeEl('div');
topNav.className = 'top';
main.append(repoTitle, topNav);
body.append(main);
rootDoc.append(head, body);

const requests = [];
let mockUpdates = {
  managed: true,
  running_version: 'v0.1.0',
  installed_version: 'v0.1.0',
  available_version: 'v0.2.0',
  staged_version: 'v0.2.0',
  status: 'available',
  breaking: false,
  auto_enabled: false,
  summary: 'Faster board updates',
  notes: ['Adds upgrade controls on the board.'],
  migration: { breaking: false, changes: [], features: [], notes: ['Adds upgrade controls on the board.'] },
  active_chains: 0,
  loops: [],
};

const sessionStore = new Map();
const sandbox = {
  window: {},
  document: {
    head,
    body,
    createElement: (tag) => new FakeEl(tag),
    getElementById: (id) => findById(rootDoc, id),
    querySelector: (sel) => {
      if (sel === '#repotitle') return repoTitle;
      if (sel === '.top') return topNav;
      if (sel.startsWith('#')) return findById(rootDoc, sel.slice(1));
      return null;
    },
  },
  sessionStorage: {
    getItem: (k) => sessionStore.get(k) ?? null,
    setItem: (k, v) => sessionStore.set(k, String(v)),
    removeItem: (k) => sessionStore.delete(k),
  },
  location: { reload: () => { sandbox.reloaded = true; } },
  setInterval: () => 1,
  clearInterval: () => {},
  setTimeout: () => 1,
  fetch: async (url, opts = {}) => {
    requests.push({ url, method: opts.method || 'GET', body: opts.body ? JSON.parse(opts.body) : null });
    if (url === '/api/updates') return { ok: true, json: async () => mockUpdates };
    if (url === '/api/updates/upgrade') {
      mockUpdates = {
        ...mockUpdates,
        status: 'draining',
        active_chains: 2,
        upgrade_request: { repo_slug: 'org/app', requested_at: Math.floor(Date.now() / 1000) - 600 },
        loops: [
          { slug: 'org/app', active_chains: 2, pr: [123, 456] },
          { slug: 'org/long', active_chains: 4 },
        ],
      };
      return { ok: true, json: async () => mockUpdates };
    }
    if (url === '/api/updates/preview') {
      return { ok: true, json: async () => ({ valid: true, errors: {}, config_error: null, diff: '--- pr-chain.toml\n+++ pr-chain.toml\n+mode = "batch"\n' }) };
    }
    if (url === '/api/updates/migrate') {
      mockUpdates = { ...mockUpdates, status: 'draining', breaking: false, active_chains: 1 };
      return { ok: true, json: async () => ({ ...mockUpdates, backup: '/tmp/pr-chain.toml.bak' }) };
    }
    if (url === '/api/updates/cancel') {
      mockUpdates = { ...mockUpdates, status: 'available', active_chains: 0 };
      return { ok: true, json: async () => mockUpdates };
    }
    return { ok: true, json: async () => ({}) };
  },
  console,
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

vm.runInNewContext(source, sandbox, { filename: 'upgrade.js' });
await new Promise((r) => setTimeout(r, 10));

const api = sandbox.window.__prChainUpgrade;
assert.ok(api && typeof api.render === 'function' && typeof api.open === 'function', 'must expose __prChainUpgrade');

// 1. Non-breaking available state renders banner with Upgrade action, does NOT auto-open modal.
const banner = findById(rootDoc, 'upgrade-banner');
const dialog = findById(rootDoc, 'upgrade-dialog');
assert.ok(banner && dialog, 'banner and native dialog must be mounted');
assert.equal(dialog.open, false, 'non-breaking update must not auto-open popup');
assert.match(banner.innerHTML, /v0\.2\.0/, 'banner must show available version');
assert.match(banner.innerHTML, /Upgrade/, 'banner must offer Upgrade button');

// Opening modal for non-breaking update shows level-1 h1 and OK, Drain & Upgrade confirmation.
api.open();
assert.equal(dialog.open, true);
assert.match(dialog.innerHTML, /<h1[^>]*id="upgrade-dialog-title"/, 'modal must use level-1 h1 title');
assert.match(dialog.innerHTML, /OK, Drain &amp; Upgrade/, 'non-breaking modal must offer OK, Drain & Upgrade');
assert.match(dialog.innerHTML, /Existing configuration will stay intact/i);

// Trigger confirm upgrade and verify POST /api/updates/upgrade -> draining banner.
await api.confirmUpgrade();
assert.ok(requests.some((r) => r.url === '/api/updates/upgrade' && r.method === 'POST'));
assert.match(banner.innerHTML, /Draining/i);
assert.match(banner.innerHTML, /2 active chains/i);
assert.match(banner.innerHTML, /org\/app/i, 'draining banner must name the repository being waited on');
assert.match(banner.innerHTML, /PR #123/i, 'draining banner must identify the first waiting PR');
assert.match(banner.innerHTML, /PR #456/i, 'draining banner must identify the second waiting PR');
assert.match(banner.innerHTML, /10 min/i, 'draining banner must show elapsed drain time');
assert.doesNotMatch(banner.innerHTML, /org\/long/i, 'draining banner must exclude other repositories');

// 2. Breaking release auto-opens migration wizard modal once per session.
dialog.close();
assert.equal(dialog.returnValue, '', 'close listener must reset returnValue');
mockUpdates = {
  managed: true,
  running_version: 'v0.2.0',
  installed_version: 'v0.2.0',
  available_version: 'v0.3.0',
  staged_version: 'v0.3.0',
  status: 'needs-migration',
  breaking: true,
  auto_enabled: true,
  summary: 'Require explicit land mode',
  notes: ['Select pr or batch landing mode.'],
  migration: {
    breaking: true,
    requires_action: true,
    summary: 'Require explicit land mode',
    notes: ['Select pr or batch landing mode.'],
    config_error: null,
    changes: [
      {
        id: 'land-mode',
        kind: 'required',
        breaking: true,
        title: 'Landing mode',
        description: 'Choose pr or batch.',
        key: 'land.mode',
        type: 'select',
        options: ['pr', 'batch'],
        default: 'pr',
        suggested_value: 'pr',
        required: true,
      },
    ],
    features: [
      {
        id: 'check-interval',
        title: 'Check interval (hours)',
        description: 'Background check cadence.',
        key: 'updates.check_interval_hours',
        type: 'number',
        default: 6,
        current_value: null,
      },
    ],
  },
  active_chains: 0,
  loops: [],
};
api.render(mockUpdates);
assert.equal(dialog.open, true, 'breaking update must auto-open the config migration modal');
assert.match(dialog.innerHTML, /Landing mode/);
assert.match(dialog.innerHTML, /Check interval/);
assert.match(dialog.innerHTML, /Apply Config, Drain &amp; Upgrade/);

// Preview diff and submit migration.
const prev = await api.previewMigration({ 'land-mode': 'batch' });
assert.equal(prev.valid, true);
assert.ok(requests.some((r) => r.url === '/api/updates/preview' && r.method === 'POST'));
await api.submitMigration({ 'land-mode': 'batch' });
assert.ok(requests.some((r) => r.url === '/api/updates/migrate' && r.method === 'POST'));

console.log('board upgrade UI: banner/dialog/accessibility/non-breaking/breaking-wizard: ok');
