/* Shared helpers, prepended to every component module. Motion uses the browser's own animation APIs
   (no third-party library, no CDN). With reduced motion or data saver on, final values render at once. */
const CALM = (window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches) ||
  !!(navigator.connection && navigator.connection.saveData);
const UI = window.__ssUI || (window.__ssUI = {});  // per-component UI state that survives reruns
function esc(s) { return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
function R(n) { return (n < 0 ? '-' : '') + 'R ' + Math.abs(n).toLocaleString('en-ZA', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).replace(/ /g, ' '); }
function R0(n) { return (n < 0 ? '-' : '') + 'R ' + Math.round(Math.abs(n)).toLocaleString('en-ZA').replace(/ /g, ' '); }
function countTo(el, v, fmt, delay) {
  if (CALM || !el) { if (el) el.textContent = fmt(v); return; }
  const d = 1100, t0 = performance.now() + (delay || 0) * 1000; el.textContent = fmt(0);
  const step = now => { const p = Math.min(1, Math.max(0, (now - t0) / d)); el.textContent = fmt(p === 1 ? v : v * (1 - Math.pow(1 - p, 2))); if (p < 1) requestAnimationFrame(step); };
  requestAnimationFrame(step);
}
function rise(nodes, each) {
  if (CALM) return;
  [].forEach.call(nodes, (n, i) => n.animate([{ opacity: 0, transform: 'translateY(12px)' }, { opacity: 1, transform: 'none' }],
    { duration: 450, delay: i * (each || 60), easing: 'cubic-bezier(.22,1,.36,1)', fill: 'backwards' }));
}
function grow(el, prop, from, to, delay) {
  if (CALM || !el.animate) { el.style[prop] = to; return; }
  el.style[prop] = to;
  el.animate([{ [prop]: from }, { [prop]: to }], { duration: 1000, delay: (delay || 0) * 1000, easing: 'cubic-bezier(.22,1,.36,1)', fill: 'backwards' });
}
function rootOf(parentElement, cls) {
  let r = parentElement.querySelector('.' + cls);
  if (!r) { r = document.createElement('div'); r.className = cls; parentElement.appendChild(r); }
  return r;
}
function announce(root, msg) { const a = root.querySelector('.sr-live'); if (a) a.textContent = msg; }
