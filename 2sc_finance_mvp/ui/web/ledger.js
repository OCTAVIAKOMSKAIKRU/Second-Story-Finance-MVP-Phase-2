/* Ledger component. Two modes:
   review: a statement that is not saved yet. Every line with its check, a filter, decisions per flagged line,
           category per line, animated counts. Decisions go to Python as state; "Save" is a trigger.
   saved:  the stored ledger for Reconcile. Month pills, filter, category per line; a change is a trigger
           that Python saves at once. */
export default function (component) {
  const { data, parentElement, setStateValue, setTriggerValue } = component;
  const root = rootOf(parentElement, 'ss-ledger');
  const review = data.mode === 'review';
  const ui = UI[data.key] || (UI[data.key] = { filter: 'all', show: 120, month: 'all', animated: false,
    review: { actions: Object.assign({}, data.initial_review.actions), cats: Object.assign({}, data.initial_review.cats) } });
  const rows = data.rows;
  const [USE, OUT, KEEP] = data.actions;

  const action = r => (r.flagged ? (ui.review.actions[r.id] ?? r.action) : '');
  const amount = r => (r.flagged && action(r) === USE && r.expected !== null ? r.expected : r.read);
  const cat = r => (review ? (ui.review.cats[r.id] || (action(r) === USE ? r.cat_bal : r.cat_read)) : r.cat);
  const leftOut = r => review && r.flagged && action(r) === OUT;
  const inMonth = r => ui.month === 'all' || r.month === ui.month;

  function counts(first) {
    const box = root.querySelector('.grid5'); if (!box) return;
    const ok = rows.filter(r => r.check === 'ok').length, open = rows.filter(r => r.flagged).length;
    const decided = rows.filter(r => r.flagged && ui.review.actions[r.id] !== undefined).length;
    const sa = rows.filter(r => !leftOut(r) && data.setAside.includes(cat(r))).length;
    const items = [['Rows read', data.report.rows_read, ''], ['Agree with the balance', ok, 'g'],
      ['Need your decision', open, open ? 'f' : ''], ['Set aside, not spending', sa, ''], ['Duplicates ignored', data.report.duplicates_ignored, '']];
    if (!box.children.length) box.innerHTML = items.map(i => `<div class="cnt"><b>0</b><span>${i[0]}</span></div>`).join('');
    items.forEach((it, i) => { const b = box.children[i]; b.className = 'cnt ' + it[2]; first ? countTo(b.firstChild, it[1], v => Math.round(v), i * .08) : (b.firstChild.textContent = it[1]); });
    if (first) rise(box.children, 70);
    const bar = root.querySelector('.prog i'), pct = ok / Math.max(1, rows.length - 1) * 100;
    first ? grow(bar, 'width', '0%', pct + '%', .2) : (bar.style.width = pct + '%');
    const n = rows.filter(r => !leftOut(r) && r.check !== 'opening').length;
    root.querySelectorAll('[data-save]').forEach(b => { if (!b.disabled) b.textContent = `Save ${n} lines to ledger`; });
    const hint = root.querySelector('.hint');
    const info = data.report.info_skipped || 0;
    const skipped = info ? ` ${info} notice line${info === 1 ? '' : 's'} with no money (for example SMS counts) ${info === 1 ? 'was' : 'were'} skipped; the balance confirms nothing moved.` : '';
    if (hint) hint.textContent = (open ? `${open} line${open === 1 ? '' : 's'} flagged. Each has a suggested decision${decided ? `; you changed ${decided}` : ''}. Nothing is dropped unless you choose it.` : 'Every line agrees with the running balance.') + skipped;
  }

  function filters() {
    const box = root.querySelector('.flt');
    const open = rows.filter(r => r.flagged).length, matched = rows.filter(r => r.matched).length;
    const b = [['all', 'All lines']];
    if (review) b.push(['review', `Needs review (${open})`]); else if (matched) b.push(['matched', `Receipt matched (${matched})`]);
    box.innerHTML = b.map(x => `<button type="button" data-f="filter:${x[0]}" aria-pressed="${ui.filter === x[0]}">${esc(x[1])}</button>`).join('');
    const mp = root.querySelector('.mpills');
    if (mp) mp.innerHTML = [{ k: 'all', label: 'All months' }].concat(data.months).map(m => `<button type="button" data-f="month:${m.k}" aria-pressed="${ui.month === m.k}">${esc(m.label)}</button>`).join('');
  }

  function table(animate) {
    const list = rows.filter(r => inMonth(r) && (ui.filter === 'review' ? r.flagged : ui.filter === 'matched' ? r.matched : true));
    const shown = list.slice(0, ui.show);
    root.querySelector('[data-more]').hidden = list.length <= ui.show;
    const opts = c => data.cats.map(x => `<option${x === c ? ' selected' : ''}>${esc(x)}</option>`).join('');
    const body = root.querySelector('tbody');
    body.innerHTML = shown.length ? shown.map(r => {
      const a = amount(r), c = cat(r), act = action(r);
      const chk = r.flagged
        ? `<div class="iss">${esc(r.issue)}</div><div class="acts" role="group" aria-label="Decision for ${esc(r.desc)}">${data.actions.filter(x => x !== USE || r.check === 'mismatch')
            .map(x => `<button type="button" data-f="act:${r.id}:${x}" data-id="${r.id}" data-a="${esc(x)}" aria-pressed="${act === x}">${esc(x)}</button>`).join('')}</div>`
        : `<span class="okc">${r.check === 'opening' ? 'Opening balance' : '&#10003; Agrees with balance'}</span>`;
      const tag = r.matched ? '<span class="tag">Receipt matched</span>' : '';
      const sel = r.check === 'opening' ? '<span class="okc">Not stored</span>'
        : `<select data-f="cat:${r.id}" data-c="${r.id}" aria-label="Category for ${esc(r.desc)}"${leftOut(r) ? ' disabled' : ''}>${opts(c)}</select>${r.saving ? '<span class="sv">Saving…</span>' : ''}`;
      return `<tr class="${r.flagged ? 'bad ' : ''}${leftOut(r) ? 'out ' : ''}${r.matched ? 'hit' : ''}"><td class="dt">${esc(r.date_label)}</td><td>${esc(r.desc)}${tag}</td><td class="num ${a < 0 ? 'neg' : 'pos'}">${R(a)}</td><td>${sel}</td>${review ? `<td>${chk}</td>` : ''}</tr>`;
    }).join('') : `<tr><td colspan="${review ? 5 : 4}" class="none">No lines match this view.</td></tr>`;
    if (animate) rise(body.children, 12);
  }

  function render() {
    const focus = parentElement.activeElement && parentElement.activeElement.dataset ? parentElement.activeElement.dataset.f : null;
    root.innerHTML = `
      ${review ? '<div class="grid5"></div><div class="prog" aria-hidden="true"><i></i></div><p class="hint"></p><div class="bts top"><button type="button" class="btn" data-save data-f="save-top">Save to ledger</button></div>' : '<div class="mpills" role="group" aria-label="Choose a month"></div>'}
      <div class="flt" role="group" aria-label="Filter lines"></div>
      <div class="tw"><table class="led"><caption class="sr">Statement lines${review ? ' with their checks' : ''}</caption>
        <thead><tr><th>Date</th><th>Description</th><th class="num">Amount</th><th>Category</th>${review ? '<th>Check</th>' : ''}</tr></thead><tbody></tbody></table></div>
      <div class="bts"><button type="button" class="btn g s" data-more>Show more lines</button>${review ? '<button type="button" class="btn" data-save data-f="save">Save to ledger</button>' : ''}</div>
      <div class="sr sr-live" aria-live="polite"></div>`;
    const first = data.animate && !ui.animated; ui.animated = true;
    counts(first); filters(); table(first);
    if (focus) { const el = root.querySelector(`[data-f="${CSS.escape(focus)}"]`); if (el) el.focus(); }
  }

  root.onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.hasAttribute('data-more')) { ui.show += 200; table(false); return; }
    if (b.hasAttribute('data-save')) {
      root.querySelectorAll('[data-save]').forEach(x => { x.disabled = true; x.textContent = 'Saving…'; });
      setTriggerValue('save', ui.review); return;
    }
    const f = b.dataset.f || '';
    if (f.startsWith('filter:')) { ui.filter = f.slice(7); ui.show = 120; filters(); table(false); return; }
    if (f.startsWith('month:')) { ui.month = f.slice(6); ui.show = 120; filters(); table(false); return; }
    if (b.dataset.a !== undefined) {
      ui.review.actions[b.dataset.id] = b.dataset.a;
      setStateValue('review', ui.review); counts(false); filters(); table(false);
      const again = root.querySelector(`[data-f="${CSS.escape(f)}"]`); if (again) again.focus();
      announce(root, `Line updated: ${b.dataset.a}`);
    }
  };
  root.onchange = e => {
    const s = e.target.closest('select[data-c]'); if (!s) return;
    if (review) { ui.review.cats[s.dataset.c] = s.value; setStateValue('review', ui.review); counts(false); announce(root, `Category set to ${s.value}`); }
    else { s.disabled = true; s.insertAdjacentHTML('afterend', '<span class="sv">Saving…</span>'); setTriggerValue('recat', { id: Number(s.dataset.c), cat: s.value }); }
  };
  render();
}
