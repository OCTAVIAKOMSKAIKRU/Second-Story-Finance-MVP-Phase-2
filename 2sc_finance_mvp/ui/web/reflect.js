/* Reflect component: the demo's Step 3. Every figure is computed in Python (logic/validation.summarise),
   this file only draws it. Switching month or category happens in the browser, with no rerun. */
export default function (component) {
  const { data, parentElement } = component;
  const root = rootOf(parentElement, 'ss-reflect');
  const ui = UI[data.key] || (UI[data.key] = { month: 'all', cat: null, animated: false });
  if (!data.summaries[ui.month]) ui.month = 'all';
  const NS = 'http://www.w3.org/2000/svg', months = data.periods.filter(p => p.k !== 'all');
  const el = (n, a) => { const e = document.createElementNS(NS, n); for (const k in a) e.setAttribute(k, a[k]); return e; };
  const label = k => data.periods.find(p => p.k === k).label;

  root.innerHTML = `
    <div class="mpills" role="group" aria-label="Choose a month"></div>
    <div class="ms" aria-hidden="true"></div>
    <div class="kpis"></div>
    <div class="chrow">
      <div class="ch"><h3>Where it went</h3><div class="dn"><svg class="donut" viewBox="0 0 200 200" role="img" aria-label="Spending by category"></svg><div class="mid"></div></div>
        <div class="leg"></div><p class="recon"></p></div>
      <div class="ch"><h3>Income and real spending by month</h3><svg class="bars" viewBox="0 0 320 210" role="img" aria-label="Income and real spending by month"></svg>
        <p class="note">Tap a bar to open that month.</p></div>
    </div>
    <div class="set"></div><div class="trk"></div>
    <p class="note">Information from your own statements. It is not financial advice.</p>
    <div class="sr sr-live" aria-live="polite"></div>`;

  function pills() {
    root.querySelector('.mpills').innerHTML = data.periods.map(p => `<button type="button" data-m="${p.k}" aria-pressed="${ui.month === p.k}">${esc(p.label)}</button>`).join('');
  }
  function stack(first) {
    const ms = root.querySelector('.ms');
    if (ms.children.length !== months.length) ms.innerHTML = months.map(m => `<div class="mc" data-m="${m.k}"><span>${esc(m.label)}</span><b>${R0(data.summaries[m.k].net)}</b><span>net saved</span></div>`).join('');
    const n = months.length, sel = ui.month === 'all' ? (n - 1) / 2 : months.findIndex(m => m.k === ui.month);
    [].forEach.call(ms.children, (c, i) => {
      const off = i - sel, ab = Math.abs(off);
      c.style.transform = `translate(-50%,-50%) translate3d(0,${off * 52}px,${-ab * 46}px) rotateX(48deg) rotateZ(-6deg) scale(${1 - ab * .06})`;
      c.style.opacity = Math.max(.4, 1 - ab * .28); c.style.zIndex = 100 - Math.round(ab * 10);
      c.classList.toggle('on', ui.month !== 'all' && off === 0);
    });
    if (first && !CALM) [].forEach.call(ms.children, (c, i) => c.animate([{ translate: '0 120px', opacity: 0 }, { translate: '0 0', opacity: c.style.opacity }],
      { duration: 900, delay: i * 120, easing: 'cubic-bezier(.22,1,.36,1)', fill: 'backwards' }));
  }
  function kpis(first) {
    const s = data.summaries[ui.month], box = root.querySelector('.kpis');
    const k = [['Income', s.income, R0, ''], ['Real spending', s.spend, R0, ''], ['Net saved', s.net, R0, 'f'], ['Savings rate', s.rate, v => v.toFixed(1) + '%', 'f']];
    if (!box.children.length) box.innerHTML = k.map(x => `<div class="kpi ${x[3]}"><b>0</b><span>${x[0]}</span></div>`).join('');
    k.forEach((x, i) => countTo(box.children[i].firstChild, x[1], x[2], first ? i * .08 : 0));
    if (first) rise(box.children, 80);
    const sa = Object.keys(s.set_aside);
    root.querySelector('.set').innerHTML = '<h3>Set aside, not counted as spending</h3><p>Moves between your own accounts, credit card payments and emergency fund top-ups are not spending. Counting them would count the same money twice.</p>' +
      (sa.length ? '<ul>' + sa.map(c => `<li>${esc(c)} ${R0(s.set_aside[c])}</li>`).join('') + '</ul>' : '') +
      (s.other_credits ? `<p class="oc">Other money in, not counted as income: <b>${R0(s.other_credits)}</b>. If any of it is income, set its category to Monthly Income in Reconcile.</p>` : '');
    root.querySelector('.trk').innerHTML = [[R0(s.rent), 'Rent'], [R0(s.card), 'Credit card payments'], [R0(s.emergency), 'Emergency fund added'], [s.receipts, 'Receipts matched']]
      .map(t => `<div><b>${t[0]}</b><span>${t[1]}</span></div>`).join('');
  }
  function donut(first) {
    const s = data.summaries[ui.month], by = s.by_cat, cats = Object.keys(by).sort((a, b) => by[b] - by[a]);
    const tot = cats.reduce((a, c) => a + by[c], 0), svg = root.querySelector('.donut'), mid = root.querySelector('.mid'), C = 2 * Math.PI * 62;
    const centre = () => { mid.innerHTML = ui.cat && by[ui.cat] ? `<b>${R0(by[ui.cat])}</b>${esc(ui.cat)} · ${Math.round(by[ui.cat] / tot * 100)}%` : `<b>${R0(tot)}</b>spent`; };
    svg.innerHTML = ''; let off = 0;
    cats.forEach((c, i) => {
      const fr = tot ? by[c] / tot : 0, L = fr * C;
      const e = el('circle', { cx: 100, cy: 100, r: 62, fill: 'none', stroke: data.colors[c] || '#8a8f84', 'stroke-width': ui.cat === c ? 32 : 26,
        transform: `rotate(${-90 + off * 360} 100 100)`, 'stroke-dasharray': `${L} ${C}` });
      const t = el('title', {}); t.textContent = `${c}: ${R0(by[c])} (${Math.round(fr * 100)}%)`; e.appendChild(t);
      e.style.cursor = 'pointer'; e.style.transition = 'stroke-width .25s';
      e.addEventListener('mouseenter', () => { mid.innerHTML = `<b>${R0(by[c])}</b>${esc(c)} · ${Math.round(fr * 100)}%`; });
      e.addEventListener('mouseleave', centre);
      e.addEventListener('click', () => pick(c));
      svg.appendChild(e);
      if (first && !CALM) e.animate([{ strokeDasharray: `0 ${C}` }, { strokeDasharray: `${L} ${C}` }], { duration: 900, delay: 150 + i * 80, easing: 'cubic-bezier(.22,1,.36,1)', fill: 'backwards' });
      off += fr;
    });
    centre();
    root.querySelector('.leg').innerHTML = cats.length ? cats.map(c => `<button type="button" data-k="${esc(c)}" aria-pressed="${ui.cat === c}"><i style="background:${data.colors[c] || '#8a8f84'}"></i>${esc(c)}<em>${R0(by[c])}</em></button>`).join('')
      : '<p class="note">No spending in this period.</p>';
    root.querySelector('.recon').innerHTML = s.returned > 0 ? `Less ${R0(s.returned)} paid back to you (reversals) = <b>${R0(s.spend)}</b> real spending.` : '';
  }
  function bars(first) {
    const svg = root.querySelector('.bars'); svg.innerHTML = '';
    const mx = Math.max(1, ...months.map(m => Math.max(data.summaries[m.k].income, data.summaries[m.k].spend))), w = 320 / Math.max(1, months.length);
    months.forEach((m, i) => {
      const s = data.summaries[m.k];
      [['income', '#576553', 0], ['spend', '#CC5833', 1]].forEach(b => {
        const h = s[b[0]] / mx * 150;
        const r = el('rect', { x: i * w + w * .14 + b[2] * w * .36, width: w * .32, y: 170 - h, height: h, rx: 5, fill: b[1], opacity: ui.month === 'all' || ui.month === m.k ? 1 : .35, tabindex: 0, role: 'button',
          'aria-label': `${m.label} ${b[0] === 'spend' ? 'real spending' : 'income'} ${R0(s[b[0]])}. Open this month.` });
        const t = el('title', {}); t.textContent = `${m.label} ${b[0] === 'spend' ? 'real spending' : 'income'}: ${R0(s[b[0]])}`; r.appendChild(t);
        r.style.cursor = 'pointer'; r.style.transformBox = 'view-box'; r.style.transformOrigin = '0 170px';
        r.addEventListener('click', () => select(m.k));
        r.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(m.k); } });
        svg.appendChild(r);
        if (first && !CALM) r.animate([{ transform: 'scaleY(0)' }, { transform: 'scaleY(1)' }], { duration: 800, delay: 250 + i * 100, easing: 'cubic-bezier(.22,1,.36,1)', fill: 'backwards' });
      });
      const l = el('text', { x: i * w + w / 2, y: 195, 'text-anchor': 'middle', 'font-size': 10, fill: '#59604f' }); l.textContent = m.label; svg.appendChild(l);
    });
  }
  function select(k) { ui.month = k; ui.cat = null; pills(); stack(false); kpis(false); donut(false); bars(false); announce(root, `Showing ${label(k)}`); }
  function pick(c) { ui.cat = ui.cat === c ? null : c; donut(false); }
  root.onclick = e => {
    const b = e.target.closest('button[data-m], .mc, button[data-k]'); if (!b) return;
    if (b.dataset.k !== undefined) pick(b.dataset.k); else select(b.dataset.m);
  };
  const first = data.animate && !ui.animated; ui.animated = true;
  pills(); stack(first); kpis(first); donut(first); bars(first);
}
