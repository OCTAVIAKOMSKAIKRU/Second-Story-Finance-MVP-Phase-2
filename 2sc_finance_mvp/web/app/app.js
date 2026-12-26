/* Second Story Finance, phone web app: sign-in, the second lock, statements, receipts, months, ledger, settings, and
   (Phase 3) an outbox that keeps category changes and statements on the phone until there is signal.
   Talks only to /api/v1 on this origin. The session is the API's HttpOnly cookie: this script never sees or keeps a
   token. A password is held in memory only between the password step and the code step, then dropped. */
'use strict';
(() => {
  const API = '/api/v1';
  const KEY_IN_CODE_BOX = 'That looks like the setup key. Type the key into your authenticator app, then enter the 6-digit code the app shows.';
  const state = { canPasskey: !!window.PublicKeyCredential, pending: null, session: null, st: null };
  const PAGE = 50;
  const LEAVE_OUT = 'Leave out';
  const MAX_PDF = 10 * 1024 * 1024;
  const MAX_PHOTO = 10 * 1024 * 1024;   // the API's limit for a receipt
  const SHRINK_TO = 1600;               // pixels on the long side: still legible, a fraction of a phone photo's size
  const TOL = 0.01;                     // the same tolerance as logic/validation.candidate_matches

  // ---------- the outbox: what waits on this phone until there is signal (IndexedDB) ----------
  // Holds category changes and statement PDFs, each tagged with the account that kept it, and the name of the account
  // last signed in here. Never a password, code or session token. An item leaves once it is sent, saved or discarded;
  // signing out removes that account's items, after asking.
  const outbox = (() => {
    let db;
    const open = () => db || (db = new Promise((res, rej) => {
      if (!window.indexedDB) return rej(new Error('no storage'));
      const r = indexedDB.open('ssf-outbox', 1);
      r.onupgradeneeded = () => r.result.createObjectStore('items', { keyPath: 'key' });
      r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error);
    }));
    const run = (mode, fn) => open().then(d => new Promise((res, rej) => {
      const t = d.transaction('items', mode), q = fn(t.objectStore('items'));
      t.oncomplete = () => res(q && q.result); t.onerror = () => rej(t.error); t.onabort = () => rej(t.error);
    }));
    return {
      all: () => run('readonly', s => s.getAll()).then(a => a.filter(i => i.key !== 'owner')).catch(() => []),
      get: key => run('readonly', s => s.get(key)).catch(() => undefined),
      put: item => run('readwrite', s => s.put(item)),
      del: key => run('readwrite', s => s.delete(key)).catch(() => {}),
      owner: () => run('readonly', s => s.get('owner')).then(o => o && o.username).catch(() => null),
      setOwner: username => run('readwrite', s => s.put({ key: 'owner', username })).catch(() => {}),
    };
  })();

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  // ---------- screens and messages ----------

  function message(id, text) {
    const el = $('#' + id);
    el.textContent = text || '';
    el.hidden = !text;
  }

  // ---------- first visit: an honest step counter, and picking up where you left off ----------

  const STEPS = ['Account', 'Second lock', 'First statement'];

  // Which of the three first-visit steps a screen is, or 0. Only for an account with no statement saved yet
  // (lock_required_now is true once any bank data exists), and never on the example.
  function stepFor(view) {
    if (view === 'register') return 1;
    const s = state.session;
    if (!s || s.lock_required_now || state.example) return 0;
    if (['lock', 'totp', 'codes'].includes(view)) return s.stage === 'basic' ? 2 : 0;
    if (view === 'home') return s.stage === 'aal2' ? 3 : 2;
    if (view === 'statement') return 3;
    return 0;
  }

  function drawStepper(view) {
    const n = stepFor(view), box = $('#stepper');
    box.hidden = !n;
    if (!n) return;
    $('#stepper-text').textContent = `Step ${n} of 3 · ${STEPS[n - 1]}`;
    $$('#stepper .stepper-bar li').forEach((li, i) => { li.className = i < n - 1 ? 'done' : i === n - 1 ? 'now' : ''; });
  }

  // The screen's name only, in the address after #: a refresh returns to it. Never sent to the server, nothing stored.
  const remember = v => history.replaceState(null, '', '#' + v);
  const lastView = () => location.hash.slice(1);
  const clearLast = () => history.replaceState(null, '', location.pathname);
  const RESUMABLE = new Set(['register', 'example', 'totp', 'codes', 'statement', 'receipt', 'reflect', 'ledger', 'settings']);

  function show(view, { alert, note } = {}) {
    if (view !== 'reflect') state.example = false;
    $$('[data-view]').forEach(s => { s.hidden = s.dataset.view !== view; });
    drawStepper(view);
    const here = state.example ? 'example' : view;
    if (RESUMABLE.has(here)) remember(here); else if (view !== 'loading') clearLast();
    message('alert', alert);
    message('note', note);
    const h = $(`[data-view="${view}"] h1`);
    if (h) { h.tabIndex = -1; h.focus({ preventScroll: true }); }
    window.scrollTo(0, 0);
  }

  function fail(text) { message('alert', text); message('note', ''); $('#alert').scrollIntoView({ block: 'nearest' }); }

  // ---------- the API ----------

  async function api(method, path, body) {
    const headers = { 'x-requested-with': 'ssf' };   // the API refuses cookie-signed changes without it (CSRF)
    if (body !== undefined) headers['content-type'] = 'application/json';
    let r;
    try {
      r = await fetch(API + path, { method, headers, credentials: 'same-origin', cache: 'no-store',
                                    body: body === undefined ? undefined : JSON.stringify(body) });
    } catch (e) {
      return { status: 0, data: null, error: { code: 'offline', message: 'No connection. Check your data or Wi-Fi and try again.' } };
    }
    let data = null;
    if (r.status !== 204) { try { data = await r.json(); } catch (e) { data = null; } }
    const error = (data && data.error) || (r.ok ? null : { code: 'unknown', message: 'Something went wrong. Please try again.' });
    return { status: r.status, data, error };
  }

  // A file upload: multipart, so the browser sets the content type and boundary.
  async function upload(path, file, fields = {}) {
    const fd = new FormData();
    fd.append('file', file, file.name);
    Object.keys(fields).forEach(k => fd.append(k, fields[k]));
    let r;
    try {
      r = await fetch(API + path, { method: 'POST', headers: { 'x-requested-with': 'ssf' }, credentials: 'same-origin',
                                    cache: 'no-store', body: fd });
    } catch (e) {
      return { status: 0, data: null, error: { code: 'offline', message: 'No connection, so nothing was sent. Check your data or Wi-Fi and try again.' } };
    }
    let data = null;
    try { data = await r.json(); } catch (e) { data = null; }
    const error = (data && data.error) || (r.ok ? null : { code: 'unknown', message: 'Something went wrong. Nothing was saved; please try again.' });
    return { status: r.status, data, error };
  }

  const kb = n => n < 1024 * 1024 ? Math.max(1, Math.round(n / 1024)) + ' KB' : (n / 1024 / 1024).toFixed(1) + ' MB';
  const rand = n => 'R ' + Math.abs(n).toLocaleString('en-ZA', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const dateLabel = iso => new Date(iso + 'T00:00:00').toLocaleDateString('en-ZA', { day: '2-digit', month: 'short', year: 'numeric' });

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;   // always text: statement descriptions are never parsed as HTML
    return e;
  }

  // ---------- passkeys: the API speaks base64url JSON, the browser speaks ArrayBuffers ----------

  function b64uToBuf(s) {
    const b64 = s.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (s.length % 4)) % 4);
    const bin = atob(b64), out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  }

  function bufToB64u(buf) {
    const bytes = new Uint8Array(buf);
    let bin = '';
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  const ids = list => (list || []).map(c => Object.assign({}, c, { id: b64uToBuf(c.id) }));

  function credentialJSON(c) {
    const r = c.response;
    const out = { id: c.id, rawId: bufToB64u(c.rawId), type: c.type, response: { clientDataJSON: bufToB64u(r.clientDataJSON) },
                  clientExtensionResults: c.getClientExtensionResults ? c.getClientExtensionResults() : {} };
    if (c.authenticatorAttachment) out.authenticatorAttachment = c.authenticatorAttachment;
    if (r.attestationObject) {
      out.response.attestationObject = bufToB64u(r.attestationObject);
      if (r.getTransports) out.response.transports = r.getTransports();
    }
    if (r.authenticatorData) {
      out.response.authenticatorData = bufToB64u(r.authenticatorData);
      out.response.signature = bufToB64u(r.signature);
      if (r.userHandle) out.response.userHandle = bufToB64u(r.userHandle);
    }
    return out;
  }

  function passkeyProblem(e) {
    if (e && e.name === 'NotAllowedError') return 'Nothing was changed: the request was cancelled or timed out. Try again when you are ready.';
    if (e && e.name === 'InvalidStateError') return 'This phone already has a passkey for your account.';
    return 'This browser could not use a passkey. Use your authenticator app or a recovery code instead.';
  }

  function deviceName() {
    const ua = navigator.userAgent;
    if (/iPhone/.test(ua)) return 'iPhone';
    if (/iPad/.test(ua)) return 'iPad';
    if (/Android/.test(ua)) return 'Android phone';
    if (/Macintosh/.test(ua)) return 'Mac';
    if (/Windows/.test(ua)) return 'Windows computer';
    return 'This device';
  }

  // ---------- where the session stands ----------

  // On opening the page, return to the screen this tab was on, where that is safe to redo.
  const RESUME = {
    totp: () => state.session.stage === 'basic' ? actions['start-totp']() : home({}),
    statement: () => actions['open-statement']({ note: 'Choose the file again: a refresh clears it from this page. Nothing was saved.' }),
    reflect: () => openReflect(), ledger: () => openLedger(), settings: () => openSettings(),
    receipt: () => actions['open-receipt']({ note: 'Choose the photo again: a refresh clears it from this page. Nothing was matched.' }),
    codes: () => home({ note: 'Your recovery codes are shown only once. If you did not save them, get new ones in Settings.' }),
  };

  async function refresh(opts = {}) {
    const r = await api('GET', '/sessions/current');
    const last = opts.resume ? lastView() : null;
    if (r.status === 200) {
      state.session = r.data;
      await outbox.setOwner(r.data.username);
      if (r.data.stage === 'aal2') await sendWaiting();
      if (r.data.stage === 'basic' && r.data.lock_required_now) return show('lock', opts);
      if (RESUME[last]) return RESUME[last]();
      return home(opts);
    }
    if (r.error && r.error.code === 'idle') {
      $('#idle-line').hidden = false;
      return show('password', opts);
    }
    if (r.status === 0) {
      if (state.session) return home(opts);        // already signed in on this page: carry on, the offline line shows
      const who = await outbox.owner();
      if (who) return openOffline(who);
    }
    if (r.status === 0 || r.status >= 500) return show('welcome', { alert: r.error.message });
    if (last === 'example') return openExample();
    if (last === 'register') return show('register');
    show('welcome', opts);
  }

  async function drawOutbox() {
    const me = state.session && state.session.username, items = await outbox.all();
    const mine = items.filter(i => i.owner === me), sts = mine.filter(i => i.kind === 'statement');
    const rel = mine.filter(i => i.kind === 'relabel').length, other = items.some(i => i.owner !== me);
    const list = $('#ob-list'); list.textContent = '';
    sts.forEach(i => {
      const li = el('li'), b = el('button', 'link', 'Check it now');
      b.type = 'button'; b.dataset.checkQueued = i.key;
      li.append(el('span', '', `${i.name} · ${kb(i.size)}`), b); list.append(li);
    });
    $('#ob-relabels').hidden = !rel;
    $('#ob-relabels').textContent = `${rel} category change${rel === 1 ? '' : 's'} not sent yet. ${rel === 1 ? 'It goes' : 'They go'} by itself when there is signal.`;
    $('#ob-other').hidden = !other;
    $('#home-outbox').hidden = !sts.length && !rel && !other;
  }

  // Sends the category changes this account kept while offline. Stops at the first failed connection; a line that is
  // no longer in the ledger is dropped. Statements are never sent here: they are checked by hand, then reviewed.
  async function sendWaiting() {
    const me = state.session && state.session.username;
    let sent = 0;
    for (const i of (await outbox.all()).filter(x => x.owner === me && x.kind === 'relabel')) {
      const r = await api('PATCH', '/transactions/' + i.tx, { category: i.category });
      if (r.status === 0 || r.status === 401 || r.status === 403 || r.status >= 500) break;
      await outbox.del(i.key);
      if (!r.error) sent++;
    }
    if (sent) state.sentNote = `${sent} category change${sent === 1 ? '' : 's'} kept on this phone ${sent === 1 ? 'was' : 'were'} sent.`;
  }

  async function openOffline(who) {
    $('#off-name').textContent = who;
    $('#off-pick').reset();
    const n = (await outbox.all()).filter(i => i.owner === who).length;
    $('#off-waiting').textContent = n ? `${n} item${n === 1 ? '' : 's'} already waiting on this phone.` : '';
    show('offline');
  }

  async function keepStatement(file, owner) {
    const key = `statement:${owner}:${Date.now()}`;
    await outbox.put({ key, kind: 'statement', owner, file, name: file.name, size: file.size, at: new Date().toISOString() });
    return key;
  }

  function home(opts) {
    const s = state.session;
    if (state.sentNote) { opts = Object.assign({}, opts, { note: [opts && opts.note, state.sentNote].filter(Boolean).join(' ') }); state.sentNote = null; }
    drawOutbox();
    $('#home-name').textContent = s.username;
    $('#home-lock').hidden = s.stage !== 'basic';
    $('#home-passkey').hidden = !(s.stage === 'aal2' && state.canPasskey && s.lock && s.lock.passkeys === 0);
    $('#home-codes').hidden = !(s.stage === 'aal2' && s.lock && s.lock.enabled);
    $('#home-money').hidden = s.stage !== 'aal2';
    $('#home-receipt').hidden = s.stage !== 'aal2';
    if (s.lock) $('#home-codes-left').textContent = s.lock.recovery_left === 1 ? '1 unused code left.' : s.lock.recovery_left + ' unused codes left.';
    show('home', opts);
  }

  // ---------- a receipt: photo, amount, the payment ----------
  // The server keeps only a fingerprint of the photo (to refuse the same photo twice) and a label with the amount,
  // never the image. So the phone sends a smaller copy: it costs a fraction of the data, and the copy carries no
  // location or camera details.

  async function openReceipt(opts) {
    const r = await api('GET', '/transactions');
    if (r.error) return r.error.code === 'lock_required' ? show('lock', { alert: r.error.message }) : fail(r.error.message);
    const open = r.data.transactions.filter(t => t.amount < 0 && !t.receipt_matched);
    if (!open.length) {
      return home({ note: r.data.transactions.length ? 'Every payment in your ledger already has a receipt.'
                                                    : 'Save a statement first: a receipt is matched to a payment in your ledger.' });
    }
    state.rc = { open, photo: null };
    $('#rc-form').reset();
    $('#rc-size').textContent = 'A JPEG or PNG. Only a fingerprint of it and the amount are kept, never the photo.';
    drawCandidates();
    show('receipt', opts);
  }

  function amountOf(text) {                       // "1 249,99", "R1,249.99" and "249.99" all read as numbers
    let t = String(text || '').replace(/[R\s\u00a0]/gi, '');
    if (/,\d{1,2}$/.test(t)) t = t.replace(/\./g, '').replace(',', '.'); else t = t.replace(/,/g, '');
    const n = Number(t);
    return Number.isFinite(n) && n > 0 && n < 1e9 ? Math.round(n * 100) / 100 : 0;
  }

  function drawCandidates() {
    const amount = amountOf($('#rc-amount').value);
    const c = amount ? state.rc.open.filter(t => Math.abs(Math.abs(t.amount) - amount) <= TOL) : [];
    const box = $('#rc-cands'); box.textContent = '';
    c.forEach((t, i) => {
      const li = el('li'), lab = el('label'), inp = el('input');
      inp.type = 'radio'; inp.name = 'tx'; inp.value = t.id; inp.checked = c.length === 1 || i === 0;
      lab.append(inp, el('span', '', `${dateLabel(t.date)} · ${t.description.slice(0, 40)} · ${rand(t.amount)}`));
      li.append(lab); box.append(li);
    });
    $('#rc-pick').hidden = !c.length;
    $('#rc-go').hidden = !c.length;
    const none = $('#rc-none');
    none.hidden = !!c.length || !$('#rc-amount').value.trim();
    none.textContent = amount ? `No unmatched payment of exactly ${rand(amount)} in your ledger. Check the amount, or save the statement that covers this date first.`
                              : 'Type the amount as it is on the slip, for example 249.99.';
  }

  // A smaller JPEG of the photo, drawn on the phone. Falls back to the original when the browser cannot draw it.
  async function shrink(file) {
    if (!window.createImageBitmap || !document.createElement('canvas').toBlob) return file;
    try {
      const img = await createImageBitmap(file);
      const k = Math.min(1, SHRINK_TO / Math.max(img.width, img.height));
      const cv = document.createElement('canvas');
      cv.width = Math.round(img.width * k); cv.height = Math.round(img.height * k);
      cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
      if (img.close) img.close();
      const blob = await new Promise(res => cv.toBlob(res, 'image/jpeg', 0.8));
      if (!blob || blob.size >= file.size) return file;
      return new File([blob], (file.name || 'receipt').replace(/\.[^.]*$/, '') + '.jpg', { type: 'image/jpeg' });
    } catch (e) { return file; }
  }

  // Checks a statement: a file chosen now, or one kept on this phone (key). No signal: it is kept for later instead.
  async function checkFile(file, key) {
    if (!file) return fail('Choose your PDF statement first.');
    if (file.size > MAX_PDF) return fail(`This file is ${kb(file.size)}. The limit is 10 MB: download the statement again as a PDF from your bank.`);
    message('note', `Checking ${file.name} (${kb(file.size)})…`);
    const r = navigator.onLine === false ? { status: 0, error: {} } : await upload('/statements/check', file);
    if (r.status === 0) {
      message('note', '');
      if (key) return home({ alert: 'Still no signal. The statement stays on this phone; try again when you have signal.' });
      try { await keepStatement(file, state.session.username); }
      catch (e) { return fail('No signal, and this phone cannot keep the file. Try again when you have signal.'); }
      return home({ note: `No signal. ${file.name} is kept on this phone: tap Check it now under Waiting on this phone when you have signal.` });
    }
    if (r.error) {
      message('note', '');
      if (r.error.code === 'lock_required') return show('lock', { alert: r.error.message });
      return fail(r.error.message);
    }
    if (key) openStatement();
    state.st = { file, data: r.data, actions: {}, shown: PAGE, replace: false, key };
    $('#st-pick').hidden = true;
    $('#st-name').textContent = file.name;
    $('#st-result').hidden = false;
    $('#st-replace-warn').hidden = true;
    const saved = r.data.already_saved;
    $('#st-dup').hidden = !saved;
    $('#st-review').hidden = !!saved;
    message('alert', '');
    if (saved) {
      const when = saved.saved_on ? ` on ${dateLabel(saved.saved_on)}` : '';
      $('#st-dup-when').textContent = `Saved${when} as “${saved.name || 'Statement'}”. Its lines are in your ledger, so there is nothing you need to do.`;
      message('note', '');
      $('#st-dup').scrollIntoView({ block: 'nearest' });
      return;
    }
    drawCounts(); drawLines();
    const open = r.data.lines.filter(l => l.flagged).length;
    message('note', `Read ${r.data.report.rows_read} lines. ${open ? open + ' need your decision.' : 'Every line agrees with the balance.'}`);
  }

  // A kept statement leaves the phone once it is saved, discarded, or found already saved.
  async function doneWithQueued() { if (st() && st().key) await outbox.del(st().key); }

  // ---------- a statement: choose, check, decide, save ----------

  function openStatement(opts) {
    state.st = null;
    $('#st-pick').reset();
    $('#st-pick').hidden = false;
    $('#st-result').hidden = true;
    $('#st-size').textContent = 'Up to 10 MB. The PDF itself is never stored: its lines are read on our server and kept only if you save them.';
    show('statement', opts);
  }

  const st = () => state.st;
  const isOpening = l => l.check === 'opening';
  const actionOf = l => (l.flagged ? (st().actions[l.index] || l.action) : '');
  const leftOut = l => isOpening(l) || actionOf(l) === LEAVE_OUT;

  function drawCounts() {
    const { data } = st(), lines = data.lines;
    const ok = lines.filter(l => l.check === 'ok').length, open = lines.filter(l => l.flagged).length;
    const toSave = lines.filter(l => !leftOut(l)).length;
    const items = [['Rows read', data.report.rows_read, ''], ['Agree with the balance', ok, ''],
                   ['Need your decision', open, open ? 'f' : ''], ['Duplicates ignored', data.report.duplicates_ignored || 0, '']];
    const ul = $('#st-counts'); ul.textContent = '';
    items.forEach(([label, n, cls]) => { const li = el('li', cls); li.append(el('b', '', String(n)), label); ul.append(li); });
    const changed = Object.keys(st().actions).length;
    let hint = open ? `${open} line${open === 1 ? '' : 's'} flagged, shown first. Each has a suggested decision${changed ? `; you changed ${changed}` : ''}. Nothing is dropped unless you choose it.`
                    : 'Every line agrees with the running balance.';
    hint += ` Saving sends the file once more (${kb(st().file.size)}).`;
    $('#st-hint').textContent = hint;
    const verb = st().replace ? 'Replace with' : 'Save';
    const label = toSave ? `${verb} ${toSave} line${toSave === 1 ? '' : 's'}${st().replace ? '' : ' to ledger'}` : 'Nothing to save';
    ['#st-save-top', '#st-save-bottom'].forEach(id => { $(id).textContent = label; $(id).disabled = !toSave; });
  }

  function lineItem(l) {
    const li = el('li', (l.flagged ? 'bad ' : '') + (leftOut(l) ? 'out' : ''));
    const row = el('div', 'row');
    row.append(el('span', 'desc', l.description), el('span', 'amt' + (l.amount < 0 ? ' neg' : ''), (l.amount < 0 ? '−' : '') + rand(l.amount)));
    li.append(row, el('div', 'meta', dateLabel(l.date) + (isOpening(l) ? ' · opening balance, not stored' : ' · balance ' + rand(l.balance))));
    if (l.flagged) {
      li.append(el('p', 'iss', l.issue));
      const acts = el('div', 'acts');
      acts.setAttribute('role', 'group');
      acts.setAttribute('aria-label', 'Decision for ' + l.description);
      st().data.actions.filter(a => a !== 'Use balance difference' || l.expected_amount !== null).forEach(a => {
        const b = el('button', '', a === 'Use balance difference' && l.expected_amount !== null ? `${a} (${rand(l.expected_amount)})` : a);
        b.type = 'button';
        b.dataset.decide = l.index + '|' + a;
        b.setAttribute('aria-pressed', String(actionOf(l) === a));
        acts.append(b);
      });
      li.append(acts);
    }
    return li;
  }

  function drawLines() {
    const lines = st().data.lines;
    const ordered = lines.filter(l => l.flagged).concat(lines.filter(l => !l.flagged));
    const list = $('#st-lines'); list.textContent = '';
    ordered.slice(0, st().shown).forEach(l => list.append(lineItem(l)));
    $('#st-more').hidden = ordered.length <= st().shown;
  }

  // ---------- Reflect, ledger, settings ----------

  const monthLabel = m => m === 'all' ? 'All months' : new Date(m + '-01T00:00:00').toLocaleDateString('en-ZA', { month: 'short', year: 'numeric' });

  function pills(box, months, current, attr) {
    box.textContent = '';
    ['all'].concat(months).forEach(m => {
      const b = el('button', '', monthLabel(m));
      b.type = 'button'; b.dataset[attr] = m; b.setAttribute('aria-pressed', String(m === current));
      box.append(b);
    });
  }

  function drawReflect() {
    const { data, month } = state.rf;
    pills($('#rf-months'), data.months, month, 'rfMonth');
    const p = data.periods[month];
    const k = $('#rf-kpis'); k.textContent = '';
    [['Income', rand(p.income), ''], ['Real spending', rand(p.spend), ''],
     ['Net saved', (p.net < 0 ? '−' : '') + rand(p.net), p.net < 0 ? 'neg' : ''], ['Savings rate', p.rate.toFixed(1) + '%', p.rate < 0 ? 'neg' : '']]
      .forEach(([label, v, cls]) => { const li = el('li', cls); li.append(el('b', '', v), label); k.append(li); });
    const bars = $('#rf-bars'); bars.textContent = '';
    const cats = Object.entries(p.by_cat).sort((a, b) => b[1] - a[1]);
    const top = cats.length ? cats[0][1] : 1;
    if (!cats.length) bars.append(el('li', 'muted', 'No spending in this period.'));
    cats.forEach(([c, v]) => {
      const li = el('li'), row = el('div', 'row');
      row.append(el('span', '', c), el('span', 'amt', rand(v)));
      const bar = el('i'); bar.style.width = Math.max(1, v / top * 100) + '%';
      li.append(row, bar); bars.append(li);
    });
    const notes = [];
    if (p.returned) notes.push(`${rand(p.returned)} came back as reversals and is taken off spending.`);
    if (p.other_credits) notes.push(`${rand(p.other_credits)} came in that is not counted as income (Other Credits).`);
    const aside = Object.entries(p.set_aside || {});
    if (aside.length) notes.push('Set aside, not spending: ' + aside.map(([c, v]) => `${c} ${rand(v)}`).join(', ') + '.');
    $('#rf-aside').textContent = notes.join(' ');
    const q = state.example ? null : data.income_question;
    $('#rf-example').hidden = $('#rf-example-cta').hidden = !state.example;
    $('#rf-income-q').hidden = !q;
    if (q) $('#rf-q-line').textContent = `${q.example} · ${rand(q.amount)} · ${q.months > 1 ? 'seen in ' + q.months + ' months' : 'seen once'}`;
  }

  // The example: made-up months in the same shape as /summary. Totals are worked out from the lines, so they add up.
  const EXAMPLE = {
    income: { '2026-08': 18500, '2026-09': 18500, '2026-10': 19200 },
    other: { '2026-10': 500 },
    aside: 1000,
    cats: {
      '2026-08': { 'Rent & Accommodation': 6500, 'Groceries & Essentials': 3120.40, 'Transport & Travel': 1480, 'Health & Insurance': 1150,
                   'Entertainment': 640, 'Bank Fees': 214.50, 'General Spending': 1890.35 },
      '2026-09': { 'Rent & Accommodation': 6500, 'Groceries & Essentials': 2960.15, 'Transport & Travel': 1610, 'Health & Insurance': 1150,
                   'Entertainment': 410, 'Bank Fees': 198.50, 'General Spending': 2275.90 },
      '2026-10': { 'Rent & Accommodation': 6500, 'Groceries & Essentials': 3305.80, 'Transport & Travel': 1395, 'Health & Insurance': 1150,
                   'Entertainment': 880, 'Bank Fees': 221, 'General Spending': 1640.25 },
    },
  };
  const cents = x => Math.round(x * 100) / 100;

  function exampleSummary() {
    const months = Object.keys(EXAMPLE.cats).sort(), periods = {};
    const all = { income: 0, spend: 0, returned: 0, other_credits: 0, by_cat: {}, set_aside: { 'Emergency Fund': 0 } };
    months.forEach(m => {
      const by_cat = EXAMPLE.cats[m], spend = cents(Object.values(by_cat).reduce((a, b) => a + b, 0));
      const income = EXAMPLE.income[m], net = cents(income - spend), other = EXAMPLE.other[m] || 0;
      periods[m] = { income, spend, net, rate: net / income * 100, returned: 0, other_credits: other, by_cat,
                     set_aside: { 'Emergency Fund': EXAMPLE.aside } };
      all.income += income; all.spend = cents(all.spend + spend); all.other_credits += other;
      all.set_aside['Emergency Fund'] += EXAMPLE.aside;
      Object.entries(by_cat).forEach(([c, v]) => { all.by_cat[c] = cents((all.by_cat[c] || 0) + v); });
    });
    all.net = cents(all.income - all.spend); all.rate = all.net / all.income * 100;
    periods.all = all;
    return { months, periods, income_question: null };
  }

  function openExample() {
    state.example = true;
    state.rf = { data: exampleSummary(), month: 'all' };
    drawReflect();
    show('reflect');
  }

  async function openReflect(opts) {
    state.example = false;
    const r = await api('GET', '/summary');
    if (r.error) return r.error.code === 'lock_required' ? show('lock', { alert: r.error.message }) : fail(r.error.message);
    if (!r.data.months.length) return home({ note: 'Your months appear once a statement is saved. Start with Check a statement.' });
    state.rf = { data: r.data, month: (state.rf && r.data.periods[state.rf.month]) ? state.rf.month : 'all' };
    drawReflect();
    show('reflect', opts);
  }

  async function answerIncome(category, note) {
    const q = state.rf && state.rf.data.income_question;
    if (!q) return;
    const r = await api('POST', '/rules', { pattern: q.pattern, category, relabel: true });
    if (r.error) return fail(r.error.message);
    return openReflect({ note: note(r.data.lines_relabelled) });
  }

  function ledgerItem(t) {
    const li = el('li');
    const row = el('div', 'row');
    row.append(el('span', 'desc', t.description), el('span', 'amt' + (t.amount < 0 ? ' neg' : ''), (t.amount < 0 ? '−' : '') + rand(t.amount)));
    li.append(row, el('div', 'meta', dateLabel(t.date) + (t.receipt_matched ? ' · receipt matched' : '')));
    const sel = el('select');
    sel.dataset.tx = t.id;
    sel.setAttribute('aria-label', 'Category for ' + t.description);
    state.lg.cats.forEach(c => { const o = el('option', '', c); o.selected = c === t.category; sel.append(o); });
    li.append(sel, el('span', 'saving'));
    return li;
  }

  function drawLedger() {
    const { tx, month, shown } = state.lg;
    const months = [...new Set(tx.map(t => t.date.slice(0, 7)))].sort();
    pills($('#lg-months'), months, month, 'lgMonth');
    const list = tx.filter(t => month === 'all' || t.date.startsWith(month));
    const box = $('#lg-lines'); box.textContent = '';
    list.slice(0, shown).forEach(t => box.append(ledgerItem(t)));
    $('#lg-more').hidden = list.length <= shown;
  }

  async function openLedger(opts) {
    const r = await api('GET', '/transactions');
    if (r.error) return r.error.code === 'lock_required' ? show('lock', { alert: r.error.message }) : fail(r.error.message);
    if (!r.data.transactions.length) return home({ note: 'Your ledger fills up once a statement is saved.' });
    state.lg = { tx: r.data.transactions, cats: r.data.categories, month: 'all', shown: PAGE };
    drawLedger();
    show('ledger', opts);
  }

  async function relabel(sel) {
    const t = state.lg.tx.find(x => String(x.id) === sel.dataset.tx);
    const before = t.category, after = sel.value, tag = sel.nextElementSibling;
    sel.disabled = true; tag.textContent = 'Saving…';
    const r = await api('PATCH', '/transactions/' + t.id, { category: after });
    sel.disabled = false;
    if (r.status === 0) {
      const owner = state.session.username;
      try { await outbox.put({ key: `relabel:${owner}:${t.id}`, kind: 'relabel', owner, tx: t.id, category: after }); }
      catch (e) { sel.value = before; tag.textContent = ''; return fail('No signal, and this phone cannot keep the change. The line keeps its old category.'); }
      t.category = after; tag.textContent = 'Kept on this phone: sent when there is signal';
      return;
    }
    if (r.error) { sel.value = before; tag.textContent = ''; return fail(r.error.message + ' The line keeps its old category.'); }
    t.category = after; tag.textContent = 'Saved';
  }

  async function openSettings(opts) {
    const [pk, cs] = await Promise.all([api('GET', '/passkeys'), api('GET', '/consent')]);
    const list = $('#set-passkeys'); list.textContent = '';
    if (pk.error) list.append(el('li', 'muted', pk.error.message));
    else if (!pk.data.passkeys.length) list.append(el('li', 'muted', 'None yet. Sign in with a code for now.'));
    else pk.data.passkeys.forEach(k => {
      const li = el('li'), txt = el('span', '', `${k.name} · added ${dateLabel(String(k.created_at).slice(0, 10))}`);
      const b = el('button', 'link', 'Remove'); b.type = 'button'; b.dataset.removePasskey = k.passkey_id; b.dataset.name = k.name;
      li.append(txt, b); list.append(li);
    });
    if (!cs.error) {
      const t = cs.data.text, d = cs.data.decision;
      $('#set-consent-title').textContent = t.title;
      $('#set-consent-body').textContent = t.body;
      $('#set-consent-never').textContent = t.never;
      const current = d && d.version === cs.data.current_version;
      $('#set-consent-now').textContent = !current ? 'You have not answered yet. It stays off until you say yes.'
        : d.granted ? 'Now: on. You can turn it off at any time.' : 'Now: off.';
    }
    $('#home-codes').hidden = !(state.session && state.session.lock && state.session.lock.enabled);
    if (state.session && state.session.lock) {
      const n = state.session.lock.recovery_left;
      $('#home-codes-left').textContent = n === 1 ? '1 unused code left.' : n + ' unused codes left.';
    }
    show('settings', opts);
  }

  async function decideConsent(granted) {
    const r = await api('PUT', '/consent', { granted });
    if (r.error) return fail(r.error.message);
    return openSettings({ note: granted ? 'Thank you. Usage counts are on.' : 'Understood. Nothing about your use is sent.' });
  }

  function showCodes(codes, note) {
    $('#codes-list').textContent = codes.join('\n');
    show('codes', { note });
  }

  // ---------- actions ----------

  async function signedIn(data) {
    state.pending = null;
    $('#idle-line').hidden = true;
    if (data && data.recovery_code_replacement) {
      return showCodes([data.recovery_code_replacement], 'That recovery code is now used up. Here is its replacement: save it with the others.');
    }
    return refresh();
  }

  const actions = {
    async 'passkey-sign-in'() {
      const o = await api('POST', '/sessions/passkey/options');
      if (o.error) return fail(o.error.message);
      const pk = o.data.publicKey;
      let cred;
      try {
        cred = await navigator.credentials.get({ publicKey: Object.assign({}, pk, { challenge: b64uToBuf(pk.challenge),
                                                 allowCredentials: ids(pk.allowCredentials) }) });
      } catch (e) { return fail(passkeyProblem(e)); }
      const r = await api('POST', '/sessions/passkey', { credential: credentialJSON(cred) });
      if (r.error) return fail(r.error.message);
      return signedIn(r.data);
    },

    async 'add-passkey'() {
      const o = await api('POST', '/passkeys/options');
      if (o.error) return fail(o.error.message);
      const pk = o.data.publicKey;
      let cred;
      try {
        cred = await navigator.credentials.create({ publicKey: Object.assign({}, pk, { challenge: b64uToBuf(pk.challenge),
          user: Object.assign({}, pk.user, { id: b64uToBuf(pk.user.id) }), excludeCredentials: ids(pk.excludeCredentials) }) });
      } catch (e) { return fail(passkeyProblem(e)); }
      const r = await api('POST', '/passkeys', { credential: credentialJSON(cred), name: deviceName() });
      if (r.error) return fail(r.error.message);
      if (r.data.recovery_codes && r.data.recovery_codes.length) {
        return showCodes(r.data.recovery_codes, 'The second lock is on. Next time, sign in with your fingerprint.');
      }
      return refresh({ note: 'Fingerprint sign-in is on.' });
    },

    async 'start-totp'() {
      const r = await api('POST', '/second-factor');
      if (r.error) return fail(r.error.message);
      $('#totp-key').textContent = r.data.secret_grouped;
      $('#totp-link').href = r.data.otpauth_url;
      // The server's own SVG, parsed as SVG (not HTML) and only drawing elements kept: no script can come with it.
      const svg = new DOMParser().parseFromString(r.data.qr_svg || '', 'image/svg+xml').documentElement;
      const box = $('#totp-qr');
      if (svg && svg.nodeName === 'svg' && !svg.querySelector('script,foreignObject')) {
        box.replaceChildren(document.importNode(svg, true)); box.hidden = false;
      } else { box.replaceChildren(); box.hidden = true; }
      $('#totp-in').value = '';
      show('totp');
    },

    'not-now'() { return home({}); },

    'open-example'() { return openExample(); },

    'open-statement'(opts) {
      if (state.session && state.session.stage !== 'aal2') {
        return show('lock', { note: 'Add the second lock first: it protects your bank statements.' });
      }
      return openStatement(opts);
    },

    'back-home'() { state.st = null; return refresh(); },

    'more-lines'() { st().shown += PAGE; drawLines(); },

    'open-reflect'() { return openReflect(); },
    'open-ledger'() { return openLedger(); },
    'open-receipt'(opts) {
      if (state.session && state.session.stage !== 'aal2') return show('lock', { note: 'Add the second lock first: it protects your ledger.' });
      return openReceipt(opts);
    },
    'open-settings'() { return openSettings(); },
    'more-ledger'() { state.lg.shown += PAGE; drawLedger(); },
    'income-yes'() { return answerIncome('Monthly Income', n => `Income counted: ${n} line${n === 1 ? '' : 's'} now Monthly Income. Future statements follow.`); },
    'income-no'() { return answerIncome('Other Credits', () => 'Noted. Lines like this stay Other Credits, and you will not be asked again.'); },
    'consent-yes'() { return decideConsent(true); },
    'consent-no'() { return decideConsent(false); },

    async 'keep-saved'() { await doneWithQueued(); state.st = null; return refresh({ note: 'Nothing changed. Your saved copy is as it was.' }); },

    'try-again'() { return refresh(); },

    async 'discard-other'() {
      const me = state.session && state.session.username;
      for (const i of (await outbox.all()).filter(x => x.owner !== me)) await outbox.del(i.key);
      return drawOutbox();
    },

    'replace-mode'() {
      st().replace = true;
      $('#st-dup').hidden = true;
      $('#st-review').hidden = false;
      $('#st-replace-warn').hidden = false;
      drawCounts(); drawLines();
      $('#st-replace-warn').scrollIntoView({ block: 'start' });
    },

    async 'discard-statement'() { await doneWithQueued(); openStatement({ note: 'Discarded. Nothing was saved.' }); },

    async 'save-statement'() {
      if (!st()) return;
      ['#st-save-top', '#st-save-bottom'].forEach(id => { $(id).disabled = true; $(id).textContent = 'Saving…'; });
      const fields = { review: JSON.stringify({ actions: st().actions }) };
      if (st().replace) fields.replace = '1';
      const r = await upload('/statements', st().file, fields);
      if (r.error) {
        drawCounts();
        if (r.error.code === 'lock_required') return show('lock', { alert: r.error.message });
        return fail(r.error.message + (r.status === 0 ? '' : ' Nothing was saved.'));
      }
      await doneWithQueued();
      const d = r.data;
      const n = `${d.inserted} line${d.inserted === 1 ? '' : 's'}`;
      let note = d.replaced ? `Replaced. Your saved copy of this statement now holds this read: ${n}.`
               : d.already_saved ? 'This statement was already in your ledger. Nothing was added twice.'
               : `Saved ${n} to your ledger.`;
      if (state.session && !state.session.lock_required_now && d.inserted) note += ' That was the last of the 3 first steps.';
      if (d.already_in_ledger) note += ` ${d.already_in_ledger} ${d.already_in_ledger === 1 ? 'was' : 'were'} already there and ${d.already_in_ledger === 1 ? 'was' : 'were'} not added twice.`;
      state.st = null;
      return refresh({ note });
    },

    async 'replace-codes'() {
      if (!window.confirm('Replace your recovery codes? Every old code stops working now, and you will need to save the new ones.')) return;
      const r = await api('POST', '/second-factor/recovery-codes');
      if (r.error) return fail(r.error.message);
      return showCodes(r.data.recovery_codes, 'New recovery codes. The old ones no longer work.');
    },

    async 'copy-codes'() {
      try {
        await navigator.clipboard.writeText($('#codes-list').textContent);
        message('note', 'Copied. Paste them somewhere safe, away from this device.');
      } catch (e) {
        message('note', 'Could not copy here. Select the codes and copy them, or write them down.');
      }
    },

    'codes-saved'() { return refresh({ note: 'Codes saved.' }); },

    async 'sign-out'() {
      const me = state.session && state.session.username;
      const mine = (await outbox.all()).filter(i => i.owner === me);
      if (mine.length && !window.confirm(`${mine.length} item${mine.length === 1 ? ' is' : 's are'} waiting on this phone and not sent yet. Sign out and remove ${mine.length === 1 ? 'it' : 'them'}?`)) return;
      for (const i of mine) await outbox.del(i.key);
      await outbox.setOwner(null);
      await api('DELETE', '/sessions/current');
      state.session = null;
      clearLast();
      show('welcome', { note: 'Signed out.' });
    },
  };

  const forms = {
    async password(f) {
      const username = f.username.value.trim(), password = f.password.value;
      if (!username || !password) return fail('Enter your username and password.');
      const r = await api('POST', '/sessions', { username, password });
      if (r.error && r.error.code === 'code_required') {
        state.pending = { username, password };
        f.password.value = '';
        $('#code-in').value = '';
        return show('code');
      }
      f.password.value = '';
      if (r.error) return fail(r.error.message);
      return signedIn(r.data);
    },

    async code(f) {
      if (!state.pending) return show('password', { alert: 'Enter your password again.' });
      const code = f.code.value.trim();
      if (!code) return fail('Enter the 6-digit code, or a recovery code.');
      const r = await api('POST', '/sessions', Object.assign({ code }, state.pending));
      if (r.error) {
        if (r.error.code === 'locked') state.pending = null;
        return fail(r.error.message);
      }
      return signedIn(r.data);
    },

    async register(f) {
      const username = f.username.value.trim(), password = f.password.value;
      const r = await api('POST', '/users', { username, password });
      if (r.error) return fail(r.error.message);
      const s = await api('POST', '/sessions', { username, password });
      f.password.value = '';
      if (s.error) return show('password', { alert: s.error.message });
      state.pending = null;
      return refresh({ note: 'Account ready. Have a look around.' });
    },

    async check(f) { return checkFile(f.file.files[0], null); },

    async queue(f) {
      const file = f.file.files[0];
      if (!file) return fail('Choose your PDF statement first.');
      if (file.size > MAX_PDF) return fail(`This file is ${kb(file.size)}. The limit is 10 MB.`);
      try { await keepStatement(file, $('#off-name').textContent); }
      catch (e) { return fail('This phone cannot keep the file. Try again when you have signal.'); }
      return openOffline($('#off-name').textContent).then(() => message('note', `${file.name} is kept on this phone. When you have signal, open the app and tap Check it now.`));
    },
    async receipt(f) {
      const file = f.file.files[0], amount = amountOf(f.amount.value), pick = f.querySelector('input[name=tx]:checked');
      if (!file) return fail('Choose or take a photo of the receipt first.');
      if (!amount) return fail('Type the amount on the receipt, for example 249.99.');
      if (!pick) return fail('Choose the payment this receipt is for.');
      const t = state.rc.open.find(x => String(x.id) === pick.value);
      message('note', 'Preparing the photo…');
      const small = await shrink(file);           // a photo the phone can draw (HEIC included) becomes a JPEG here
      if (!/^image\/(jpeg|png)$/.test(small.type)) { message('note', ''); return fail('The receipt must be a JPEG or PNG photo.'); }
      if (small.size > MAX_PHOTO) { message('note', ''); return fail(`This photo is ${kb(small.size)}. The limit is 10 MB: take it again at a lower size.`); }
      message('note', `Sending ${kb(small.size)}…`);
      const r = await upload('/receipts', small, { transaction_id: String(t.id), amount: amount.toFixed(2) });
      message('note', '');
      if (r.error) {
        if (r.error.code === 'lock_required') return show('lock', { alert: r.error.message });
        return fail(r.error.message + (r.status === 0 ? '' : ' Nothing was matched.'));
      }
      state.rc = null;
      return refresh({ note: `Receipt matched: ${dateLabel(t.date)} · ${t.description.slice(0, 40)} · ${rand(t.amount)}.` });
    },

    async totp(f) {
      const entered = f.code.value.replace(/\s/g, '');
      if (!entered) return fail('Enter the 6-digit code your authenticator app shows.');
      if (entered.length > 6 || /[a-z]/i.test(entered)) return fail(KEY_IN_CODE_BOX);
      const r = await api('POST', '/second-factor/confirm', { code: entered });
      if (r.error) return fail(r.error.message);
      return showCodes(r.data.recovery_codes, 'The second lock is on.');
    },
  };

  // ---------- wiring ----------

  async function busy(button, work) {
    if (button) button.disabled = true;
    try { await work(); } finally { if (button) button.disabled = false; }
  }

  document.addEventListener('change', e => {
    if (e.target.matches('select[data-tx]')) { relabel(e.target); return; }
    if (e.target.id === 'rc-file' && e.target.files[0]) {
      const n = e.target.files[0].size;
      $('#rc-size').textContent = `${kb(n)} as taken. A smaller copy is sent, usually a few hundred KB; only its fingerprint is kept.`;
      return;
    }
    if (e.target.id === 'st-file' && e.target.files[0]) {
      const n = e.target.files[0].size;
      $('#st-size').textContent = n > MAX_PDF ? `${kb(n)}: over the 10 MB limit.` : `${kb(n)}. Checking it uses about that much data.`;
    }
  });

  document.addEventListener('click', e => {
    const mb = e.target.closest('[data-rf-month],[data-lg-month]');
    if (mb) {
      if (mb.dataset.rfMonth) { state.rf.month = mb.dataset.rfMonth; drawReflect(); }
      else { state.lg.month = mb.dataset.lgMonth; state.lg.shown = PAGE; drawLedger(); }
      return;
    }
    const cq = e.target.closest('[data-check-queued]');
    if (cq) {
      busy(cq, async () => {
        const i = await outbox.get(cq.dataset.checkQueued);
        if (!i) return drawOutbox();
        return checkFile(i.file, i.key);
      });
      return;
    }
    const rm = e.target.closest('[data-remove-passkey]');
    if (rm) {
      if (!window.confirm(`Remove ${rm.dataset.name}? It will no longer sign you in.`)) return;
      busy(rm, async () => {
        const r = await api('DELETE', '/passkeys/' + rm.dataset.removePasskey);
        if (r.error) return fail(r.error.message);
        const s = await api('GET', '/sessions/current'); if (s.status === 200) state.session = s.data;
        return openSettings({ note: `${rm.dataset.name} removed.` });
      });
      return;
    }
    const dec = e.target.closest('[data-decide]');
    if (dec && st()) {
      const [i, a] = [Number(dec.dataset.decide.split('|')[0]), dec.dataset.decide.slice(dec.dataset.decide.indexOf('|') + 1)];
      const line = st().data.lines.find(l => l.index === i);
      if (a === line.action) delete st().actions[i]; else st().actions[i] = a;
      const li = dec.closest('li');
      li.replaceWith(lineItem(line));
      drawCounts();
      const again = $(`[data-decide="${CSS.escape(dec.dataset.decide)}"]`); if (again) again.focus();
      return;
    }
    const go = e.target.closest('[data-go]');
    if (go) { e.preventDefault(); if (go.dataset.go !== 'password') $('#idle-line').hidden = true; return show(go.dataset.go); }
    const act = e.target.closest('[data-action]');
    if (act && actions[act.dataset.action]) { e.preventDefault(); busy(act, () => actions[act.dataset.action]()); }
  });

  document.addEventListener('input', e => { if (e.target.id === 'rc-amount' && state.rc) drawCandidates(); });

  document.addEventListener('submit', e => {
    const f = e.target.closest('[data-form]');
    if (!f || !forms[f.dataset.form]) return;
    e.preventDefault();
    busy(f.querySelector('[type=submit]'), () => forms[f.dataset.form](f));
  });

  // Signal comes and goes: say so, and send what waits as soon as it is back.
  const drawSignal = () => { $('#offline').hidden = navigator.onLine !== false; };
  window.addEventListener('offline', drawSignal);
  window.addEventListener('online', async () => {
    drawSignal();
    const v = ($$('[data-view]').find(x => !x.hidden) || {}).dataset;
    if (v && v.view === 'offline') return refresh();
    if (!state.session || state.session.stage !== 'aal2') return;
    await sendWaiting();
    if (state.sentNote) { message('note', state.sentNote); state.sentNote = null; }
    if (v && v.view === 'home') drawOutbox();
  });
  drawSignal();
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});

  $$('[data-needs-passkey]').forEach(el => { el.hidden = !state.canPasskey; });
  $$('[data-no-passkey]').forEach(el => { el.hidden = state.canPasskey; });
  refresh({ resume: true });
})();
