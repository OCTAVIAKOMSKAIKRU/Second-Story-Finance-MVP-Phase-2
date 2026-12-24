/* Second Story Finance, phone web app (Phase 2: sign-in, the second lock, and checking a statement).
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

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  // ---------- screens and messages ----------

  function message(id, text) {
    const el = $('#' + id);
    el.textContent = text || '';
    el.hidden = !text;
  }

  function show(view, { alert, note } = {}) {
    $$('[data-view]').forEach(s => { s.hidden = s.dataset.view !== view; });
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

  async function refresh(opts = {}) {
    const r = await api('GET', '/sessions/current');
    if (r.status === 200) {
      state.session = r.data;
      if (r.data.stage === 'basic' && r.data.lock_required_now) return show('lock', opts);
      return home(opts);
    }
    if (r.error && r.error.code === 'idle') {
      $('#idle-line').hidden = false;
      return show('password', opts);
    }
    if (r.status === 0 || r.status >= 500) return show('welcome', { alert: r.error.message });
    show('welcome', opts);
  }

  function home(opts) {
    const s = state.session;
    $('#home-name').textContent = s.username;
    $('#home-lock').hidden = s.stage !== 'basic';
    $('#home-passkey').hidden = !(s.stage === 'aal2' && state.canPasskey && s.lock && s.lock.passkeys === 0);
    $('#home-codes').hidden = !(s.stage === 'aal2' && s.lock && s.lock.enabled);
    if (s.lock) $('#home-codes-left').textContent = s.lock.recovery_left === 1 ? '1 unused code left.' : s.lock.recovery_left + ' unused codes left.';
    show('home', opts);
  }

  // ---------- a statement: choose, check, decide, save ----------

  function openStatement(opts) {
    state.st = null;
    $('#st-pick').reset();
    $('#st-pick').hidden = false;
    $('#st-result').hidden = true;
    $('#st-size').textContent = 'Up to 10 MB. It is read on our server and kept only if you save it.';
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
      $('#totp-in').value = '';
      show('totp');
    },

    'not-now'() { return home({}); },

    'open-statement'() {
      if (state.session && state.session.stage !== 'aal2') {
        return show('lock', { note: 'Add the second lock first: it protects your bank statements.' });
      }
      return openStatement();
    },

    'back-home'() { state.st = null; return refresh(); },

    'more-lines'() { st().shown += PAGE; drawLines(); },

    'keep-saved'() { state.st = null; return refresh({ note: 'Nothing changed. Your saved copy is as it was.' }); },

    'replace-mode'() {
      st().replace = true;
      $('#st-dup').hidden = true;
      $('#st-review').hidden = false;
      $('#st-replace-warn').hidden = false;
      drawCounts(); drawLines();
      $('#st-replace-warn').scrollIntoView({ block: 'start' });
    },

    'discard-statement'() { openStatement({ note: 'Discarded. Nothing was saved.' }); },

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
      const d = r.data;
      const n = `${d.inserted} line${d.inserted === 1 ? '' : 's'}`;
      let note = d.replaced ? `Replaced. Your saved copy of this statement now holds this read: ${n}.`
               : d.already_saved ? 'This statement was already in your ledger. Nothing was added twice.'
               : `Saved ${n} to your ledger.`;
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
      await api('DELETE', '/sessions/current');
      state.session = null;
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

    async check(f) {
      const file = f.file.files[0];
      if (!file) return fail('Choose your PDF statement first.');
      if (file.size > MAX_PDF) return fail(`This file is ${kb(file.size)}. The limit is 10 MB: download the statement again as a PDF from your bank.`);
      message('note', `Checking ${file.name} (${kb(file.size)})…`);
      const r = await upload('/statements/check', file);
      if (r.error) {
        message('note', '');
        if (r.error.code === 'lock_required') return show('lock', { alert: r.error.message });
        return fail(r.error.message);
      }
      state.st = { file, data: r.data, actions: {}, shown: PAGE, replace: false };
      f.hidden = true;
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
    if (e.target.id === 'st-file' && e.target.files[0]) {
      const n = e.target.files[0].size;
      $('#st-size').textContent = n > MAX_PDF ? `${kb(n)}: over the 10 MB limit.` : `${kb(n)}. Checking it uses about that much data.`;
    }
  });

  document.addEventListener('click', e => {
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

  document.addEventListener('submit', e => {
    const f = e.target.closest('[data-form]');
    if (!f || !forms[f.dataset.form]) return;
    e.preventDefault();
    busy(f.querySelector('[type=submit]'), () => forms[f.dataset.form](f));
  });

  $$('[data-needs-passkey]').forEach(el => { el.hidden = !state.canPasskey; });
  $$('[data-no-passkey]').forEach(el => { el.hidden = state.canPasskey; });
  refresh();
})();
