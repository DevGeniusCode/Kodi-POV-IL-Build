# -*- coding: utf-8 -*-
"""The phone page of the Account Hub: one static Hebrew page, drawn by a small script from phone_server's /api/status.

Nothing variable is ever put into the markup here, and the script writes every text through textContent, so an account name can not
become markup. Latin names, codes and addresses sit in <bdi dir="ltr">, so they never scramble a Hebrew sentence. The page runs on
plain http://, where browsers hide navigator.clipboard: copyText() falls back to a hidden textarea.
"""


def policy(nonce):
    """The Content-Security-Policy of the page: its own script and its own API, nothing from anywhere else."""
    return ("default-src 'none'; script-src 'nonce-%s'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'" % nonce)


def page(nonce):
    return _PAGE.replace('__NONCE__', nonce)


_PAGE = r'''<!doctype html>
<html lang="he" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<meta name="robots" content="noindex">
<meta name="theme-color" content="#0E131A">
<title>חיבור חשבונות - Kodi</title>
<style>
:root { --bg:#0E131A; --card:#161E29; --line:#273242; --gold:#E2BD6F; --text:#ECF1F6; --muted:#A5B4C5; --green:#7BC98A;
        --amber:#F0A848; --red:#E88C8C; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text); font:16px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif;
       padding:0 16px calc(32px + env(safe-area-inset-bottom)); -webkit-text-size-adjust:100%; }
main, header { max-width:640px; margin:0 auto; }
header { padding:24px 0 4px; }
h1 { margin:0; font-size:1.5rem; color:var(--gold); }
h2 { margin:28px 0 10px; font-size:1.05rem; color:var(--gold); }
h3 { margin:0; font-size:1.1rem; }
p { margin:6px 0; }
bdi { unicode-bidi:isolate; }
[hidden] { display:none !important; }
.muted { color:var(--muted); font-size:.92rem; }
.card, .banner { background:var(--card); border:1px solid var(--line); border-radius:16px; padding:16px; margin:10px 0; }
.banner { border-color:var(--gold); }
.top { display:flex; align-items:center; justify-content:space-between; gap:12px; }
.badge { flex:none; border-radius:99px; padding:3px 12px; font-size:.85rem; border:1px solid var(--line); color:var(--muted); }
.badge.on { color:var(--green); border-color:var(--green); }
.badge.off { color:var(--amber); border-color:var(--amber); }
.actions { display:flex; flex-wrap:wrap; gap:10px; margin-top:12px; }
button, a.button { flex:1 1 auto; min-height:46px; padding:10px 16px; border-radius:12px; border:1px solid var(--line); background:transparent;
       color:var(--text); font:inherit; text-align:center; text-decoration:none; cursor:pointer; }
button.main, a.button.main { background:var(--gold); border-color:var(--gold); color:#14181E; font-weight:600; }
button.danger { color:var(--red); }
button:disabled { opacity:.5; }
button:focus-visible, a:focus-visible, input:focus-visible { outline:2px solid var(--gold); outline-offset:2px; }
#shade { position:fixed; inset:0; background:rgba(4,7,11,.8); display:flex; align-items:flex-end; justify-content:center; }
#sheet { background:var(--card); border:1px solid var(--line); border-radius:20px 20px 0 0; padding:22px 18px calc(24px + env(safe-area-inset-bottom));
       width:100%; max-width:640px; max-height:92vh; overflow:auto; }
@media (min-width:660px) { #shade { align-items:center; } #sheet { border-radius:20px; } }
.code { direction:ltr; text-align:center; font:700 2.1rem/1.3 ui-monospace, Menlo, Consolas, monospace; letter-spacing:.08em; color:var(--gold);
       background:var(--bg); border:1px solid var(--line); border-radius:14px; padding:14px 8px; margin:14px 0 4px; overflow-wrap:anywhere;
       user-select:all; -webkit-user-select:all; }
.wait { display:flex; align-items:center; gap:10px; margin-top:14px; color:var(--muted); }
.spin { width:18px; height:18px; border:2px solid var(--line); border-top-color:var(--gold); border-radius:50%; animation:spin 1s linear infinite; }
@keyframes spin { to { transform:rotate(360deg); } }
@media (prefers-reduced-motion:reduce) { .spin { animation:none; } }
label { display:block; margin-top:14px; }
input { width:100%; margin-top:6px; padding:13px; border-radius:12px; border:1px solid var(--line); background:var(--bg); color:var(--text);
       font:inherit; font-size:16px; direction:ltr; text-align:left; }
.good { color:var(--green); } .bad { color:var(--red); }
#toast { position:fixed; inset-inline:16px; top:calc(12px + env(safe-area-inset-top)); max-width:608px; margin:0 auto; padding:14px 16px;
       border-radius:12px; background:#223044; border:1px solid var(--line); text-align:center; }
</style>
</head>
<body>
<header>
  <h1>חיבור חשבונות</h1>
  <p class="muted">מה שמחברים כאן נשמר ב-<bdi dir="ltr">Kodi</bdi> שבטלוויזיה. השאר את המסך בטלוויזיה פתוח עד שמסיימים.</p>
</header>
<main>
  <div id="offline" class="banner" role="alert" hidden>אין תשובה מ-<bdi dir="ltr">Kodi</bdi>. אם המסך בטלוויזיה נסגר, פתח אותו שוב וסרוק את הקוד החדש.</div>
  <section id="watched" class="banner" hidden>
    <h3>בחר מקור לסימון נצפה: <bdi dir="ltr">Trakt</bdi> או <bdi dir="ltr">MDBList</bdi></h3>
    <p class="muted">שני השירותים מחוברים. אחד מהם יסמן סרטים וסדרות כנצפים וישמור את נקודת ההמשך.</p>
    <div class="actions">
      <button type="button" class="main" data-source="trakt"><bdi dir="ltr">Trakt</bdi></button>
      <button type="button" class="main" data-source="mdblist"><bdi dir="ltr">MDBList</bdi></button>
    </div>
  </section>
  <section id="master" class="banner" hidden>
    <h3>פרופיל משני</h3>
    <div id="master-static">
      <p class="muted">אפשר להביא לכאן את <bdi dir="ltr">TorBox, AllDebrid, Premiumize, Offcloud</bdi> ו-<bdi dir="ltr">Easynews</bdi> שמחוברים בפרופיל הראשי.</p>
      <div class="actions"><button type="button" class="main" id="sync-master">סנכרן שירותי דבריד מהפרופיל הראשי</button></div>
    </div>
    <div id="master-rd">
      <p class="muted">בפרופיל הראשי מחובר גם <bdi dir="ltr">Real-Debrid</bdi>. מומלץ לאשר כאן שוב את אותו חשבון, כך שלכל פרופיל יש הרשאה משלו.</p>
      <div class="actions">
        <button type="button" class="main" id="rd-login">אשר את אותו חשבון <bdi dir="ltr">Real-Debrid</bdi></button>
        <button type="button" id="rd-copy">העתק את החיבור מהפרופיל הראשי</button>
      </div>
    </div>
  </section>
  <div id="groups"><p class="muted">טוען...</p></div>
  <div id="ai"></div>
  <div id="umbrella" class="actions" hidden><button type="button" id="sync-umbrella">סנכרן עכשיו ל-<bdi dir="ltr">Umbrella</bdi></button></div>
</main>
<div id="shade" hidden><div id="sheet" role="dialog" aria-modal="true" tabindex="-1"></div></div>
<div id="toast" role="status" hidden></div>
<template id="easynews-form">
  <h3>חיבור <bdi dir="ltr">Easynews</bdi></h3>
  <p class="muted">הפרטים עוברים ל-<bdi dir="ltr">Kodi</bdi> ברשת ה-<bdi dir="ltr">Wi-Fi</bdi> הביתית בחיבור <bdi dir="ltr">HTTP</bdi> רגיל, ללא הצפנה. הם לא נבדקים מול האתר עד להפעלה הראשונה, אז בדוק שהקלדת נכון.</p>
  <form autocomplete="off">
    <label>שם משתמש<input name="username" maxlength="200" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" required></label>
    <label>סיסמה<input name="password" type="password" maxlength="200" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" required></label>
    <div class="actions"><button type="submit" class="main">שמור</button><button type="button" data-close>ביטול</button></div>
  </form>
</template>
<template id="gemini-form">
  <form autocomplete="off">
    <label>מפתח <bdi dir="ltr">Gemini API</bdi><input name="key" type="password" maxlength="512" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" required></label>
    <p class="muted">יוצרים מפתח בחינם ב-<bdi dir="ltr">aistudio.google.com/apikey</bdi>.</p>
    <p class="muted">המפתח עובר ל-<bdi dir="ltr">Kodi</bdi> ברשת ה-<bdi dir="ltr">Wi-Fi</bdi> הביתית בחיבור <bdi dir="ltr">HTTP</bdi> רגיל, ללא הצפנה.</p>
    <div class="actions"><button type="submit" class="main">שמור</button></div>
  </form>
</template>
<script nonce="__NONCE__">
"use strict";
var BASE = location.pathname.replace(/\/*$/, '/') + 'api/';
var POLL_MS = 1500;
var GROUPS = [['debrid', ['שירותי ', {ltr: 'Debrid'}]], ['lists', ['מעקב ורשימות (', {ltr: 'Tracking'}, ')']], ['ai', ['בינה מלאכותית (', {ltr: 'AI'}, ')']]];
var LIVE = {starting: 1, waiting: 1, saving: 1};
var data = null, drawn = '', sheet = null, receivedAt = 0, misses = 0, myJobs = {}, toastTimer = 0, returnTo = null;
var aiDrawn = '', geminiForm = null, geminiSaved = '', replacing = false;

function $(id) { return document.getElementById(id); }

/* text = a string, {ltr: 'Latin'} or a list of both; always through textContent */
function put(node, text) {
  (Array.isArray(text) ? text : [text]).forEach(function (part) {
    if (part && part.ltr !== undefined) {
      var bdi = document.createElement('bdi');
      bdi.dir = 'ltr'; bdi.textContent = part.ltr; node.appendChild(bdi);
    } else if (part) { node.appendChild(document.createTextNode(part)); }
  });
  return node;
}
function el(tag, cls, text) { var n = document.createElement(tag); if (cls) { n.className = cls; } return text ? put(n, text) : n; }
function add(parent) { for (var i = 1; i < arguments.length; i++) { if (arguments[i]) { parent.appendChild(arguments[i]); } } return parent; }
function button(text, cls, click) { var b = el('button', cls, text); b.type = 'button'; b.addEventListener('click', click); return b; }
/* A sentence from Kodi can mix Hebrew with Latin names: isolate every Latin run */
function mixed(text) {
  return String(text || '').split(/([A-Za-z][A-Za-z0-9.\-]*(?:[ ,]+[A-Za-z][A-Za-z0-9.\-]*)*)/).map(function (part, i) { return i % 2 ? {ltr: part} : part; });
}

function toast(text, cls) {
  var box = $('toast');
  box.textContent = ''; put(box, mixed(text)); box.className = cls || ''; box.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(function () { box.hidden = true; }, 5000);
}

function call(name, body) {
  var options = {cache: 'no-store'};
  if (body) { options.method = 'POST'; options.headers = {'Content-Type': 'application/json'}; options.body = JSON.stringify(body); }
  var stop = new AbortController(), timer = setTimeout(function () { stop.abort(); }, 10000);      /* a phone that changed networks */
  options.signal = stop.signal;
  return fetch(BASE + name, options).then(function (answer) {
    return answer.json().then(function (json) {
      if (!answer.ok) { throw new Error(json.message || 'שגיאה. נסה שוב'); }
      return json;
    });
  }).then(function (json) { clearTimeout(timer); return json; }, function (error) {
    clearTimeout(timer);
    throw error.name === 'AbortError' ? new TypeError('timeout') : error;
  });
}
function act(name, body) {
  return call(name, body).catch(function (error) {
    /* An answer lost on weak Wi-Fi: asking for a login again is safe, Kodi returns the one that already runs */
    if (name !== 'start' || !(error instanceof TypeError)) { throw error; }
    return new Promise(function (next) { setTimeout(next, 700); }).then(function () { return call(name, body); });
  }).then(function (json) {
    if (json.job) { myJobs[json.job] = true; }
    poll();
    return json;
  }, function (error) { toast(error instanceof TypeError ? 'אין תשובה מ-Kodi' : error.message, 'bad'); throw error; });
}
function quiet() {}

/* ---- status ---- */
var polling = false;
function poll() {
  if (polling) { return; }
  polling = true;
  call('status').then(function (json) {
    misses = 0; $('offline').hidden = true;
    data = json; receivedAt = Date.now();
    json.jobs.forEach(function (job) {
      if (myJobs[job.job] && job.state !== 'running') { delete myJobs[job.job]; toast(job.message, job.state === 'done' ? 'good' : 'bad'); }
    });
    draw(); drawSheet();
  }).catch(function () { if (++misses >= 3) { $('offline').hidden = false; } }).then(function () { polling = false; });
}
setInterval(function () { if (!document.hidden) { poll(); } }, POLL_MS);
setInterval(tick, 1000);
document.addEventListener('visibilitychange', function () { if (!document.hidden) { poll(); } });
window.addEventListener('pageshow', poll);

function service(id) { return data.services.filter(function (s) { return s.id === id; })[0]; }
function sessionOf(id) { return data.active_sessions.filter(function (s) { return s.service_id === id; })[0]; }
function isConnected(s) { return s.state === 'connected' || s.state === 'connected_disabled'; }
function busy(action, id) { return data.jobs.some(function (j) { return j.state === 'running' && j.action === action && (!id || j.service_id === id); }); }

function draw() {
  drawAi();
  /* The countdown changes on every poll and is drawn by tick(): leave it out, or the cards would be rebuilt under the finger */
  var key = JSON.stringify(data, function (name, value) { return name === 'expires_in' ? undefined : value; });
  if (key === drawn) { return; }
  drawn = key;
  $('watched').hidden = !data.watched_choice_pending;
  var from = data.secondary_profile;
  $('master').hidden = !(from.is_secondary_profile && (from.has_static || from.rd_missing));
  $('master-static').hidden = !from.has_static;
  $('master-rd').hidden = !from.rd_missing;
  $('sync-master').disabled = busy('sync_master');
  $('umbrella').hidden = !data.umbrella_installed;
  $('sync-umbrella').disabled = busy('sync_umbrella');
  var box = $('groups');
  box.textContent = '';
  GROUPS.forEach(function (group) {
    var rows = data.services.filter(function (s) { return s.group === group[0] && s.auth !== 'external'; });
    if (!rows.length) { return; }
    box.appendChild(el('h2', '', group[1]));
    rows.forEach(function (s) { box.appendChild(card(s)); });
  });
}

function card(s) {
  var on = isConnected(s), node = el('section', 'card'), session = sessionOf(s.id), live = session && LIVE[session.state];
  var badge = s.state === 'connected' ? el('span', 'badge on', 'מחובר ✓') : el('span', 'badge' + (on ? ' off' : ''), s.state_label);
  add(node, add(el('div', 'top'), el('h3', '', {ltr: s.name}), badge));
  if (on && s.account) { node.appendChild(el('p', 'muted', ['חשבון: ', {ltr: s.account}])); }
  if (!on) { node.appendChild(el('p', 'muted', mixed(s.description))); }
  if (s.state === 'connected_disabled') { node.appendChild(el('p', 'muted', 'החשבון מחובר, אבל השירות כבוי בהגדרות התוסף בטלוויזיה.')); }
  if (data.umbrella_installed && s.umbrella) {
    node.appendChild(el('p', s.umbrella === 'synced' ? 'good' : 'muted', mixed(s.umbrella_label)));
  }
  if (on && s.fentastic) {
    node.appendChild(el('p', s.fentastic === 'off' ? 'muted' : 'good', mixed(s.fentastic_label)));
  }
  if (s.id === 'realdebrid' && data.umbrella_installed) {
    node.appendChild(el('p', 'muted', [{ltr: 'POV'}, ' ו-', {ltr: 'Umbrella'}, ' מתחברים לאותו חשבון ', {ltr: 'Real-Debrid'},
      ', כל אחד באישור נפרד. כך הם לא מנתקים זה את זה.']));
  }
  if (s.state === 'unavailable') { return node; }
  var row = el('div', 'actions');
  if (live) {
    row.appendChild(button('המשך בחיבור', 'main', function () { openLogin(s.id, session.session); }));
  } else {
    var text = !on ? 'חבר' : s.auth === 'password' ? 'עדכן פרטים' : 'חבר מחדש';
    row.appendChild(button(text, on ? '' : 'main', function () { if (s.auth === 'password') { openEasynews(); } else { startLogin(s.id); } }));
  }
  if (on) {
    var off = button('נתק', 'danger', function () { confirmDisconnect(s); });
    off.disabled = busy('disconnect', s.id);
    row.appendChild(off);
  }
  return add(node, row);
}

/* ---- Gemini: its own box, rebuilt only when Gemini changes, so a key being typed is never wiped by another card ---- */
function drawAi() {
  var s = service('gemini');
  var job = data.jobs.filter(function (j) { return j.service_id === 'gemini'; }).pop() || null;
  if (job && job.action === 'gemini_save' && job.state === 'done' && job.job !== geminiSaved) {
    geminiSaved = job.job; replacing = false;
    if (geminiForm) { geminiForm.reset(); }
  }
  var key = JSON.stringify([s, job, replacing]);
  if (key === aiDrawn) { return; }
  aiDrawn = key;
  var box = $('ai');
  box.textContent = '';
  if (s) { add(box, el('h2', '', GROUPS[2][1]), geminiCard(s, job)); }
}
function geminiCard(s, job) {
  var on = isConnected(s), node = el('section', 'card'), working = !!job && job.state === 'running';
  var badge = on ? el('span', 'badge on', 'מחובר ✓') : el('span', 'badge', s.state_label);
  add(node, add(el('div', 'top'), el('h3', '', {ltr: s.name}), badge));
  node.appendChild(el('p', 'muted', mixed(s.description)));
  if (s.state === 'unavailable') { return node; }
  if (working) {
    add(node, add(el('div', 'wait'), el('span', 'spin'), el('span', '', job.action === 'gemini_save' ? 'מאמת ושומר מפתח...' : 'מנתק...')));
  } else if (job && job.message) {
    node.appendChild(el('p', job.state === 'done' ? 'good' : 'bad', mixed(job.message)));
  }
  if (on) {
    var swap = button(replacing ? 'ביטול' : 'החלף מפתח', '', function () { replacing = !replacing; drawAi(); });
    var off = button('נתק', 'danger', function () { confirmDisconnect(s); });
    swap.disabled = off.disabled = working;
    add(node, add(el('div', 'actions'), swap, off));
  }
  if (!on || replacing) {
    geminiForm = geminiForm || buildGeminiForm();
    geminiForm.querySelector('[type=submit]').disabled = working;
    node.appendChild(geminiForm);
  }
  return node;
}
function buildGeminiForm() {
  var form = $('gemini-form').content.cloneNode(true).querySelector('form'), input = form.elements.key;
  input.addEventListener('paste', function (event) {
    var text = event.clipboardData && event.clipboardData.getData('text/plain');
    if (!text) { return; }
    event.preventDefault();
    input.setRangeText(cleanKey(text), input.selectionStart, input.selectionEnd, 'end');
  });
  form.addEventListener('submit', function (event) {
    event.preventDefault();
    var value = cleanKey(input.value), send = form.querySelector('[type=submit]');
    if (!value) { toast('צריך להדביק מפתח Gemini', 'bad'); return; }
    send.disabled = true;
    act('gemini', {action: 'save', api_key: value}).catch(function () { send.disabled = false; });
  });
  return form;
}

/* ---- the sheet (login, form, question) ---- */
function openSheet(next) {
  if ($('shade').hidden) { returnTo = document.activeElement; }
  sheet = next; $('sheet').textContent = ''; $('shade').hidden = false; $('sheet').focus();
}
function closeSheet() {
  sheet = null; $('shade').hidden = true; $('sheet').textContent = '';
  if (returnTo && returnTo.isConnected) { returnTo.focus(); }
}
document.addEventListener('keydown', function (event) { if (event.key === 'Escape' && sheet) { closeSheet(); } });

function ask(title, lines, yes, cls, work) {
  openSheet({kind: 'question'});
  var box = add($('sheet'), el('h3', '', title));
  lines.forEach(function (line) { box.appendChild(el('p', 'muted', line)); });
  add(box, add(el('div', 'actions'), button(yes, cls, function () { closeSheet(); work(); }), button('ביטול', '', closeSheet)));
}
function confirmDisconnect(s) {
  var lines = [];
  if (data.umbrella_installed && (s.kind === 'static' || s.kind === 'mirrored')) {
    lines.push(['החשבון המסונכרן ינותק גם מ-', {ltr: 'POV'}, ' וגם מ-', {ltr: 'Umbrella'}, '.']);
  }
  if (s.id === 'gemini') { lines.push('המפתח יימחק מתוסף הכתוביות.'); }
  ask(['לנתק את ', {ltr: s.name}, '?'], lines, 'נתק', 'danger', function () {
    if (s.id === 'gemini') { act('gemini', {action: 'clear'}).catch(quiet); return; }
    act('disconnect', {service_id: s.id}).catch(quiet);
  });
}

function startLogin(id) {
  openLogin(id, '');
  act('start', {service_id: id}).then(function (json) {
    if (sheet && sheet.kind === 'login' && sheet.service === id) { sheet.session = json.session.session; drawSheet(json.session); }
  }, function () { if (sheet && sheet.kind === 'login' && sheet.service === id) { closeSheet(); } });
}
function openLogin(id, session) { openSheet({kind: 'login', service: id, session: session, drawn: ''}); drawSheet(); }

function drawSheet(fresh) {
  if (!sheet || sheet.kind !== 'login' || !data) { return; }
  var view = fresh || data.active_sessions.filter(function (s) { return s.session === sheet.session; })[0];
  var key = view ? [view.state, view.code, view.verification_url_complete].join('|') : 'none';
  if (key === sheet.drawn) { return; }
  sheet.drawn = key;
  var box = $('sheet'), name = {ltr: service(sheet.service).name}, state = view ? view.state : 'starting';
  box.textContent = '';
  box.appendChild(el('h3', '', ['חיבור ', name]));
  if (state === 'connected') {
    box.appendChild(el('p', 'good', 'מחובר ✓'));
    if (view.account) { box.appendChild(el('p', 'muted', ['חשבון: ', {ltr: view.account}])); }
    add(box, add(el('div', 'actions'), button('סיום', 'main', closeSheet)));
    return;
  }
  if (state === 'cancelled') { closeSheet(); return; }
  if (!LIVE[state]) {
    box.appendChild(el('p', 'bad', mixed(view.error_text || 'החיבור לא הושלם')));
    var id = sheet.service;
    add(box, add(el('div', 'actions'), button('נסה שוב', 'main', function () { startLogin(id); }), button('סגור', '', closeSheet)));
    return;
  }
  if (state === 'waiting') {
    var url = view.verification_url_complete || view.verification_url, tmdb = sheet.service === 'tmdb';
    if (tmdb) {
      box.appendChild(el('p', 'muted', ['אין כאן קוד להקליד. פתח את עמוד האישור, היכנס לחשבון ', {ltr: 'TMDb'}, ' ולחץ שם ', {ltr: 'Approve'}, '. אחר כך חזור לדף הזה.']));
    } else {
      box.appendChild(el('p', 'muted', 'פתח את עמוד האישור, היכנס לחשבון ואשר את הקוד. אחר כך חזור לדף הזה.'));
      box.appendChild(el('div', 'code', {ltr: view.code}));
    }
    var row = el('div', 'actions');
    if (/^https?:\/\//i.test(url)) {
      var link = el('a', 'button main', tmdb ? ['פתח עמוד אישור ', {ltr: 'TMDb'}] : 'פתח עמוד אישור');
      link.href = url; link.target = '_blank'; link.rel = 'noopener noreferrer';
      row.appendChild(link);
    }
    if (!tmdb) { row.appendChild(button('העתק קוד', '', function () { copyText(view.code); })); }
    box.appendChild(row);
    if (!tmdb) { box.appendChild(el('p', 'muted', ['הכתובת להקלדה: ', {ltr: view.verification_url.replace(/^https?:\/\//i, '')}])); }
  }
  var wait = add(el('div', 'wait'), el('span', 'spin'), el('span', '', state === 'waiting' ? 'ממתין לאישור...' : state === 'saving' ? 'שומר ב-Kodi...' : 'מבקש קוד מהשירות...'));
  if (state === 'waiting') { var left = el('bdi'); left.dir = 'ltr'; left.id = 'left'; wait.appendChild(left); }
  box.appendChild(wait);
  if (state !== 'saving') {
    add(box, add(el('div', 'actions'), button('ביטול', '', function () {
      var id = sheet && sheet.session;
      closeSheet();
      if (id) { act('cancel', {session: id}).catch(quiet); }
    })));
  }
  tick();
}
function tick() {
  var node = $('left');
  if (!node || !sheet || !data) { return; }
  var view = data.active_sessions.filter(function (s) { return s.session === sheet.session; })[0];
  if (!view) { return; }
  var left = Math.max(0, Math.round(view.expires_in - (Date.now() - receivedAt) / 1000));
  node.textContent = Math.floor(left / 60) + ':' + ('0' + left % 60).slice(-2);
}

/* navigator.clipboard exists only on https:// and localhost; the textarea works on http:// too, iOS included */
function copyText(text) {
  function done(ok) { toast(ok ? 'הקוד הועתק' : 'ההעתקה לא הצליחה. לחץ לחיצה ארוכה על הקוד', ok ? 'good' : 'bad'); }
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(function () { done(true); }, function () { done(copyFallback(text)); });
  } else { done(copyFallback(text)); }
}
function copyFallback(text) {
  var area = document.createElement('textarea'), ok = false;
  area.value = text; area.readOnly = true; area.dir = 'ltr';
  area.style.position = 'fixed'; area.style.top = '0'; area.style.opacity = '0'; area.style.fontSize = '16px';
  $('sheet').appendChild(area);
  area.focus({preventScroll: true}); area.select(); area.setSelectionRange(0, text.length);
  try { ok = document.execCommand('copy'); } catch (error) { ok = false; }
  area.remove();
  return ok;
}

/* What an iPhone's keyboard and clipboard add: curly quotes, invisible marks, spaces around (phone_server.clean_credential) */
function clean(text) {
  return text.replace(/[\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]/g, '').replace(/[\u2018\u2019\u201a]/g, "'")
             .replace(/[\u201c\u201d\u201e]/g, '"').replace(/\u00a0/g, ' ').trim();
}
function cleanKey(text) { return clean(text).replace(/["'\s]/g, ''); }
function openEasynews() {
  openSheet({kind: 'form'});
  $('sheet').appendChild($('easynews-form').content.cloneNode(true));
  var form = $('sheet').querySelector('form'), user = form.elements.username, pass = form.elements.password;
  [user, pass].forEach(function (input) {
    input.addEventListener('paste', function (event) {
      var text = event.clipboardData && event.clipboardData.getData('text/plain');
      if (!text) { return; }
      event.preventDefault();
      input.setRangeText(clean(text), input.selectionStart, input.selectionEnd, 'end');
    });
  });
  form.querySelector('[data-close]').addEventListener('click', closeSheet);
  form.addEventListener('submit', function (event) {
    event.preventDefault();
    var body = {username: clean(user.value), password: clean(pass.value)}, send = form.querySelector('[type=submit]');
    if (!body.username || !body.password) { toast('צריך למלא שם משתמש וסיסמה', 'bad'); return; }
    send.disabled = true;
    act('easynews', body).then(closeSheet, function () { send.disabled = false; });
  });
  user.focus();
}

/* ---- the fixed buttons ---- */
Array.prototype.forEach.call(document.querySelectorAll('[data-source]'), function (node) {
  node.addEventListener('click', function () { act('watched_source', {source: node.getAttribute('data-source')}).catch(quiet); });
});
$('sync-umbrella').addEventListener('click', function () { act('sync_umbrella', {}).catch(quiet); });
$('sync-master').addEventListener('click', function () {
  function go() { act('sync_master', {include_rd: false}).catch(quiet); }
  if (!data.secondary_profile.replaces_static) { go(); return; }
  ask('להחליף חשבונות בפרופיל הזה?', ['חלק מהשירותים מחוברים כאן לחשבון אחר. הסנכרון יחליף אותם בחשבונות של הפרופיל הראשי.'], 'החלף', 'main', go);
});
$('rd-login').addEventListener('click', function () {
  startLogin(service('realdebrid').state === 'disconnected' ? 'realdebrid' : 'realdebrid_umbrella');
});
$('rd-copy').addEventListener('click', function () {
  ask(['להעתיק את חיבור ', {ltr: 'Real-Debrid'}, '?'], ['שני הפרופילים ישתמשו באותו טוקן. חידוש שלו בפרופיל אחד עלול לנתק את השני.',
    'יחד איתו יסונכרנו גם שאר שירותי הדבריד של הפרופיל הראשי.'], 'העתק בכל זאת', '', function () { act('sync_master', {include_rd: true}).catch(quiet); });
});
poll();
</script>
</body>
</html>
'''
