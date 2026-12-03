// Title above the nav on every board page: which repo this board works on, and its open issue and PR counts.
(() => {
  const nav = document.querySelector('.top');
  if (!nav) return;
  const el = document.createElement('h1');
  el.id = 'repotitle';
  el.style.cssText = 'margin:0 0 8px;font-size:17px;font-weight:500;letter-spacing:-.01em;display:flex;gap:10px;flex-wrap:wrap;align-items:baseline';
  nav.before(el);
  // every board page loads this file: keep the tabs and title whole on narrow screens
  const css = document.createElement('style');
  css.textContent = '.top .brand{flex-wrap:wrap;row-gap:6px}@media(max-width:480px){.top .brand{column-gap:10px;letter-spacing:.05em;font-size:10.5px}'
    + '#repotitle .bar{display:none}#repotitle span:first-child{flex-basis:100%}}';
  document.head.append(css);
  const count = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  const draw = d => {
    const parts = [d.repo];
    if (Number.isInteger(d.issues)) parts.push(count(d.issues, 'Issue'));
    if (Number.isInteger(d.prs)) parts.push(count(d.prs, 'Pull Request'));
    el.replaceChildren(...parts.flatMap((text, i) => {
      const span = document.createElement('span');
      span.textContent = text;
      if (i) span.style.color = 'var(--muted)';
      if (!i) return [span];
      const bar = document.createElement('span');
      bar.textContent = '|';
      bar.className = 'bar';
      bar.style.color = 'var(--faint)';
      return [bar, span];
    }));
  };
  const load = () => fetch('/api/repo').then(r => r.json()).then(d => { if (d.repo) draw(d); }).catch(() => {});
  load();
  setInterval(load, 60000);
  if (!document.querySelector('script[src="/upgrade.js"]')) {
    const upg = document.createElement('script');
    upg.src = '/upgrade.js';
    upg.defer = true;
    document.head.append(upg);
  }
})();
