/* Second Story Finance, phone web app (Phase 2, step 3: sign-in and the second lock).
   Talks only to /api/v1 on this origin. The session is the API's HttpOnly cookie: this script never sees or keeps a
   token. A password is held in memory only between the password step and the code step, then dropped. */
'use strict';
(() => {
  const API = '/api/v1';
  const KEY_IN_CODE_BOX = 'That looks like the setup key. Type the key into your authenticator app, then enter the 6-digit code the app shows.';
  const state = { canPasskey: !!window.PublicKeyCredential, pending: null, session: null };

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

  document.addEventListener('click', e => {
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
