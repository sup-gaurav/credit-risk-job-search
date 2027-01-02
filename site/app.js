/* Credit Risk Job Search System v1.0 — dashboard. Static: reads data/*.json published by the scanner. */
(() => {
'use strict';
const meta = n => document.querySelector(`meta[name="${n}"]`)?.content || '';
const OWNER = meta('crjs-owner'), REPO = meta('crjs-repo');
const PAGES = `https://${OWNER}.github.io/${REPO}/`;
const GH = `https://github.com/${OWNER}/${REPO}`;
const API = `https://api.github.com/repos/${OWNER}/${REPO}`;
const LOCAL = /(^|\.)github\.io$|^localhost$|^127\.0\.0\.1$/.test(location.hostname);
const DATA = LOCAL ? 'data/' : PAGES + 'data/';
const WORKFLOW = 'scan.yml';
const $ = (s, r = document) => r.querySelector(s);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const safeUrl = u => /^https?:\/\//i.test(u || '') ? u : '';
const ext = (url, label, cls = '', tid = '') => safeUrl(url) ? `<a class="${cls}" href="${esc(url)}" target="_blank" rel="noopener noreferrer"${tid ? ` data-testid="${tid}"` : ''}>${label}</a>` : '';

const ICONS = {
  refresh: '<path d="M3 12a9 9 0 0 1 15.5-6.3L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-15.5 6.3L3 16"/><path d="M3 21v-5h5"/>',
  out: '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  check: '<circle cx="12" cy="12" r="9"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  alert: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
  down: '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
  star: '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>',
};
const ico = n => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${ICONS[n]}</svg>`;

/* localStorage is unavailable in sandboxed previews; fall back to memory. */
const store = (() => {
  const mem = {};
  let ok = false;
  try { localStorage.setItem('crjs.t', '1'); localStorage.removeItem('crjs.t'); ok = true; } catch (e) { ok = false; }
  return {
    persistent: ok,
    get(k, d) { try { const v = ok ? localStorage.getItem('crjs.' + k) : mem[k]; return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { const s = JSON.stringify(v); if (ok) { try { localStorage.setItem('crjs.' + k, s); } catch (e) { mem[k] = s; } } else mem[k] = s; },
    del(k) { if (ok) { try { localStorage.removeItem('crjs.' + k); } catch (e) { /* ignore */ } } delete mem[k]; },
  };
})();

const S = {
  tab: 'shortlist', jobs: [], status: null, cfg: null, loadError: null, loaded: false, run: null,
  f: {window: 30, bands: new Set(), category: '', city: '', platform: '', target: false, verified: false, atsOnly: false, indiaOnly: true, hideDone: true, hideReposts: true, onlyNew: false, second: false, excluded: false, q: ''},
  sort: {key: 'posted', dir: -1}, limit: 50,
  marks: store.get('marks', {}), markFps: store.get('mark_fps', {}), markAt: store.get('mark_at', {}), _sharedUrls: new Set(), checks: store.get('checks', {}),
  tracker: store.get('tracker', {}), skipReasons: store.get('skip_reasons', {}), skipAsk: null, profile: store.get('profile', null), sync: store.get('sync', null),
  selected: new Set(),
  empF: {category: '', hiring: false},
};

/* ---------------------------------------------------------------- cross-scan mark persistence */
const DROP_QUERY_KEYS = new Set(['trk', 'refid', 'trackingid', 'position', 'pagenum', 'currentpage', 'source']);
function normUrl(u) {
  if (!u) return '';
  try {
    const p = new URL(String(u).trim());
    const host = p.hostname.toLowerCase();
    const path = p.pathname.replace(/\/+$/, '');
    if (host.includes('linkedin.com') && path.includes('/jobs/view/')) {
      p.search = '';
    } else {
      for (const k of [...p.searchParams.keys()]) {
        const kl = k.toLowerCase();
        if (kl.startsWith('utm_') || DROP_QUERY_KEYS.has(kl)) p.searchParams.delete(k);
      }
    }
    p.hash = '';
    return `${p.protocol.toLowerCase()}//${host}${path}${p.search}`;
  } catch (e) {
    return String(u).trim().replace(/\/+$/, '').toLowerCase();
  }
}
function computeSharedUrls(jobs) {
  const counts = new Map();
  for (const j of jobs || []) {
    const seen = new Set();
    for (const s of j.sources || []) {
      const nu = normUrl(s.url);
      if (nu) seen.add(nu);
    }
    for (const nu of seen) counts.set(nu, (counts.get(nu) || 0) + 1);
  }
  const shared = new Set();
  for (const [nu, n] of counts) if (n > 1) shared.add(nu);
  return shared;
}
function jobFps(j) {
  const fps = new Set([`id:${j.id}`]);
  for (const aid of j.alt_ids || []) if (aid) fps.add(`id:${aid}`);
  if (j.role_key) fps.add(`role:${j.role_key}`);
  for (const s of j.sources || []) {
    const nu = normUrl(s.url);
    if (nu && !S._sharedUrls.has(nu)) fps.add(`url:${nu}`);
  }
  return [...fps];
}
/* A mark follows a role through reposts, id changes and new links. Two limits keep it from hiding a different vacancy:
   - a mark matched only by employer and title stops counting for roles opened more than REPOST_DAYS after it was made;
   - a vacancy with its own requisition ignores links it inherited from the earlier one, unless you marked it yourself. */
const REPOST_DAYS = 30;
const openedAt = j => Math.min(...[j.original_posted_at, j.posted_at, j.first_seen].map(d => Date.parse(d)).filter(Number.isFinite));
function fpCounts(j, fp) {
  if (!S.markFps[fp]) return false;
  const at = Date.parse(S.markAt[fp]);
  if (fp.startsWith('role:')) return !(openedAt(j) > at + REPOST_DAYS * 864e5);
  if (fp.startsWith('url:') && j.vacancy) return Number.isFinite(at);
  return true;
}
function getMark(j) {
  if (S.marks[j.id]) return S.marks[j.id];
  for (const aid of j.alt_ids || []) if (S.marks[aid]) return S.marks[aid];
  for (const fp of jobFps(j)) if (fpCounts(j, fp)) return S.markFps[fp];
  return '';
}
const jobIds = j => [j.id, ...(j.alt_ids || [])];
/* When you marked the role itself. Marks made before marks had dates return nothing. */
const markedAt = j => jobIds(j).map(id => S.markAt[`id:${id}`]).filter(Boolean).sort().pop();
function readTracking() {
  S.marks = store.get('marks', {}); S.markFps = store.get('mark_fps', {}); S.markAt = store.get('mark_at', {});
  S.tracker = store.get('tracker', {}); S.skipReasons = store.get('skip_reasons', {}); S.profile = store.get('profile', null);
}
function saveTracking() {
  store.set('marks', S.marks); store.set('mark_fps', S.markFps); store.set('mark_at', S.markAt); store.set('tracker', S.tracker); store.set('skip_reasons', S.skipReasons);
}
function syncMarkFps() {
  readTracking();
  S._sharedUrls = computeSharedUrls(S.jobs);
  const now = new Date().toISOString();
  let changed = false;
  // Marks from before marks had dates count as made today.
  for (const fp of Object.keys(S.markFps)) if (fp.startsWith('role:') && !S.markAt[fp]) { S.markAt[fp] = now; changed = true; }
  for (const j of S.jobs) {
    const m = getMark(j);
    if (!m) continue;
    for (const fp of jobFps(j)) {
      if (S.markFps[fp] === m) continue;
      // You removed the mark from this employer and title later than you marked this role, so the removal stands.
      if (!S.markFps[fp] && S.markAt[fp] > (markedAt(j) || '')) continue;
      S.markFps[fp] = m; changed = true;
      // Links picked up here carry no date: you marked the role, not this link.
      if (fp.startsWith('role:')) S.markAt[fp] = S.markAt[`id:${j.id}`] || now; else delete S.markAt[fp];
    }
    if ((m === 'saved' || m === 'applied') && !entryFor(j)) { S.tracker[j.id] = {...snapshot(j), stage: m, t: S.markAt[`id:${j.id}`] || now}; changed = true; }
  }
  if (changed) saveTracking();
}
/* Why roles were skipped: {role id: {reason, t}}. A removed skip leaves {off, t}, so another device learns that too. */
const SKIP_REASONS = [['too_junior', 'Too junior'], ['too_senior', 'Too senior'], ['wrong_function', 'Wrong function'], ['location', 'Location'], ['pay', 'Pay'], ['already_applied', 'Already applied'], ['other', 'Other']];
const REASON_DAYS = 30;
function noteSkip(id, was, value, now) {
  if (value === 'skip' && was !== 'skip') { S.skipReasons[id] = {reason: '', t: now}; return true; }
  if (value !== 'skip' && S.skipReasons[id] && !S.skipReasons[id].off) S.skipReasons[id] = {off: true, t: now};
  return false;
}
const reasonId = j => jobIds(j).find(id => S.skipReasons[id]) || j.id;
function skipCounts() {
  const out = {}, since = new Date(Date.now() - REASON_DAYS * 864e5).toISOString();
  for (const r of Object.values(S.skipReasons)) if (!r.off && r.t >= since) out[r.reason || ''] = (out[r.reason || ''] || 0) + 1;
  return out;
}
/* past: you applied before today, or outside this page, so no date is recorded. */
function applyMarks(list, value, past = false) {
  if (!list.length) return;
  const now = new Date().toISOString(), skipped = [];
  for (const j of list) {
    const fps = jobFps(j), was = getMark(j), rid = reasonId(j);
    if (noteSkip(rid, was, value, now)) skipped.push(rid);
    if (value) S.marks[j.id] = value;
    else { delete S.marks[j.id]; for (const aid of j.alt_ids || []) delete S.marks[aid]; }
    for (const fp of fps) {
      if (value) S.markFps[fp] = value; else delete S.markFps[fp];
      S.markAt[fp] = now; // kept after a reset too, so another device learns that the mark was removed
    }
    const e = entryFor(j);
    if (e && markOf(e.stage) !== value) { e.stage = value; e.t = now; }
    if (!e && (value === 'saved' || value === 'applied')) S.tracker[j.id] = {...snapshot(j), stage: value, t: now};
    const kept = entryFor(j);
    if (value === 'applied' && was !== 'applied' && !past && kept && !kept.applied) kept.applied = now;
  }
  S.skipAsk = skipped.length ? {ids: skipped, title: skipped.length === 1 ? list.find(j => reasonId(j) === skipped[0]).title : ''} : null;
  saveTracking();
  scheduleSync();
}

/* ---------------------------------------------------------------- tracker: stage, follow-up and notes per role */
const STAGES = [['saved', 'Saved'], ['applied', 'Applied'], ['screening', 'Recruiter screen'], ['interview', 'Interview'], ['offer', 'Offer'], ['rejected', 'Rejected'], ['withdrawn', 'Withdrawn']];
const markOf = stage => !stage || stage === 'skip' || stage === 'saved' ? stage || '' : 'applied';
const snapshot = j => ({title: j.title, company: j.company, city: j.city, url: applyUrl(j), role_key: j.role_key || ''});
const entryId = j => [j.id, ...(j.alt_ids || [])].find(id => S.tracker[id]) || null;
const entryFor = j => S.tracker[entryId(j)] || null;
const tracked = () => Object.entries(S.tracker).filter(([, e]) => e.stage !== 'skip' && (e.stage || e.notes || e.followup));
const today = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const isOpen = e => !['offer', 'rejected', 'withdrawn'].includes(e.stage);
const isDue = e => !!e.followup && isOpen(e) && e.followup <= today();
function setEntry(id, change, past = false) {
  const j = S.jobs.find(x => x.id === id || (x.alt_ids || []).includes(id));
  const key = S.tracker[id] ? id : (j && entryId(j)) || id;
  if (!S.tracker[key] && !j) return;
  const was = markOf(S.tracker[key]?.stage);
  if (change.stage !== undefined) {
    const mark = markOf(change.stage);
    if (j && getMark(j) !== mark) applyMarks([j], mark, past);
    else if (!j) {
      S.skipAsk = noteSkip(key, was, mark, new Date().toISOString()) ? {ids: [key], title: S.tracker[key].title} : null;
      const fp = `id:${key}`;
      if (mark) { S.marks[key] = mark; S.markFps[fp] = mark; } else { delete S.marks[key]; delete S.markFps[fp]; }
      S.markAt[fp] = new Date().toISOString();
    }
  }
  const entry = S.tracker[key] || {...snapshot(j), stage: ''};
  S.tracker[key] = Object.assign(entry, change, {t: new Date().toISOString()});
  if (markOf(entry.stage) === 'applied' && was !== 'applied' && !past && !entry.applied) entry.applied = entry.t;
  saveTracking();
  scheduleSync();
}

/* One optional tap after a skip. It sits inside the role panel when that is open, because the panel blocks the page behind it. */
function chooseReason(reason) {
  const ask = S.skipAsk, now = new Date().toISOString();
  if (!ask) return;
  if (reason === 'already_applied') {
    applyMarks(S.jobs.filter(j => ask.ids.includes(reasonId(j))), 'applied', true);
    for (const id of ask.ids) if (S.tracker[id] && S.tracker[id].stage === 'skip') setEntry(id, {stage: 'applied'}, true);
  }
  for (const id of ask.ids) S.skipReasons[id] = {reason, t: now};
  S.skipAsk = null;
  saveTracking(); scheduleSync();
}
function renderSkipBar() {
  let bar = $('#skip-bar');
  if (!S.skipAsk) { if (bar) bar.remove(); return; }
  if (!bar) { bar = document.createElement('div'); bar.id = 'skip-bar'; bar.className = 'skip-bar'; bar.setAttribute('role', 'group'); bar.setAttribute('aria-label', 'Reason for skipping'); }
  const {ids, title} = S.skipAsk;
  bar.innerHTML = `<span class="q">${title ? `Skipped “${esc(title.length > 48 ? title.slice(0, 47) + '…' : title)}”. Why?` : `Skipped ${ids.length} roles. Why?`} <span class="sub">Optional</span></span>
    <div class="chips">${SKIP_REASONS.map(([k, l]) => `<button class="chip" data-reason="${k}" data-testid="reason-${k}">${l}</button>`).join('')}</div><button class="btn ghost icon sm" data-act="no-reason" data-testid="reason-none" aria-label="Close without a reason">${ico('x')}</button>`;
  ($('#drawer').open ? $('#drawer') : document.body).appendChild(bar);
}

/* ---------------------------------------------------------------- private sync: one file in your own private repository */
const SYNC_FILE = 'tracker.json';
const later = (a, b) => (a || '') >= (b || '') ? a : b;
const canon = v => Array.isArray(v) ? `[${v.map(canon).join()}]` : v && typeof v === 'object' ? `{${Object.keys(v).sort().filter(k => v[k] !== undefined).map(k => JSON.stringify(k) + ':' + canon(v[k])).join()}}` : JSON.stringify(v ?? null);
const localDoc = () => ({schema: 1, marks: S.marks, mark_fps: S.markFps, mark_at: S.markAt, tracker: S.tracker, skip_reasons: S.skipReasons, profile: S.profile, checks: S.checks});
/* The newer change wins, item by item, so edits made on two devices are both kept. */
function mergeDocs(a, b) {
  const keys = (x, y) => new Set([...Object.keys(x || {}), ...Object.keys(y || {})]);
  const out = {schema: 1, marks: {}, mark_fps: {}, mark_at: {}, tracker: {}, skip_reasons: {}, checks: {}};
  const [fa, fb, ta, tb] = [a.mark_fps || {}, b.mark_fps || {}, a.mark_at || {}, b.mark_at || {}];
  for (const k of new Set([...keys(fa, fb), ...keys(ta, tb)])) {
    const at = later(ta[k], tb[k]);
    const v = (ta[k] || '') === (tb[k] || '') ? fa[k] || fb[k] : at === ta[k] ? fa[k] : fb[k];
    if (v) out.mark_fps[k] = v;
    if (at) out.mark_at[k] = at;
  }
  for (const id of keys(a.marks, b.marks)) {
    const v = out.mark_at[`id:${id}`] ? out.mark_fps[`id:${id}`] : a.marks?.[id] || b.marks?.[id];
    if (v) out.marks[id] = v;
  }
  for (const part of ['tracker', 'skip_reasons']) for (const id of keys(a[part], b[part])) { // files saved before skip reasons existed have none
    const [x, y] = [a[part]?.[id], b[part]?.[id]];
    out[part][id] = !y || (x && (x.t || '') >= (y.t || '')) ? x : y;
  }
  for (const id of keys(a.checks, b.checks)) out.checks[id] = later(a.checks?.[id], b.checks?.[id]);
  out.profile = !b.profile || (a.profile && (a.profile.t || '') >= (b.profile.t || '')) ? a.profile || null : b.profile;
  return out;
}
const toB64 = text => { let bin = ''; new TextEncoder().encode(text).forEach(c => { bin += String.fromCharCode(c); }); return btoa(bin); };
async function ghSync(path, options = {}) {
  const r = await fetch(`https://api.github.com/repos/${S.sync.repo}${path}`, {cache: 'no-store', ...options, headers: {Accept: 'application/vnd.github+json', Authorization: `Bearer ${S.sync.token}`, ...(options.headers || {})}});
  if (r.status === 401) throw new Error('GitHub rejected the token. It may have expired.');
  if (r.status === 403) throw new Error('The token may not write to this repository. It needs Contents: Read and write.');
  return r;
}
async function syncNow() {
  if (!S.sync || S.syncing) { S.syncAgain = !!S.syncing; return; }
  S.syncing = true;
  try {
    if (!S.syncChecked) {
      const r = await ghSync('');
      if (!r.ok) throw new Error('Repository not found, or the token has no access to it.');
      if ((await r.json()).private !== true) throw new Error('That repository is public. Notes and applications are only saved to a private one.');
      S.syncChecked = true;
    }
    for (let attempt = 0; ; attempt++) {
      const got = await ghSync(`/contents/${SYNC_FILE}`);
      if (!got.ok && got.status !== 404) throw new Error(`GitHub answered ${got.status}.`);
      let remote = null, sha;
      if (got.ok) {
        sha = (await got.json()).sha;
        const raw = await ghSync(`/git/blobs/${sha}`, {headers: {Accept: 'application/vnd.github.raw+json'}});
        if (!raw.ok) throw new Error(`GitHub answered ${raw.status}.`);
        remote = await raw.json();
      }
      const merged = mergeDocs(localDoc(), remote || {});
      const changedHere = canon(merged) !== canon(localDoc());
      if (changedHere) {
        S.marks = merged.marks; S.markFps = merged.mark_fps; S.markAt = merged.mark_at; S.tracker = merged.tracker; S.skipReasons = merged.skip_reasons; S.checks = merged.checks; S.profile = merged.profile;
        saveTracking(); store.set('checks', S.checks); store.set('profile', S.profile);
      }
      if (!remote || canon(merged) !== canon(remote)) {
        const put = await ghSync(`/contents/${SYNC_FILE}`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({message: 'Update tracker', content: toB64(JSON.stringify(merged)), sha})});
        if ((put.status === 409 || put.status === 422) && attempt < 3) continue; // another device saved first: read it and merge again
        if (!put.ok) throw new Error(`GitHub answered ${put.status} when saving.`);
      }
      S.syncError = null; S.syncedAt = new Date().toISOString();
      if (changedHere && !isTyping()) render();
      break;
    }
  } catch (e) { S.syncError = e instanceof TypeError ? 'Could not reach GitHub.' : e.message; }
  S.syncing = false;
  renderSyncState();
  if (S.syncAgain) { S.syncAgain = false; scheduleSync(); }
}
function scheduleSync() { if (!S.sync) return; clearTimeout(S._sync); S._sync = setTimeout(syncNow, 2500); }
const isTyping = () => !!document.activeElement?.closest?.('textarea,input:not([type="checkbox"])');
const syncText = () => !S.sync ? 'Saved in this browser only.' : S.syncError ? `Not synced: ${S.syncError}` : S.syncedAt ? `Synced ${rel(S.syncedAt)} with ${S.sync.repo}.` : `Syncing with ${S.sync.repo}…`;
function renderSyncState() { const el = $('#sync-state'); if (el) { el.textContent = syncText(); el.classList.toggle('bad', !!S.syncError); } }

/* ---------------------------------------------------------------- fit: what the posting asks for against your profile */
const skillTerms = () => { const sc = S.cfg.scoring; return Object.assign({}, ...Object.values(sc.skills).filter(g => g && g.terms).map(g => g.terms), sc.requirements?.extra_terms || {}); };
const yearsText = r => !r || r.years_min == null ? '' : r.years_max ? `${r.years_min}–${r.years_max} yrs` : `${r.years_min}+ yrs`;
const hasProfile = () => !!S.profile && !!(S.profile.years || S.profile.skills?.length);
function fitOf(j) {
  const p = S.profile, r = j.req;
  if (!hasProfile() || !r) return null;
  const have = new Set(p.skills || []);
  let pts = 0, years = '';
  if (p.years && r.years_min != null) {
    if (p.years < r.years_min) { pts -= Math.min(10, 3 * (r.years_min - p.years)); years = 'short'; }
    else if (r.years_max && p.years > r.years_max + 2) { pts -= Math.min(6, 2 * (p.years - r.years_max - 2)); years = 'over'; }
    else years = 'ok';
  }
  const gaps = have.size ? r.must.filter(t => !have.has(t)) : [];
  if (have.size && r.must.length >= 2) pts += Math.round((1 - gaps.length / r.must.length - 0.5) * 10);
  return {pts, years, gaps};
}
const isDone = j => ['applied', 'skip'].includes(getMark(j));
const isNew = j => { const a = ageOf(j); return a != null && a <= 24 && !j.reposted && !isDone(j); };

/* ---------------------------------------------------------------- time + scoring (mirrors scanner/scoring.py) */
const HOUR = 3600e3;
const ageOf = j => j.posted_at ? Math.max(0, (Date.now() - Date.parse(j.posted_at)) / HOUR) : null;
// Listings that only say "1 day ago" are shown in days, the way the source states them, not as an invented hour count.
// Which searches returned a listing, by name, e.g. "found by Barclays company scan, IFRS 9 search".
const viaText = via => {
  if (!via || !via.length) return '';
  const label = {};
  (S.status?.queries || []).forEach(q => { label[q.id] = q.kind === 'company' ? `${q.label} company scan` : `${q.label} search`; });
  const names = [...new Set(via.map(v => label[v] || (v.startsWith('ats:') ? 'employer career portal' : v === 'naukri' ? 'Naukri search' : v.startsWith('alert:') ? `${pname(v.slice(6))} job alert email` : v)))];
  return `found by ${names.slice(0, 4).join(', ')}${names.length > 4 ? ` and ${names.length - 4} more` : ''}`;
};
const fmtAge = (h, precision) => h == null ? 'Date unknown' : precision === 'alert' ? `Alert ${h >= 48 ? Math.floor(h / 24) + 'd' : Math.max(1, Math.round(h)) + 'h'} ago` : h < 1 ? 'Under 1h ago' : (precision === 'day' && h >= 20) || h >= 48 ? `${Math.max(1, Math.floor(h / 24))}d ago` : `${Math.round(h)}h ago`;
const IST = new Intl.DateTimeFormat('en-IN', {timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false});
const fmtIST = iso => iso ? IST.format(new Date(iso)) + ' IST' : '—';
const rel = iso => { if (!iso) return 'never'; const h = (Date.now() - Date.parse(iso)) / HOUR; return h < 1 ? `${Math.max(1, Math.round(h * 60))}m ago` : h < 48 ? `${Math.round(h)}h ago` : `${Math.round(h / 24)}d ago`; };

function live(j) {
  const sc = S.cfg.scoring, w = sc.windows, age = ageOf(j);
  const fr = sc.freshness;
  let pts = fr.unknown_age_points;
  if (age != null) { const b = fr.age_points.find(b => age <= b.max_hours); pts = b ? b.points : 0; }
  let bonus = fr.unknown_applicant_points;
  if (j.applicants_n != null) { const b = fr.applicant_points.find(b => j.applicants_n <= b.max); bonus = b ? b.points : 0; }
  const fresh = Math.min(sc.weights.freshness, pts + bonus);
  const total = Math.min(j.score.cap, j.score.base + fresh);
  let excluded = j.excluded;
  if (excluded === 'below_threshold' && total >= sc.threshold) excluded = null;
  if (!excluded && total < sc.threshold) excluded = 'below_threshold';
  const band = excluded ? null : (sc.bands.find(b => total >= b.min) || {}).label || null;
  let fs;
  if (j.precision === 'alert' && j.platforms.length < 2 && age <= w.primary_hours) fs = {k: 'fresh', label: 'From a job alert', cls: 'info', icon: 'clock', why: 'Open when the alert email arrived. The email does not give the posting time.'};
  else if (age == null) fs = {k: 'unknown', label: 'Date unknown', cls: 'warn', icon: 'alert', why: 'No source gave a usable posting time.'};
  else if (age <= w.primary_hours) {
    if (j.ats_only) fs = {k: 'portal', label: 'Portal date · verify', cls: 'warn', icon: 'alert', why: 'Seen on the employer portal only. Portal dates are often stale; confirm on LinkedIn or Naukri.'};
    else if (j.platforms.length >= 2) fs = {k: 'verified', label: 'Verified fresh', cls: 'good', icon: 'check', why: `Posted within ${w.primary_hours}h and found on ${j.platforms.length} platforms.`};
    else if (age < w.verified_single_platform_hours) fs = {k: 'verified', label: 'Verified fresh', cls: 'good', icon: 'check', why: `Single platform, timestamp under ${w.verified_single_platform_hours}h.`};
    else fs = {k: 'fresh', label: 'Fresh · one source', cls: 'info', icon: 'clock', why: `Within ${w.primary_hours}h on one platform only; not independently confirmed.`};
  } else if (age <= w.secondary_hours) fs = {k: 'recent', label: 'Recent', cls: '', icon: 'clock', why: `Between ${w.primary_hours}h and ${w.secondary_hours}h old.`};
  else fs = {k: 'older', label: 'Older', cls: '', icon: 'clock', why: `More than ${w.secondary_hours}h old.`};
  const fit = fitOf(j);
  return {age, fresh, total, excluded, band, fs, fit, rank: total + (fit ? fit.pts : 0)};
}
const bandCls = b => b === 'Tier 1' ? 't1' : b === 'Tier 2' ? 't2' : b === 'Tier 3' ? 't3' : 'x';
const scoreBox = (j, L) => `<span class="score ${bandCls(L.band)}" title="${esc(L.band || 'Filtered out')}">${L.total}<small>${L.band ? L.band.replace('Tier ', 'T') : 'OUT'}</small></span>`;
const applyUrl = j => safeUrl(j.apply_url) || safeUrl((j.sources.find(s => s.platform === 'linkedin') || j.sources[0] || {}).url);
const PLATFORM = {linkedin: 'LinkedIn', naukri: 'Naukri', workday: 'Workday', greenhouse: 'Greenhouse', lever: 'Lever', smartrecruiters: 'SmartRecruiters', oracle: 'Oracle HCM', ashby: 'Ashby', eightfold: 'Eightfold', phenom: 'Phenom', radancy: 'Radancy', avature: 'Avature', beesite: 'Deutsche Bank Careers', bofa: 'BofA Careers', wellsfargo: 'Wells Fargo Careers', amazon: 'Amazon Jobs', atlassian: 'Atlassian Careers', successfactors: 'SuccessFactors', goldman: 'Goldman Careers', career_portal: 'Career Portal', darwinbox: 'Darwinbox', peoplestrong: 'PeopleStrong', brassring: 'BrassRing', icims: 'iCIMS', workable: 'Workable', jsonld_sitemap: 'Career Sitemap', adzuna: 'Adzuna', iimjobs: 'iimjobs', hirist: 'Hirist', indeed: 'Indeed', efinancialcareers: 'eFinancialCareers', glassdoor: 'Glassdoor', foundit: 'Foundit'};
const pname = p => PLATFORM[p] || p;
const exLabel = id => id === 'irrelevant' ? 'Not relevant' : ((S.cfg.scoring.exclusions.find(x => x.id === id) || {}).label || id);
const emp = id => S.cfg.employers.find(e => e.id === id);

/* ---------------------------------------------------------------- deep links (Section 3.2) */
const liUrl = (keywords, seconds = 86400, location = 'India', levels = '4,5', ids = null) =>
  'https://www.linkedin.com/jobs/search/?' + new URLSearchParams({keywords, location, ...(ids && ids.length ? {f_C: ids.join(',')} : {}), f_TPR: 'r' + seconds, sortBy: 'DD', ...(levels ? {f_E: levels} : {})}).toString();
const liCompanyJobs = slug => `https://www.linkedin.com/company/${encodeURIComponent(slug)}/jobs/`;
function nkUrl({k, l, experience, ctc}) {
  let slug = k.toLowerCase().replace(/&/g, 'and').replace(/'/g, '').trim().split(/\s+/).join('-') + '-jobs';
  if (l) slug += '-in-' + l.toLowerCase().trim().split(/\s+/).join('-');
  let u = `https://www.naukri.com/${encodeURIComponent(slug)}?k=${encodeURIComponent(k)}`;
  if (l) u += `&l=${encodeURIComponent(l)}`;
  if (experience != null) u += `&experience=${experience}`;
  (ctc || []).forEach(c => { u += `&ctcFilter=${c}`; });
  return u + '&jobAge=1';
}

/* ---------------------------------------------------------------- data */
async function getJSON(name) {
  const r = await fetch(`${DATA}${name}?t=${Date.now()}`, {cache: 'no-store'});
  if (!r.ok) throw new Error(`${name}: HTTP ${r.status}`);
  return r.json();
}
async function load(quiet) {
  try {
    const [cfg, status, jobs] = await Promise.all([getJSON('config.json'), getJSON('status.json'), getJSON('jobs.json')]);
    const changed = !S.status || S.status.finished !== status.finished || S.status.rescored_at !== status.rescored_at;
    S.cfg = cfg; S.status = status; S.jobs = jobs.jobs || []; S.loadError = null; S.loaded = true;
    syncMarkFps();
    const w = cfg.scoring.windows;
    S.thin = status.state === 'complete' && (status.funnel?.qualified_primary ?? w.secondary_trigger_below) < w.secondary_trigger_below;
    if (!quiet && S.thin && !S._windowSet) S.f.window = w.secondary_hours;
    S._windowSet = true;
    return changed;
  } catch (e) {
    S.loadError = e.message; S.loaded = true; return false;
  }
}
async function checkRun() {
  try {
    const r = await fetch(`${API}/actions/workflows/${WORKFLOW}/runs?per_page=1`, {headers: {Accept: 'application/vnd.github+json'}});
    if (!r.ok) return;
    const run = (await r.json()).workflow_runs?.[0];
    const was = S.run && S.run.status !== 'completed';
    S.run = run || null;
    renderScanState();
    if (run && run.status !== 'completed') { clearTimeout(S._poll); S._poll = setTimeout(checkRun, 60000); }
    else if (was) { const changed = await load(true); render(); toast(changed ? 'Scan finished. Results updated.' : 'Scan finished. Publishing results…'); if (!changed) setTimeout(async () => { await load(true); render(); }, 90000); }
  } catch (e) { /* rate limited or offline: the page still works */ }
}

/* ---------------------------------------------------------------- header */
function nextRun() {
  const s = S.cfg?.search?.schedule; if (!s) return null;
  const match = /^(\d+) (?:\*\/(\d+)|(\d+(?:,\d+)*)) \* \* \*$/.exec(s.cron_utc);
  if (!match) return null;
  const hours = match[3] ? new Set(match[3].split(',').map(Number)) : null;
  const now = new Date(), d = new Date(now);
  d.setUTCMinutes(Number(match[1]), 0, 0);
  for (let i = 0; i <= 24; i++, d.setUTCHours(d.getUTCHours() + 1)) {
    if (d > now && (match[2] ? d.getUTCHours() % Number(match[2]) === 0 : hours.has(d.getUTCHours()))) return d;
  }
  return null;
}
function renderScanState() {
  const el = $('#scan-state'), st = S.status, run = S.run;
  let cls = '', html = '';
  if (run && run.status !== 'completed') {
    const mins = Math.max(0, Math.round((Date.now() - Date.parse(run.run_started_at || run.created_at)) / 60000));
    cls = 'run'; html = `Scan running · ${mins}m · ${ext(run.html_url, 'view', '', 'link-run')}`;
  } else if (!st) html = 'Loading…';
  else if (st.state === 'never_run') { cls = 'warn'; html = 'No scan yet'; }
  else {
    const li = st.sources?.linkedin || {}, gaps = li.state !== 'ok' || (run && run.conclusion === 'failure');
    cls = gaps ? 'warn' : 'ok';
    const nx = nextRun();
    html = `<span title="${esc(fmtIST(st.finished))}">Updated ${esc(rel(st.finished))}</span><span class="hide-sm"> · next ${esc(nx ? fmtIST(nx.toISOString()) : '—')}</span>${run && run.conclusion === 'failure' ? ' · ' + ext(run.html_url, 'last run failed') : ''}`;
  }
  el.className = 'scan-state ' + cls;
  el.innerHTML = `<span class="dot"></span><span>${html}</span>`;
  const b = $('#btn-refresh'), running = run && run.status !== 'completed';
  b.classList.toggle('spin', !!running);
  b.lastElementChild.textContent = running ? 'Scanning' : 'Refresh';
}
function renderTabs() {
  const fresh = S.loaded && S.cfg ? shortlistBase().filter(x => x.L.age != null && x.L.age <= S.cfg.scoring.windows.primary_hours && !x.L.excluded && !isDone(x.j) && (!S.f.indiaOnly || isIndia(x.j)) && (!S.f.hideReposts || !x.j.reposted)).length : null;
  const tabs = [['shortlist', 'Shortlist', fresh], ['tracker', 'Tracker', tracked().length || null], ['employers', 'Employers', S.cfg ? S.cfg.employers.length : null], ['launcher', 'Search launcher'], ['coverage', 'Coverage'], ['logic', 'Logic']];
  $('#tabs').innerHTML = tabs.map(([id, label, n]) => `<button class="tab" role="tab" aria-selected="${S.tab === id}" data-tab="${id}" data-testid="tab-${id}">${label}${n != null ? `<span class="n">${n}</span>` : ''}</button>`).join('');
}

/* ---------------------------------------------------------------- shortlist */
function shortlistBase() { return S.jobs.filter(j => !j.closed).map(j => ({j, L: live(j)})); }
const NON_INDIA_CITIES = new Set(['Outside India', 'Dubai', 'Riyadh', 'Doha', 'Abu Dhabi', 'Jeddah', 'Muscat', 'Manama', 'Kuwait City']);
const isIndia = j => j.city_group !== 'none' && !NON_INDIA_CITIES.has(j.city);
const STRONG_SCORE = 75, SECOND_LOOK_DAYS = 14;
const isSecondLook = ({j, L}) => getMark(j) === 'skip' && !L.excluded && L.total >= STRONG_SCORE && Date.now() - Date.parse(j.first_seen) <= SECOND_LOOK_DAYS * 864e5;
function matchesFilters({j, L}, opts = {}) {
  const f = S.f.second ? {...S.f, window: 0, onlyNew: false, hideReposts: false, hideDone: false} : S.f, q = f.q.trim().toLowerCase();
  if (f.second && !isSecondLook({j, L})) return false;
  if (!f.excluded && L.excluded) return false;
  if (f.indiaOnly && !isIndia(j)) return false;
  if (f.window && (L.age == null || L.age > f.window)) return false;
  if (f.onlyNew && (L.age == null || L.age > 24 || j.reposted)) return false;
  if (f.hideReposts && j.reposted) return false;
  if (f.bands.size && !f.bands.has(L.band)) return false;
  if (f.category && j.category !== f.category) return false;
  if (f.city && !(j.cities || []).includes(f.city) && j.city !== f.city) return false;
  if (f.platform && !j.platforms.includes(f.platform)) return false;
  if (f.target && !j.employer_id) return false;
  if (f.verified && L.fs.k !== 'verified') return false;
  if (f.atsOnly && !j.ats_only) return false;
  if (!opts.ignoreHideDone && f.hideDone && isDone(j)) return false;
  if (q && !(`${j.title} ${j.company} ${j.location} ${(j.cities || []).join(' ')} ${Object.values(j.matched || {}).flat().join(' ')}`.toLowerCase().includes(q))) return false;
  return true;
}
function filtered() {
  let rows = shortlistBase().filter(x => matchesFilters(x));
  const {key, dir} = S.sort;
  const val = {score: r => r.L.rank, posted: r => -(r.L.age ?? 1e9), company: r => r.j.company.toLowerCase(), applicants: r => -(r.j.applicants_n ?? 1e9)}[key];
  rows.sort((a, b) => (a.L.excluded ? 1 : 0) - (b.L.excluded ? 1 : 0) || (val(a) < val(b) ? -1 : val(a) > val(b) ? 1 : 0) * dir || (a.L.age ?? 1e9) - (b.L.age ?? 1e9));
  return rows;
}
const freshTag = L => `<span class="tag ${L.fs.cls}" title="${esc(L.fs.why)}">${ico(L.fs.icon)}${esc(L.fs.label)}</span>`;
const GRADE_RX = [
  [/\b(?:managing director|md)\b/i, 'MD'],
  [/\bsvp\b|senior vice president|\bc14\b/i, 'SVP'],
  [/\bevp\b/i, 'EVP'],
  [/\bexecutive director\b|\bed\b/i, 'ED'],
  [/\bavp\b|assistant vice president|\bc12\b/i, 'AVP'],
  [/\bdvp\b|deputy vice president/i, 'DVP'],
  [/\bvp\b|vice president|\bc13\b|\bgcb4\b/i, 'VP'],
  [/\bgeneral manager\b|\bgm\b/i, 'GM'],
  [/\bassociate director\b/i, 'Associate Director'],
  [/\bdirector\b/i, 'Director'],
  [/\bhead\b/i, 'Head'],
  [/\bprincipal\b/i, 'Principal'],
  [/\bsenior manager\b|\bsr\.?\s*manager\b|\bgcb5\b/i, 'Senior Manager'],
  [/\bassistant manager\b/i, 'Assistant Manager'],
  [/\bmanager\b|\bc11\b/i, 'Manager'],
  [/\bsenior consultant\b|\bsr\.?\s*consultant\b/i, 'Senior Consultant'],
  [/\bsenior (?:\w+ ){0,2}analyst\b|\bsr\.?\s*(?:\w+ ){0,2}analyst\b/i, 'Senior Analyst'],
  [/\blead\b/i, 'Lead'],
];
function gradeOf(j) {
  const title = j.title || '';
  for (const [rx, label] of GRADE_RX) if (rx.test(title)) return label;
  const fallback = j.score?.seniority_label;
  return fallback && fallback !== 'Not stated' ? fallback : '';
}
const gradeTag = j => {
  const g = gradeOf(j);
  return g ? `<span class="tag info" title="Seniority grade">${esc(g)}</span>` : '';
};
function workModeTag(j) {
  const text = `${j.title || ''} ${j.location || ''} ${j.city || ''} ${j.excerpt || ''}`;
  if (/\bhybrid\b/i.test(text)) return '<span class="tag">Hybrid</span>';
  if (/\bremote\b|\bwork from home\b|\bwfh\b/i.test(text)) return '<span class="tag">Remote</span>';
  return '';
}
const yearsTag = (j, L) => {
  const y = yearsText(j.req), f = L.fit;
  return y ? `<span class="tag${f && f.years === 'short' ? ' warn' : ''}" title="Experience asked for in the posting">${esc(y)}</span>` : '';
};
function skillLists(j, L) {
  const gaps = (L.fit && L.fit.gaps) ? L.fit.gaps : [];
  const gapSet = new Set(gaps);
  const haveSet = new Set(S.profile?.skills || []);
  const raw = haveSet.size > 0
    ? [
        ...(j.req?.must || []).filter(s => haveSet.has(s)),
        ...(j.matched?.stack || []),
        ...(j.matched?.core || []),
        ...(j.matched?.techniques || []),
        ...(j.req?.nice || []).filter(s => haveSet.has(s)),
      ]
    : [
        ...(j.req?.must || []),
        ...(j.matched?.stack || []),
        ...(j.matched?.core || []),
        ...(j.matched?.techniques || []),
      ];
  const seen = new Set(), positive = [];
  for (const s of raw) {
    if (!s || seen.has(s) || gapSet.has(s)) continue;
    seen.add(s);
    positive.push(s);
  }
  return {positive, gaps};
}
const posSkillTags = (list, max = 5) => {
  if (!list.length) return '';
  const shown = list.slice(0, max), rest = list.slice(max);
  return shown.map(s => `<span class="tag good">${esc(s)}</span>`).join('')
    + (rest.length ? `<span class="tag" title="${esc(rest.join(', '))}">+${rest.length}</span>` : '');
};
const gapSkillTags = (gaps, max = 4) => {
  if (!gaps.length) return '';
  const shown = gaps.slice(0, max), rest = gaps.slice(max);
  return shown.map(s => `<span class="tag bad" title="Must-have skill not in your profile">−${esc(s)}</span>`).join('')
    + (rest.length ? `<span class="tag bad" title="More missing must-have skills: ${esc(rest.join(', '))}">+${rest.length}</span>` : '')
    + `<span class="sr">${gaps.length} gap${gaps.length === 1 ? '' : 's'}</span>`;
};
const saveStarBtn = (j, i) => {
  const saved = getMark(j) === 'saved';
  return `<button class="btn sm star${saved ? ' on' : ''}" data-quick-save="${esc(j.id)}" data-testid="button-save-pick-${i + 1}" aria-pressed="${saved}" aria-label="${saved ? 'Remove saved mark for' : 'Save'} ${esc(j.title)}" title="${saved ? 'Remove saved mark' : 'Save role'}">${ico('star')}</button>`;
};
const fitTags = (j, L) => {
  const {positive, gaps} = skillLists(j, L);
  return yearsTag(j, L) + posSkillTags(positive, 5) + gapSkillTags(gaps, 4);
};
const srcTags = j => j.platforms.map(p => `<span class="tag">${esc(pname(p))}</span>`).join('');
const cityLabel = j => {
  const extra = (j.cities || []).filter(c => c && c !== j.city);
  return `${esc(j.city)}${extra.length ? ` <span class="tag" title="${esc(j.cities.join(', '))}">+${extra.length}</span>` : ''}`;
};
const markSel = j => {
  const cur = getMark(j);
  return `<select class="mark" data-mark="${esc(j.id)}" data-testid="select-mark-${esc(j.id)}" aria-label="Tracking status for ${esc(j.title)}">${[['', 'New'], ['saved', 'Saved'], ['applied', 'Applied'], ['skip', 'Skip']].map(([v, l]) => `<option value="${v}"${cur === v ? ' selected' : ''}>${l}</option>`).join('')}</select>`;
};

/* Second look: a skipped role with its date and the two ways back. */
const secondLookCell = j => {
  const at = markedAt(j), why = SKIP_REASONS.find(([k]) => k === S.skipReasons[reasonId(j)]?.reason);
  return `${why ? `<span class="tag">${esc(why[1])}</span>` : ''}<div class="sub" data-testid="second-date-${esc(j.id)}">${at ? `Skipped ${esc(rel(at))}` : `First seen ${esc(fmtIST(j.first_seen))}`}</div><div class="links">
    <button class="btn sm" data-set-mark="" data-id="${esc(j.id)}" data-testid="button-reopen-${esc(j.id)}">Reopen</button>
    <button class="btn sm" data-set-mark="applied" data-id="${esc(j.id)}" data-testid="button-applied-${esc(j.id)}">I applied</button></div>`;
};

function syncSelection() {
  const ids = new Set(filtered().map(({j}) => j.id));
  S.selected = new Set([...S.selected].filter(id => ids.has(id)));
  const all = $('#select-all-jobs');
  if (all) {
    all.checked = ids.size > 0 && S.selected.size === ids.size;
    all.indeterminate = S.selected.size > 0 && S.selected.size < ids.size;
    all.disabled = !ids.size;
  }
  const count = $('#selection-count');
  if (count) count.textContent = `${S.selected.size} of ${ids.size} matching jobs selected`;
  document.querySelectorAll('[data-select-job]').forEach(input => {
    input.checked = S.selected.has(input.dataset.selectJob);
    input.closest('tr').classList.toggle('selected', input.checked);
  });
  document.querySelectorAll('[data-bulk-mark],[data-act="clear-selection"]').forEach(button => { button.disabled = !S.selected.size; });
}

function bulkMark(value) {
  if (!['', 'saved', 'applied', 'skip'].includes(value)) return;
  // Take a snapshot before hideDone removes marked jobs from the current results.
  const list = filtered().map(({j}) => j).filter(j => S.selected.has(j.id));
  if (!list.length) return;
  applyMarks(list, value);
  S.selected.clear();
  render();
  toast(`${list.length} job${list.length === 1 ? '' : 's'} marked ${value === 'skip' ? 'Skip' : value === 'applied' ? 'Applied' : value === 'saved' ? 'Saved' : 'New'}.`);
}

/* Daily target: what you applied to today (IST) and the best unmarked roles, whatever the filters below say. */
const DAILY_TARGET = 5;
const istDay = d => new Intl.DateTimeFormat('en-CA', {timeZone: 'Asia/Kolkata'}).format(new Date(d));
const appliedToday = () => Object.values(S.tracker).filter(e => e.applied && markOf(e.stage) === 'applied' && istDay(e.applied) === istDay(Date.now())).length;
function bestUnmarked() {
  const seen = new Set();
  return shortlistBase().filter(({j, L}) => !L.excluded && L.total >= STRONG_SCORE && isIndia(j) && !j.reposted && !getMark(j))
    .sort((a, b) => b.L.rank - a.L.rank || (a.L.age ?? 1e9) - (b.L.age ?? 1e9))
    .filter(({j}) => { const k = j.role_key || j.id; return !seen.has(k) && seen.add(k); }).slice(0, DAILY_TARGET);
}
function dailyPanel() {
  const n = appliedToday(), best = bestUnmarked();
  return `<div class="panel daily" data-testid="panel-daily">
    <div class="head"><h2 class="h2" data-testid="text-applied-today">Applied today: ${n} of ${DAILY_TARGET}</h2><span class="sub">${n >= DAILY_TARGET ? 'Target reached. ' : ''}The best unmarked roles scoring ${STRONG_SCORE}+, reposts left out</span></div>
    ${best.length ? `<ol>${best.map(({j, L}) => `<li data-testid="daily-${esc(j.id)}">${scoreBox(j, L)}<div><button class="t" data-open="${esc(j.id)}">${esc(j.title)}</button><div class="sub">${esc(j.company)} · ${esc(j.city)} · ${esc(fmtAge(L.age, j.precision))}</div></div>
      <div class="links">${ext(applyUrl(j), 'Apply ' + ico('out'), 'btn sm primary')}<button class="btn sm" data-set-mark="applied" data-id="${esc(j.id)}" data-testid="daily-applied-${esc(j.id)}">I applied</button><button class="btn sm" data-quick-skip="${esc(j.id)}" data-testid="daily-skip-${esc(j.id)}">Skip</button></div></li>`).join('')}</ol>` : ''}
    ${best.length < DAILY_TARGET ? `<p class="sub" data-testid="text-daily-short">${best.length ? `Only ${best.length} unmarked role${best.length === 1 ? ' scores' : 's score'} ${STRONG_SCORE}+ right now.` : `No unmarked role scores ${STRONG_SCORE}+ right now.`} Weaker roles are not added to fill the list.</p>` : ''}</div>`;
}

function viewShortlist() {
  const st = S.status, sc = S.cfg.scoring, w = sc.windows;
  if (st.state === 'never_run') {
    return `<section class="view"><div class="panel empty" data-testid="empty-never-run"><h3>No scan has run yet</h3><p>Scans run automatically every 4 hours, or start one now. A sharded scan takes about 20 to 30 minutes.</p><button class="btn primary" data-act="refresh" data-testid="button-first-scan">${ico('refresh')} Run first scan</button></div></section>`;
  }
  const f = S.f;
  const base = shortlistBase().filter(x => !x.L.excluded && !isDone(x.j) && (!f.indiaOnly || isIndia(x.j)) && (!f.hideReposts || !x.j.reposted));
  const in30 = base.filter(x => x.L.age != null && x.L.age <= w.primary_hours), in72 = base.filter(x => x.L.age != null && x.L.age <= w.secondary_hours);
  const li = st.sources?.linkedin || {}, at = st.sources?.ats || {};
  const t1Band = sc.bands.find(b => b.label === 'Tier 1'), t2Band = sc.bands.find(b => b.label === 'Tier 2');
  const kpis = [
    ['lead', in30.length, `Fresh roles, last ${w.primary_hours}h`, `${in72.length} within ${w.secondary_hours}h`],
    ['', in30.filter(x => x.L.fs.k === 'verified').length, 'Verified fresh', '2+ platforms or under 12h'],
    ['', in30.filter(x => x.L.band === 'Tier 1').length, 'Tier 1', t1Band ? `Score ${t1Band.min}+` : 'Score 85+'],
    ['', in30.filter(x => x.L.band === 'Tier 2').length, 'Tier 2', t2Band ? `Score ${t2Band.range}` : 'Score 72–84'],
    ['', new Set(in72.map(x => x.j.employer_id).filter(Boolean)).size, 'Target employers hiring', `of ${S.cfg.employers.filter(e => !e.same_as).length} tracked, ${w.secondary_hours}h`],
    ['', `${li.ok ?? 0}/${li.queries ?? 0}`, 'LinkedIn queries answered', `${at.ok ?? 0}/${at.configured ?? 0} career portals`],
  ];
  const rows = filtered();
  const secondN = shortlistBase().filter(x => isSecondLook(x) && (!f.indiaOnly || isIndia(x.j))).length;
  const hiddenDone = f.hideDone && !f.second ? shortlistBase().filter(x => matchesFilters(x, {ignoreHideDone: true}) && isDone(x.j)).length : 0;
  const win = f.window || 1e9;
  const rankedTop = shortlistBase()
    .filter(x => !x.L.excluded && (!f.indiaOnly || isIndia(x.j)) && (!f.hideReposts || !x.j.reposted) && x.L.age != null && x.L.age <= win && !isDone(x.j))
    .sort((a, b) => (a.j.reposted ? 1 : 0) - (b.j.reposted ? 1 : 0) || b.L.rank - a.L.rank || a.L.age - b.L.age);
  const top = [], seenRoles = new Set();
  for (const item of rankedTop) {
    const rk = item.j.role_key || item.j.id;
    if (seenRoles.has(rk)) continue;
    seenRoles.add(rk);
    top.push(item);
    if (top.length >= 10) break;
  }
  const notes = [];
  if (S.thin) notes.push(`<div class="note" data-testid="note-secondary">${ico('info')}<span>Fewer than ${w.secondary_trigger_below} roles cleared the threshold in ${w.primary_hours}h, so this page opens on the last ${w.secondary_hours}h.</span></div>`);
  const due = tracked().filter(([, e]) => isDue(e)).length;
  if (due) notes.push(`<div class="note warn" data-testid="note-followups">${ico('clock')}<span>${due} follow-up${due === 1 ? ' is' : 's are'} due. <a href="#main" data-goto="tracker">Open the tracker</a></span></div>`);
  if (li.state && li.state !== 'ok') notes.push(`<div class="note warn" data-testid="note-coverage">${ico('alert')}<span>LinkedIn answered ${li.ok ?? 0} of ${li.queries ?? 0} queries${li.aborted ? ' before rate limiting stopped the scan' : ''}. Missing queries are gaps, not zero vacancies. <a href="#main" data-goto="coverage">See coverage</a></span></div>`);
  if (naukriHealth()) notes.push(`<div class="note" data-testid="note-naukri-short">${ico('info')}<span>Few Naukri alerts are arriving (${naukriHealth().n} ${esc(naukriHealth().period)}). <a href="#main" data-goto="launcher">See which alerts to create</a></span></div>`);
  const cities = [...new Set(S.jobs.flatMap(j => j.cities?.length ? j.cities : [j.city]))].filter(Boolean).sort();
  const plats = [...new Set(S.jobs.flatMap(j => j.platforms))].sort();
  const sortBtn = (k, label) => `<button data-sort="${k}" data-testid="sort-${k}">${label}${S.sort.key === k ? (S.sort.dir < 0 ? ' ↓' : ' ↑') : ''}</button>`;
  const shown = rows.slice(0, S.limit);
  return `<section class="view">
  <div class="kpis">${kpis.map(([c, v, l, d], i) => `<div class="kpi ${c}" data-testid="kpi-${i}"><div class="v">${esc(v)}</div><div class="l">${esc(l)}</div><div class="d">${esc(d)}</div></div>`).join('')}</div>
  ${notes.join('')}
  ${dailyPanel()}
  <div class="head"><h2 class="h2">Top ${top.length || 10} to apply</h2><span class="sub">${f.window ? `Last ${f.window >= 168 ? '7 days' : f.window + 'h'}` : 'All dates'}, ${hasProfile() ? 'new first, then score adjusted for your fit' : 'ranked by score then freshness · <a href="#main" data-goto="tracker">Set your profile to see your fit</a>'}</span></div>
  ${top.length ? `<ol class="top10">${top.map(({j, L}, i) => {
      const {positive, gaps} = skillLists(j, L);
      return `<li class="pick" data-testid="pick-${i + 1}">
      <span class="rank">${i + 1}</span>
      <div><button class="t" data-open="${esc(j.id)}" data-testid="button-open-pick-${i + 1}">${esc(j.title)}</button><div class="m"><b>${esc(j.company)}</b> · ${cityLabel(j)} · ${esc(fmtAge(L.age, j.precision))}${j.applicants_text ? ' · ' + esc(j.applicants_text) : ''}</div><div class="tags">${isNew(j) ? '<span class="tag new">New</span>' : ''}${freshTag(L)}${j.reposted ? `<span class="tag warn"${j.original_posted_at ? ` title="Originally posted ${esc(fmtIST(j.original_posted_at))}"` : ''}>Repost</span>` : ''}${j.tier ? `<span class="tag">${esc(j.tier)}</span>` : ''}${gradeTag(j)}${yearsTag(j, L)}${workModeTag(j)}</div>${positive.length ? `<div class="tags">${posSkillTags(positive, 5)}</div>` : ''}${gaps.length ? `<div class="tags">${gapSkillTags(gaps, 4)}</div>` : ''}</div>
      <div class="side">${scoreBox(j, L)}${saveStarBtn(j, i)}<button class="btn sm" data-quick-skip="${esc(j.id)}" data-testid="button-skip-pick-${i + 1}" title="Skip this role permanently">Skip</button>${ext(applyUrl(j), 'Apply ' + ico('out'), 'btn sm primary', `link-apply-pick-${i + 1}`)}</div></li>`;
    }).join('')}</ol>`
    : `<div class="panel empty" data-testid="empty-top"><h3>Nothing cleared the threshold in this window</h3><p>Widen the window, or check coverage before treating this as a quiet day.</p></div>`}
  <div class="head"><h2 class="h2">All roles</h2><div class="links"><span class="sub" data-testid="text-count">${rows.length} shown${hiddenDone ? ` · ${hiddenDone} skipped/applied hidden` : ''}</span><button class="btn sm" data-act="csv" data-testid="button-csv">${ico('down')} CSV</button></div></div>
  <div class="filters" role="group" aria-label="Filters">
    <div class="seg" role="group" aria-label="Posting window">${[[30, '30h'], [72, '72h'], [168, '7d'], [0, 'All']].map(([v, l]) => `<button aria-pressed="${f.window === v}" data-window="${v}" data-testid="filter-window-${v}">${l}</button>`).join('')}</div>
    <div class="chips" role="group" aria-label="Tier">${sc.bands.map(b => `<button class="chip" aria-pressed="${f.bands.has(b.label)}" data-band="${esc(b.label)}" data-testid="filter-${b.label.replace(' ', '').toLowerCase()}">${esc(b.label)}</button>`).join('')}</div>
    <select data-f="category" data-testid="filter-category" aria-label="Employer category"><option value="">All categories</option>${Object.entries(S.cfg.categories).map(([k, v]) => `<option value="${k}"${f.category === k ? ' selected' : ''}>${k} · ${esc(v)}</option>`).join('')}</select>
    <select data-f="city" data-testid="filter-city" aria-label="City"><option value="">All cities</option>${cities.map(c => `<option${f.city === c ? ' selected' : ''}>${esc(c)}</option>`).join('')}</select>
    <select data-f="platform" data-testid="filter-platform" aria-label="Platform"><option value="">All platforms</option>${plats.map(p => `<option value="${esc(p)}"${f.platform === p ? ' selected' : ''}>${esc(pname(p))}</option>`).join('')}</select>
    <div class="grow"><label class="sr" for="q">Search roles</label><input type="search" id="q" data-testid="input-search" placeholder="Search title, company, skill" value="${esc(f.q)}"></div>
    <label class="check"><input type="checkbox" data-t="indiaOnly" data-testid="toggle-india-only"${f.indiaOnly ? ' checked' : ''}>India only</label>
    <label class="check"><input type="checkbox" data-t="target" data-testid="toggle-target"${f.target ? ' checked' : ''}>Target employers</label>
    <label class="check"><input type="checkbox" data-t="verified" data-testid="toggle-verified"${f.verified ? ' checked' : ''}>Verified fresh</label>
    <label class="check"><input type="checkbox" data-t="atsOnly" data-testid="toggle-ats-only"${f.atsOnly ? ' checked' : ''}>ATS only</label>
    <label class="check"><input type="checkbox" data-t="onlyNew" data-testid="toggle-only-new"${f.onlyNew ? ' checked' : ''}>New in 24h</label>
    <label class="check" title="Skipped roles that are still open, first seen in the last ${SECOND_LOOK_DAYS} days and scoring ${STRONG_SCORE}+"><input type="checkbox" data-t="second" data-testid="toggle-second-look"${f.second ? ' checked' : ''}>Second look (${secondN})</label>
    <label class="check"><input type="checkbox" data-t="hideReposts" data-testid="toggle-hide-reposts"${f.hideReposts ? ' checked' : ''}>Hide reposts</label>
    <label class="check"><input type="checkbox" data-t="hideDone" data-testid="toggle-hide-done"${f.hideDone ? ' checked' : ''}>Hide applied and skipped</label>
    <label class="check"><input type="checkbox" data-t="excluded" data-testid="toggle-excluded"${f.excluded ? ' checked' : ''}>Show filtered-out</label>
  </div>
  ${f.second ? `<div class="note" data-testid="note-second-look">${ico('info')}<span>Roles you skipped that are still open, were first seen in the last ${SECOND_LOOK_DAYS} days and score ${STRONG_SCORE}+ today. The posting window, repost and “hide applied and skipped” filters do not apply here.</span></div>` : ''}
  <div class="bulk-actions" role="group" aria-label="Bulk job tracking">
    <label class="check"><input type="checkbox" id="select-all-jobs" data-testid="select-all-jobs">Select all matching jobs</label>
    <span id="selection-count" class="sub" role="status" aria-live="polite"></span>
    <button class="btn sm" data-bulk-mark="applied" data-testid="bulk-applied" disabled>Mark Applied</button>
    <button class="btn sm" data-bulk-mark="skip" data-testid="bulk-skip" disabled>Mark Skip</button>
    <button class="btn sm" data-bulk-mark="saved" data-testid="bulk-saved" disabled>Mark Saved</button>
    <button class="btn sm" data-bulk-mark="" data-testid="bulk-new" disabled>Reset to New</button>
    <button class="btn sm ghost" data-act="clear-selection" disabled>Clear selection</button>
    <span class="sub bulk-scope">Select all includes matching jobs behind “Show more”, not jobs outside your filters.</span>
  </div>
  ${rows.length ? `<div class="tablewrap"><table data-testid="table-roles"><thead><tr><th><span class="sr">Select jobs</span></th><th>${sortBtn('score', 'Score')}</th><th>Role</th><th>Location</th><th>${sortBtn('posted', 'Posted')}</th><th>${sortBtn('applicants', 'Applicants')}</th><th>Found on</th><th>Track</th><th><span class="sr">Apply</span></th></tr></thead><tbody>
    ${shown.map(({j, L}) => {
      const {positive, gaps} = skillLists(j, L);
      const roleMeta = `${gradeTag(j)}${yearsTag(j, L)}${workModeTag(j)}${posSkillTags(positive, 5)}${gapSkillTags(gaps, 4)}`;
      return `<tr class="rowlink${L.excluded ? ' dim' : ''}" tabindex="0" data-open="${esc(j.id)}" data-testid="row-role-${esc(j.id)}">
      <td class="job-selection"><input type="checkbox" data-select-job="${esc(j.id)}" data-testid="select-job-${esc(j.id)}" aria-label="Select ${esc(j.title)} at ${esc(j.company)}"></td>
      <td>${scoreBox(j, L)}</td>
      <td class="role"><div class="t">${esc(j.title)}${isNew(j) ? '<span class="tag new">New</span>' : ''}</div><div class="c">${esc(j.company)}${j.tier ? ` <span class="tag">${esc(j.tier)}</span>` : ''}${j.reposted ? ` <span class="tag warn"${j.original_posted_at ? ` title="Originally posted ${esc(fmtIST(j.original_posted_at))}"` : ''}>Repost</span>` : ''}${L.excluded ? ` <span class="tag bad">${esc(exLabel(L.excluded))}</span>` : ''}${j.score.title_only ? ' <span class="tag" title="Description not read; skills estimated from the title">Title only</span>' : ''}</div>${roleMeta ? `<div class="tags role-meta">${roleMeta}</div>` : ''}</td>
      <td>${cityLabel(j)}</td>
      <td class="nowrap">${esc(fmtAge(L.age, j.precision))}<div style="margin-top:4px">${freshTag(L)}</div></td>
      <td class="muted">${esc(j.applicants_text || j.badge || '—')}</td>
      <td><div class="tags">${srcTags(j)}</div></td>
      <td>${f.second ? secondLookCell(j) : markSel(j)}</td>
      <td>${ext(applyUrl(j), 'Apply ' + ico('out'), 'btn sm', `link-apply-${esc(j.id)}`)}</td></tr>`;
    }).join('')}
    </tbody></table></div>${rows.length > shown.length ? `<div class="more"><button class="btn" data-act="more" data-testid="button-more">Show ${Math.min(50, rows.length - shown.length)} more</button></div>` : ''}`
    : `<div class="panel empty" data-testid="empty-roles"><h3>${f.second ? 'No skipped role needs a second look' : 'No roles match these filters'}</h3><p>${f.second ? `None is still open, first seen in the last ${SECOND_LOOK_DAYS} days and scoring ${STRONG_SCORE}+.` : 'Try a wider window or clear a filter.'}</p><button class="btn" data-act="clear" data-testid="button-clear">Clear filters</button></div>`}
  </section>`;
}

/* The same three fields in the role panel and on the Tracker tab. */
function trackFields(id, e, title) {
  const opts = [['', 'New'], ...STAGES, ['skip', 'Skip']];
  return `<div class="track-fields">
    <label>Stage<select data-stage="${esc(id)}" data-testid="select-stage-${esc(id)}">${opts.map(([v, l]) => `<option value="${v}"${(e.stage || '') === v ? ' selected' : ''}>${l}</option>`).join('')}</select></label>
    <label>Follow up on<input type="date" data-followup="${esc(id)}" data-testid="input-followup-${esc(id)}" value="${esc(e.followup || '')}"></label>
    <label class="wide">Notes<textarea rows="2" data-notes="${esc(id)}" data-testid="input-notes-${esc(id)}" aria-label="Notes for ${esc(title)}">${esc(e.notes || '')}</textarea></label></div>`;
}
function asksPanel(j, L) {
  const r = j.req;
  if (!r || (r.years_min == null && !r.must.length && !r.nice.length)) return '';
  const have = new Set(S.profile?.skills || []);
  const chip = t => `<span class="tag${!have.size ? '' : have.has(t) ? ' good' : ' warn'}">${have.size && have.has(t) ? ico('check') : ''}${esc(t)}</span>`;
  const row = (label, list) => list.length ? `<dt>${label}</dt><dd><div class="tags">${list.map(chip).join('')}</div></dd>` : '';
  return `<div data-testid="panel-asks"><h3 class="h3">What it asks for</h3><dl class="kv" style="margin-top:12px">
    ${r.years_min != null ? `<dt>Experience</dt><dd>${esc(yearsText(r))}${L.fit && L.fit.years ? ` <span class="sub">you have ${esc(S.profile.years)}</span>` : ''}</dd>` : ''}
    ${row('Must have', r.must)}${row('Nice to have', r.nice)}</dl>
    <p class="sub" style="margin-top:8px">Read from the wording of the posting. ${have.size ? 'Amber skills are not in your profile.' : '<a href="#main" data-goto="tracker">Add your profile</a> to see gaps.'}${L.fit && L.fit.pts ? ` Your fit moves this role ${Math.abs(L.fit.pts)} points ${L.fit.pts > 0 ? 'up' : 'down'} the ranking.` : ''}</p></div>`;
}
function openDrawer(id) {
  const j = S.jobs.find(x => x.id === id); if (!j) return;
  const L = live(j), w = S.cfg.scoring.weights, s = j.score, e = j.employer_id && emp(j.employer_id);
  const parts = [['Role fit', s.role, w.role, s.role_class], ['Skills match', s.skills, w.skills, s.title_only ? 'Estimated from title; description not read' : ''], ['Employer', s.employer, w.employer, e ? `${S.cfg.categories[e.category]} · ${S.cfg.tiers[e.tier]}` : 'Outside the target list'], ['Seniority', s.seniority, w.seniority, s.seniority_label], ['Location', s.location, w.location, j.city], ['Freshness', L.fresh, w.freshness, `${fmtAge(L.age, j.precision)}${j.applicants_text ? ', ' + j.applicants_text : ''}`]];
  const kw = [...(j.matched?.core || []), ...(j.matched?.techniques || []), ...(j.matched?.stack || [])];
  const d = $('#drawer');
  d.innerHTML = `<div class="in" data-testid="drawer-role" data-open-id="${esc(j.id)}">
    <div class="dhead">${scoreBox(j, L)}<div><h2>${esc(j.title)}</h2><div class="sub">${esc(j.company)}${j.company_raw ? ` (${esc(j.company_raw)})` : ''} · ${esc(j.location || j.city)}</div></div><button class="btn ghost icon x" data-act="close-drawer" data-testid="button-close-drawer" aria-label="Close">${ico('x')}</button></div>
    <div class="links">${ext(applyUrl(j), 'Apply ' + ico('out'), 'btn primary', 'link-apply-drawer')}${j.sources.map(x => ext(x.url, esc(pname(x.platform)) + ' listing ' + ico('out'), 'btn')).join('')}</div>
    <div><h3 class="h3">Your tracking</h3>${trackFields(j.id, entryFor(j) || {stage: getMark(j)}, j.title)}</div>
    ${L.excluded ? `<div class="note warn">${ico('alert')}<span>Filtered out: ${esc(exLabel(L.excluded))}.</span></div>` : ''}
    <div><h3 class="h3">Score ${L.total} of 100${s.base + L.fresh > s.cap ? ` · capped at ${s.cap}` : ''}</h3>
      <div class="bars" style="margin-top:12px">${parts.map(([n, v, m, note]) => `<span>${n}</span><div><div class="bar"><i style="width:${Math.round(100 * v / m)}%"></i></div>${note ? `<div class="sub" style="font-size:12px;margin-top:2px">${esc(note)}</div>` : ''}</div><span class="nowrap"><b>${v}</b> / ${m}</span>`).join('')}</div></div>
    <div><h3 class="h3">Freshness evidence</h3><dl class="kv" style="margin-top:12px">
      <dt>Status</dt><dd>${freshTag(L)} <span class="sub">${esc(L.fs.why)}</span></dd>
      <dt>Posted</dt><dd>${j.posted_at ? `${esc(fmtIST(j.posted_at))} <span class="sub">(${j.precision === 'alert' ? 'when the alert arrived' : j.precision === 'hour' ? 'to the hour' : j.precision === 'day' ? 'day-level estimate' : 'coarse estimate'}, from ${esc(pname(j.posted_source))}: “${esc(j.posted_text || '')}”)</span>` : 'Unknown'}</dd>
      <dt>First seen</dt><dd>${esc(fmtIST(j.first_seen))} by this scanner${j.in_latest_scan ? '' : ' · not returned by the latest scan'}</dd>
      ${j.cities && j.cities.length > 1 ? `<dt>Locations</dt><dd>${esc(j.cities.join(', '))}</dd>` : ''}
      ${j.reposted ? `<dt>Repost</dt><dd>The listing shows a repost or a newer date than first recorded.${j.original_posted_at ? ` Originally posted ${esc(fmtIST(j.original_posted_at))}.` : ''}</dd>` : j.original_posted_at ? `<dt>Earlier date</dt><dd>Also seen with earlier posting date ${esc(fmtIST(j.original_posted_at))}.</dd>` : ''}
      <dt>Sources</dt><dd>${j.sources.map(x => `${esc(pname(x.platform))} “${esc(x.posted_text || '—')}” <span class="sub">${esc(viaText(x.via))}</span>`).join('<br>')}</dd>
      ${j.seniority_level ? `<dt>LinkedIn level</dt><dd>${esc(j.seniority_level)}${j.employment_type ? ' · ' + esc(j.employment_type) : ''}</dd>` : ''}
    </dl></div>
    ${asksPanel(j, L)}
    ${kw.length ? `<div><h3 class="h3">Matched in the posting</h3><div class="tags" style="margin-top:12px">${kw.map(k => `<span class="tag good">${esc(k)}</span>`).join('')}</div></div>` : ''}
    ${j.excerpt ? `<div><h3 class="h3">Description excerpt</h3><p class="excerpt" style="margin-top:12px">${esc(j.excerpt)}${j.desc_chars > j.excerpt.length ? '…' : ''}</p></div>` : ''}
  </div>`;
  if (!d.open) d.showModal();
  renderSkipBar();
}

/* ---------------------------------------------------------------- employers */
function viewEmployers() {
  const w = S.cfg.scoring.windows, base = shortlistBase().filter(x => !x.L.excluded && x.L.age != null);
  const count = (id, h) => base.filter(x => x.j.employer_id === id && x.L.age <= h).length;
  const ats = S.status.ats || {}, f = S.empF;
  const never = S.status.state === 'never_run';
  const portal = e => {
    if (!e.ats_type) return '<span class="tag" title="No public job feed configured; use the careers link">Manual</span>';
    const a = ats[e.id];
    if (!a) return `<span class="tag">${esc(pname(e.ats_type))} · pending</span>`;
    if (a.state === 'ok') return `<span class="tag good" title="${esc(pname(e.ats_type))} feed answered">${ico('check')}${a.returned} relevant</span>`;
    if (a.state === 'capped') return `<span class="tag warn" title="${esc(a.coverage_limit || 'Partial coverage')}">${ico('alert')}${a.returned ?? 0} (capped)</span>`;
    if (a.state === 'blocked') return `<span class="tag warn" title="${esc(a.error || 'Blocked by bot challenge')}">${ico('alert')}Blocked</span>`;
    if (a.state === 'throttled' || a.state === 'skipped_throttled') return `<span class="tag warn" title="${esc(a.error || 'Rate limited')}">${ico('alert')}Throttled</span>`;
    return `<span class="tag warn" title="${esc(a.error || a.state)}">${ico('alert')}No answer</span>`;
  };
  let body = '';
  for (const [cat, catName] of Object.entries(S.cfg.categories)) {
    if (f.category && f.category !== cat) continue;
    const list = S.cfg.employers.filter(e => e.category === cat && (!f.hiring || count(e.same_as || e.id, w.secondary_hours) > 0));
    if (!list.length) continue;
    body += `<tr class="grouphead"><td colspan="7">${cat} · ${esc(catName)}<span>${list.length} employers</span></td></tr>`;
    body += list.map(e => {
      const id = e.same_as || e.id, a = count(id, w.primary_hours), b = count(id, w.secondary_hours);
      return `<tr data-testid="row-employer-${esc(e.id)}"><td class="muted num">${e.n}</td>
        <td class="role"><div class="t">${esc(e.name)}${e.conditional ? ' <span class="tag" title="Listed in the master prompt as conditional on India presence or hiring">Conditional</span>' : ''}</div><div class="c">${esc(e.focus)}${e.note ? ' · ' + esc(e.note) : ''}</div></td>
        <td><span class="tag" title="${esc(S.cfg.tiers[e.tier])}">${esc(e.tier)}</span></td>
        <td class="num">${never ? '—' : a ? `<b>${a}</b>` : '<span class="muted">0</span>'}</td><td class="num">${never ? '—' : b ? `<b>${b}</b>` : '<span class="muted">0</span>'}</td>
        <td>${e.same_as ? '<span class="muted">See Citi</span>' : portal(e)}</td>
        <td><div class="links">${ext(liUrl(e.linkedin_keywords, 86400, 'India', '4,5', e.linkedin_ids), 'LinkedIn 24h', 'btn sm', `link-li-${esc(e.id)}`)}${e.linkedin_slug ? ext(liCompanyJobs(e.linkedin_slug), 'Company jobs', 'btn sm') : ''}${ext(nkUrl({k: `${e.query} credit risk`}), 'Naukri today', 'btn sm', `link-nk-${esc(e.id)}`)}${ext(e.careers_url, 'Careers', 'btn sm')}</div></td></tr>`;
    }).join('');
  }
  return `<section class="view">
    <div class="head"><h2 class="h2">Target employer universe</h2><span class="sub">${S.cfg.employers.length} entries across ${Object.keys(S.cfg.categories).length} categories</span></div>
    <div class="filters"><div class="chips" role="group" aria-label="Category"><button class="chip" aria-pressed="${!f.category}" data-ecat="">All</button>${Object.keys(S.cfg.categories).map(k => `<button class="chip" aria-pressed="${f.category === k}" data-ecat="${k}" data-testid="filter-ecat-${k}" title="${esc(S.cfg.categories[k])}">${k}</button>`).join('')}</div>
      <label class="check"><input type="checkbox" data-et="hiring" data-testid="toggle-hiring"${f.hiring ? ' checked' : ''}>With roles in ${w.secondary_hours}h</label></div>
    <div class="tablewrap"><table data-testid="table-employers"><thead><tr><th class="num">#</th><th>Employer</th><th>Tier</th><th class="num">${w.primary_hours}h</th><th class="num">${w.secondary_hours}h</th><th>Career portal</th><th>Open a fresh search</th></tr></thead><tbody>${body || '<tr><td colspan="7" class="empty">No employers match.</td></tr>'}</tbody></table></div>
  </section>`;
}

/* Naukri is read only through its alert emails, so a quiet week usually means the alerts are missing. */
function naukriHealth() {
  const al = S.status.sources?.alerts || {}, nk = S.cfg.search.naukri, n = al.naukri_7d ?? al.naukri;
  if (n == null || !nk.alerts_wanted || n >= nk.alerts_min_per_week) return null;
  const since = al.naukri_since && Date.now() - Date.parse(al.naukri_since) < 7 * 864e5;
  return {n, period: al.naukri_7d == null ? 'in the last scan' : since ? `since ${fmtIST(al.naukri_since)}, when counting began` : 'in the last 7 days'};
}
const naukriNote = () => {
  const h = naukriHealth();
  return !h ? '' : `<div class="note warn" data-testid="note-naukri-health">${ico('alert')}<span><b>Naukri alert emails brought ${h.n} role${h.n === 1 ? '' : 's'} ${esc(h.period)}.</b> Fewer than ${S.cfg.search.naukri.alerts_min_per_week} a week usually means alerts are missing. On Naukri, create a daily job alert for each of these: ${S.cfg.search.naukri.alerts_wanted.map(k => ext(nkUrl({k}), esc(k))).join(', ')}.</span></div>`;
};

/* ---------------------------------------------------------------- launcher */
function viewLauncher() {
  const se = S.cfg.search, qs = S.status.queries || [];
  const res = id => { const hit = qs.filter(q => q.id === id || q.id.startsWith(id)); if (!hit.length) return '<span class="muted">—</span>'; const n = Math.max(...hit.map(q => q.returned || 0)); const bad = hit.some(q => q.state !== 'ok'); return bad ? `<span class="tag warn">${ico('alert')}Gap</span>` : `${n}${hit.some(q => q.capped) ? '+' : ''}`; };
  const nk = S.status.sources?.naukri, al = S.status.sources?.alerts || {}, viaMail = al.state === 'ok';
  const due = p => { const last = S.checks[p.id]; if (!last) return '<span class="tag warn">Due</span>'; const days = (Date.now() - Date.parse(last)) / 864e5; return days >= p.cadence_days ? `<span class="tag warn">Due · last ${esc(rel(last))}</span>` : `<span class="tag good">${ico('check')}Checked ${esc(rel(last))}</span>`; };
  return `<section class="view">
    <div class="head"><h2 class="h2">LinkedIn skill searches</h2><span class="sub">Run automatically each scan, the longest-waiting first</span></div>
    <div class="tablewrap"><table data-testid="table-skill-queries"><thead><tr><th>ID</th><th>Search</th><th>Query</th><th class="num">Last scan</th><th>Open on LinkedIn</th></tr></thead><tbody>
      ${se.linkedin.skill_queries.map(q => `<tr><td class="muted">${q.id}</td><td><b>${esc(q.label)}</b><div class="sub">${esc(q.set)}${q.locations ? ' · ' + q.locations.map(l => esc(l.split(',')[0])).join(', ') : ''}</div></td><td class="mono">${esc(q.keywords)}</td><td class="num">${res(q.id)}</td>
        <td><div class="links">${(q.locations || ['India']).map(l => ext(liUrl(q.keywords, 86400, l), q.locations ? esc(l.split(',')[0]) + ' 24h' : 'Past 24h', 'btn sm', `link-skill-${q.id}`)).join('')}${ext(liUrl(q.keywords, 108000, 'India', ''), '30h, all levels', 'btn sm')}</div></td></tr>`).join('')}
    </tbody></table></div>
    <div class="head"><h2 class="h2">Naukri.com searches</h2><span class="sub">Posted today · opens in a new tab</span></div>
    <div class="note${viaMail || nk?.state === 'ok' ? '' : ' warn'}" data-testid="note-naukri">${ico(viaMail || nk?.state === 'ok' ? 'info' : 'alert')}<span>${nk?.state === 'ok' ? `Naukri answered the last scan with ${nk.returned} listings.` : `Naukri asks automated clients for an interactive check, so its search is not read. ${viaMail ? `Its job alert emails brought ${al.naukri} role${al.naukri === 1 ? '' : 's'} into the last scan.` : al.state === 'stale' ? `Its job alert emails were last read ${esc(rel(al.updated))}, so that script has stopped.` : 'Connect your job alert emails to bring its roles in automatically.'} ${viaMail ? '' : ext(`${GH}#job-alert-emails`, 'How to set it up')} These links open each search with the freshness filter applied.`}</span></div>
    ${naukriNote()}
    <div class="tablewrap"><table data-testid="table-naukri"><thead><tr><th>Search</th><th>Keywords</th><th>Open</th></tr></thead><tbody>
      ${se.naukri.skill_searches.map((q, i) => `<tr><td><b>${esc(q.label)}</b></td><td class="mono">${esc(q.k)}${q.l ? ' · ' + esc(q.l) : ''}${q.experience != null ? ` · ${q.experience}+ yrs` : ''}</td><td>${ext(nkUrl(q), 'Posted today', 'btn sm', `link-naukri-${i}`)}</td></tr>`).join('')}
    </tbody></table></div>
    <div class="head"><h2 class="h2">Weekly and monthly platforms</h2><span class="sub">Manual checks${store.persistent ? '' : ' · tracking resets when this page closes'}</span></div>
    <div class="tablewrap"><table data-testid="table-manual"><thead><tr><th>Platform</th><th>Cadence</th><th>Search</th><th>Status</th><th>Open</th></tr></thead><tbody>
      ${se.manual_platforms.map(p => `<tr><td><b>${esc(p.name)}</b><div class="sub">${esc(p.why)}</div></td><td class="nowrap">${esc(p.cadence)}</td><td class="sub">${esc(p.params)}</td><td>${due(p)}</td>
        <td><div class="links">${p.links.map(l => ext(l.url, esc(l.label), 'btn sm')).join('')}<button class="btn sm" data-check="${esc(p.id)}" data-testid="button-check-${esc(p.id)}">Mark checked</button></div></td></tr>`).join('')}
    </tbody></table></div>
  </section>`;
}

/* ---------------------------------------------------------------- tracker tab */
function viewTracker() {
  const rank = e => isDue(e) ? 0 : isOpen(e) ? 1 : 2;
  const list = tracked().sort(([, a], [, b]) => rank(a) - rank(b) || (a.followup || '9999').localeCompare(b.followup || '9999') || (b.t || '').localeCompare(a.t || ''));
  const count = Object.fromEntries(STAGES.map(([v]) => [v, list.filter(([, e]) => e.stage === v).length]));
  const label = Object.fromEntries(STAGES);
  const skips = skipCounts(), skipTotal = Object.keys(skips).length;
  const p = S.profile || {}, have = new Set(p.skills || []);
  const card = ([id, e]) => {
    const j = S.jobs.find(x => x.id === id || (x.alt_ids || []).includes(id));
    const state = `<span class="tag warn" data-due style="${isDue(e) ? '' : 'display:none'}">Follow-up due</span>`;
    return `<li class="track" data-testid="track-${esc(id)}"><div>
      ${j ? `<button class="t" data-open="${esc(j.id)}">${esc(e.title)}</button>` : `<span class="t">${ext(e.url, esc(e.title)) || esc(e.title)}</span>`}
      <div class="sub"><b>${esc(e.company)}</b>${e.city ? ' · ' + esc(e.city) : ''}${e.applied ? ` · applied ${esc(fmtIST(e.applied))}` : ''}</div>
      <div class="tags" style="margin-top:6px">${state}${!j ? '<span class="tag">No longer listed</span>' : j.closed ? '<span class="tag">Closed</span>' : ''}</div></div>
      ${trackFields(id, e, e.title)}</li>`;
  };
  return `<section class="view">
    <div class="head"><h2 class="h2">Tracker</h2><span class="sub${S.syncError ? ' bad' : ''}" id="sync-state" data-testid="sync-state">${esc(syncText())}</span></div>
    ${list.length ? `<p class="sub">${STAGES.filter(([v]) => count[v]).map(([v]) => `${count[v]} ${label[v].toLowerCase()}`).join(' · ')}</p><ol class="tracks">${list.map(card).join('')}</ol>`
      : `<div class="panel empty" data-testid="empty-tracker"><h3>Nothing tracked yet</h3><p>Mark a role Saved or Applied, or add a note to it, and it appears here.</p></div>`}
    <div class="panel pad" data-testid="panel-skip-reasons"><h3 class="h3">Skips in the last ${REASON_DAYS} days</h3>${skipTotal ? `<div class="tags" style="margin-top:12px">${[...SKIP_REASONS, ['', 'No reason given']].filter(([k]) => skips[k]).sort(([a], [b]) => skips[b] - skips[a]).map(([k, l]) => `<span class="tag" data-testid="skips-${k || 'none'}">${l} <b>${skips[k]}</b></span>`).join('')}</div>` : '<p class="sub" style="margin-top:8px">None recorded yet. After you skip a role you can tap a reason, and the totals appear here.</p>'}</div>
    <details class="fold" data-testid="fold-profile"${hasProfile() ? '' : ' open'}><summary>Your profile <span>${hasProfile() ? `${p.years ? p.years + ' years, ' : ''}${have.size} skills` : 'not set: roles are ranked by score only'}</span></summary><div class="fold-in">
      <p class="sub">Used to show gaps and adjust the ranking on this page. It never hides a role, and it is kept only in this browser${S.sync ? ' and your private repository' : ''}.</p>
      <label class="field">Years of relevant experience<input type="number" id="pf-years" min="0" max="45" step="1" value="${esc(p.years || '')}" data-testid="input-years"></label>
      <label class="field">Paste your résumé to tick the skills it mentions. The text itself is not saved.<textarea id="pf-text" rows="4" data-testid="input-resume"></textarea></label>
      <div class="row"><button class="btn sm" data-act="scan-resume" data-testid="button-scan-resume">Tick skills from this text</button></div>
      <fieldset class="skills"><legend>Skills you have</legend>${Object.keys(skillTerms()).map(t => `<label class="check"><input type="checkbox" data-skill="${esc(t)}"${have.has(t) ? ' checked' : ''}>${esc(t)}</label>`).join('')}</fieldset>
      <div class="row"><button class="btn primary" data-act="save-profile" data-testid="button-save-profile">Save profile</button>${hasProfile() ? '<button class="btn" data-act="clear-profile">Remove profile</button>' : ''}</div></div></details>
    <details class="fold" data-testid="fold-sync"${S.syncError ? ' open' : ''}><summary>Sync between devices <span>${S.sync ? esc(S.sync.repo) : 'off'}</span></summary><div class="fold-in">
      ${S.sync ? `<p class="sub">Marks, stages, follow-ups, notes, skip reasons and your profile are kept in ${esc(SYNC_FILE)} in ${esc(S.sync.repo)}. When two devices change the same role, the later change is kept.</p>
        <div class="row"><button class="btn" data-act="sync-now" data-testid="button-sync-now">Sync now</button><button class="btn" data-act="sync-off" data-testid="button-sync-off">Disconnect this browser</button></div>`
      : `<ol class="sub"><li>${ext('https://github.com/new?name=job-tracker&visibility=private', 'Create a private repository')}, for example job-tracker.</li><li>${ext('https://github.com/settings/personal-access-tokens/new', 'Create a fine-grained token')} limited to that repository, with Contents: Read and write.</li><li>Enter both here, then repeat this step on your other device.</li></ol>
        <label class="field">Private repository<input type="text" id="sy-repo" placeholder="${esc(meta('crjs-owner') || 'owner')}/job-tracker" autocomplete="off" autocapitalize="none" spellcheck="false" data-testid="input-sync-repo"></label>
        <label class="field">Token<input type="password" id="sy-token" placeholder="github_pat_…" autocomplete="off" data-testid="input-sync-token"></label>
        <p class="sub">The token is stored in this browser only. A public repository is refused.</p>
        <div class="row"><button class="btn primary" data-act="sync-on" data-testid="button-sync-on">Connect</button></div>`}</div></details>
  </section>`;
}

/* ---------------------------------------------------------------- coverage */
const stateTag = s => { const good = s === 'ok', warn = ['partial', 'manual', 'running', 'budget_exhausted', 'skipped_budget'].includes(s); return `<span class="tag ${good ? 'good' : warn ? 'warn' : 'bad'}">${ico(good ? 'check' : 'alert')}${esc(String(s).replace(/_/g, ' '))}</span>`; };
const OVERDUE_HOURS = 48;
function viewCoverage() {
  const st = S.status;
  if (st.state === 'never_run') return `<section class="view"><div class="panel empty"><h3>No scan has run yet</h3><p>Coverage appears after the first scan.</p></div></section>`;
  const li = st.sources?.linkedin || {}, at = st.sources?.ats || {}, al = st.sources?.alerts || {}, d = li.details || {}, fn = st.funnel || {};
  const phaseDetail = p => { const skip = new Set(['id', 'name', 'state', 'started', 'seconds']); return Object.entries(p).filter(([k]) => !skip.has(k)).map(([k, v]) => `${k.replace(/_/g, ' ')}: ${typeof v === 'object' ? Object.entries(v).map(([a, b]) => `${a} ${b}`).join(', ') : v}`).join(' · '); };
  const qs = st.queries || [];
  const lastOk = q => (st.li_ok || {})[q.employer_id || q.id];
  const overdue = q => !!st.li_ok && !(Date.now() - Date.parse(lastOk(q)) <= OVERDUE_HOURS * HOUR);
  const lastOkCell = q => !st.li_ok ? '—' : !overdue(q) ? esc(rel(lastOk(q))) : `<span class="tag warn" data-testid="overdue-${esc(q.id)}" title="No success in the last ${OVERDUE_HOURS} hours. It runs near the front of the next scan.">${ico('alert')}${lastOk(q) ? esc(rel(lastOk(q))) : 'None yet'}</span>`;
  const overdueN = l => { const n = l.filter(overdue).length; return n ? `, ${n} without a success in ${OVERDUE_HOURS}h` : ''; };
  const qTable = list => `<div class="tablewrap"><table><thead><tr><th>ID</th><th>Query</th><th>Window</th><th>State</th><th>Last success</th><th class="num">Returned</th><th class="num">Pages</th></tr></thead><tbody>${list.map(q => `<tr><td class="muted">${esc(q.id)}</td><td><b>${esc(q.label)}</b>${q.mode === 'keyword' ? ' <span class="tag warn" title="LinkedIn did not return a company id, so the employer name is matched as a keyword and other employers can appear">Keyword match</span>' : ''}<div class="mono">${q.company_names ? 'company: ' + esc(q.company_names.join(', ')) + ' · ' : ''}${esc(q.keywords)} · ${esc(q.location)}</div></td><td>${q.window_hours}h</td><td>${stateTag(q.state)}</td><td class="nowrap">${lastOkCell(q)}</td><td class="num">${q.returned ?? 0}${q.capped ? '+' : ''}</td><td class="num">${q.pages ?? 0}</td></tr>`).join('')}</tbody></table></div>`;
  const cq = qs.filter(q => q.kind === 'company'), sq = qs.filter(q => q.kind === 'skill');
  const gaps = l => l.filter(q => q.state !== 'ok').length;
  const capN = l => l.filter(q => q.capped).length;
  const hist = (st.history || []).slice(-14).reverse();
  return `<section class="view">
    <div class="head"><h2 class="h2">Last scan</h2><span class="sub">${esc(fmtIST(st.started))} · ${Math.round((st.duration_seconds || 0) / 60)} min · trigger: ${esc(st.trigger || '—')}${st.run_url ? ' · ' + ext(st.run_url, 'run log') : ''}</span></div>
    <div class="kpis">
      <div class="kpi"><div class="v">${li.ok ?? 0}/${li.queries ?? 0}</div><div class="l">LinkedIn queries</div><div class="d">${li.throttle_events || 0} rate-limit event${li.throttle_events === 1 ? '' : 's'}${li.stopped_on_429 ? `, ${li.stopped_on_429} stopped on 429` : ''}${li.aborted ? ', stopped early' : ''}</div></div>
      <div class="kpi"><div class="v">${d.read ?? 0}</div><div class="l">Descriptions read</div><div class="d">${d.unread ?? 0} promising roles unread${at.details?.read ? ` · ${at.details.read} ATS` : ''}</div></div>
      <div class="kpi"><div class="v">${at.ok ?? 0}/${at.configured ?? 0}</div><div class="l">Career portals</div><div class="d">Public job feeds answering</div></div>
      <div class="kpi"><div class="v">${al.state === 'ok' ? al.returned : al.state === 'stale' ? 'Stopped' : al.state === 'unreadable' ? 'Error' : 'Off'}</div><div class="l">Job alert emails</div><div class="d">${al.state === 'ok' ? `${al.by_platform ? Object.entries(al.by_platform).map(([k, v]) => `${v} ${pname(k)}`).join(', ') : `${al.naukri} Naukri, ${al.linkedin} LinkedIn`}${al.unparsed ? `, ${al.unparsed} not understood` : ''}` : al.state === 'stale' ? `Last read ${esc(rel(al.updated))}` : ext(`${GH}#job-alert-emails`, 'Set up to cover Naukri')}</div></div>
      <div class="kpi"><div class="v">${fn.observations ?? 0}</div><div class="l">Listings seen</div><div class="d">Before deduplication</div></div>
      <div class="kpi"><div class="v">${fn.qualified_primary ?? 0}</div><div class="l">Cleared threshold, ${S.cfg.scoring.windows.primary_hours}h</div><div class="d">${fn.qualified_secondary ?? 0} within ${S.cfg.scoring.windows.secondary_hours}h</div></div>
    </div>
    <div class="note">${ico('info')}<span>${esc(st.coverage_note || '')}${li.no_company_id ? ` ${li.no_company_id} employers have no LinkedIn company id yet, so they are covered by the skill searches and their career portal until the scanner looks the id up.` : ''}</span></div>
    ${naukriNote()}
    <div class="grid2">
      <div class="panel pad"><h3 class="h3">Phases</h3>${(st.phases || []).map(p => `<div class="phase"><span class="n">${esc(p.id)}</span><div><b>${esc(p.name)}</b><div class="d">${esc(phaseDetail(p))}</div></div><div class="nowrap">${stateTag(p.state)} <span class="muted">${p.seconds != null ? Math.round(p.seconds) + 's' : ''}</span></div></div>`).join('')}</div>
      <div class="panel pad"><h3 class="h3">Run history</h3>${hist.length ? `<div class="scrollx"><table style="margin-top:8px"><thead><tr><th>Scan</th><th class="num">${S.cfg.scoring.windows.primary_hours}h</th><th class="num">${S.cfg.scoring.windows.secondary_hours}h</th><th class="num">LinkedIn</th><th class="num">Portals</th><th class="num">Min</th></tr></thead><tbody>${hist.map(h => `<tr><td>${esc(fmtIST(h.started))}<div class="sub">${esc(h.trigger)}</div></td><td class="num">${h.qualified_primary}</td><td class="num">${h.qualified_secondary}</td><td class="num">${h.linkedin_ok}/${h.linkedin_queries}</td><td class="num">${h.ats_ok}</td><td class="num">${Math.round(h.duration_seconds / 60)}</td></tr>`).join('')}</tbody></table></div>` : '<p class="sub">No history yet.</p>'}</div>
    </div>
    <details class="fold" data-testid="fold-company-queries"><summary>LinkedIn company queries <span>${cq.length} run, ${gaps(cq)} with gaps${overdueN(cq)}${capN(cq) ? `, ${capN(cq)} reached the page limit` : ''}</span></summary>${qTable(cq)}</details>
    <details class="fold" data-testid="fold-skill-queries"><summary>LinkedIn skill queries <span>${sq.length} run, ${gaps(sq)} with gaps${overdueN(sq)}${capN(sq) ? `, ${capN(sq)} reached the page limit` : ''}</span></summary>${qTable(sq)}</details>
    <details class="fold" data-testid="fold-portals"><summary>Career portal feeds <span>${at.ok ?? 0} of ${at.configured ?? 0} scanned without reported gaps</span></summary><div class="tablewrap"><table><thead><tr><th>Employer</th><th>System</th><th>State</th><th class="num">Relevant India roles read</th><th>Detail</th></tr></thead><tbody>${Object.entries(st.ats || {}).map(([id, a]) => `<tr><td><b>${esc(a.name || emp(id)?.name || id)}</b></td><td>${esc(pname(a.type))}</td><td>${stateTag(a.state)}</td><td class="num">${a.listings_read === false ? '—' : a.returned ?? '—'}</td><td class="sub">${esc([a.error, a.coverage_limit, a.india_observed != null ? `${a.india_observed} India locations observed in index` : '', a.qualified_primary != null ? `${a.qualified_primary} passed in ${S.cfg.scoring.windows.primary_hours}h` : ''].filter(Boolean).join(' · '))}</td></tr>`).join('')}</tbody></table></div></details>
  </section>`;
}

/* ---------------------------------------------------------------- logic */
function viewLogic() {
  const sc = S.cfg.scoring, w = sc.weights, win = sc.windows, se = S.cfg.search;
  const pat = p => esc(p.replace(/\\b/g, '').replace(/\\/g, '').replace(/ \?/g, ' '));
  const roleRows = ['core', 'strong', 'adjacent', 'weak'].map(k => { const r = sc.role[k]; return `<tr><td><b>${esc(r.label)}</b></td><td class="num">${r.points}${r.boost_points ? ` → ${r.boost_points}` : ''}</td><td class="num">${r.boost_cap ? `${r.cap} → ${r.boost_cap}` : r.cap}</td><td class="sub">${r.patterns.slice(0, 14).map(pat).join(', ')}${r.patterns.length > 14 ? `, +${r.patterns.length - 14} more` : ''}</td></tr>`; }).join('');
  const skillRows = Object.entries(sc.skills).filter(([, g]) => g && g.terms).map(([k, g]) => `<tr><td><b>${esc(k[0].toUpperCase() + k.slice(1))}</b></td><td class="num">${g.each}</td><td class="num">${g.cap}</td><td class="sub">${Object.keys(g.terms).map(esc).join(', ')}</td></tr>`).join('');
  const senRows = sc.seniority.levels.map(l => `<tr><td><b>${esc(l.label)}</b></td><td class="num">${l.points}${l.tier1_points ? ` (${l.tier1_points} at tier-1 banks)` : ''}${l.top_tier_points ? ` (${l.top_tier_points} at GS, JPM, MS, MBB)` : ''}</td><td class="num">${l.cap}${l.tier1_cap ? ` (${l.tier1_cap})` : ''}</td><td class="sub">${l.junior ? 'Filtered out below the top-tier firms' : ''}</td></tr>`).join('');
  const tierPts = Object.entries(sc.employer.tier_points).map(([t, p]) => `<tr><td><b>${t}</b></td><td>${esc(S.cfg.tiers[t])}</td><td class="num">${p}</td></tr>`).join('');
  return `<section class="view"><div class="grid2">
  <div class="doc">
    <h2 class="h2">How the search runs</h2>
    <p>Automatic scan: <b>${esc(se.schedule.label)}</b> on GitHub Actions. Each successful scan publishes updated results. Use Refresh to request an additional scan.</p>
    <ol>
      <li><b>LinkedIn skill searches.</b> ${se.linkedin.skill_queries.length} searches, the one that has waited longest since its last success first, up to ${se.linkedin.max_pages_skill} pages each and fewer for the narrower ones. They run first because LinkedIn may stop answering part-way through a scan.</li>
      <li><b>Descriptions.</b> The most promising unread roles get their description, applicant count and apply link read before anything else is searched.</li>
      <li><b>LinkedIn company scans.</b> One search per employer, restricted with LinkedIn’s company filter, for any of ${se.linkedin.company_terms.map(t => `“${esc(t)}”`).join(', ')}, up to ${se.linkedin.max_pages_company} pages. The employer waiting longest goes first. An employer whose company id is not known yet is listed as a gap, not searched by name.</li>
      <li><b>Job alert emails.</b> Roles from your own LinkedIn and Naukri alerts, when connected. Naukri’s search itself needs an interactive check, so it also opens from the Search launcher.</li>
      <li><b>Career portals.</b> Public job feeds on Workday, Oracle, Eightfold, Phenom, Radancy, Avature, SuccessFactors, Greenhouse, Lever, SmartRecruiters, Ashby and direct employer feeds for employers that expose one, searched for credit risk terms such as ${se.ats.search_terms.map(t => `“${esc(t)}”`).join(', ')}. Portals that answer and take a search term are then asked for ${se.ats.extra_terms_per_scan || 0} more, in turn: ${(se.ats.extra_terms || []).map(t => `“${esc(t)}”`).join(', ')}. Workday is left out of that, because it refuses most requests.</li>
      <li><b>Matching.</b> Listings merge on employer, normalised title and city. A new requisition on the same portal, posted more than 72 hours from the earlier one, is a separate vacancy with its own adverts and posting date. LinkedIn is the source of truth for posting time.</li>
      <li><b>Scoring and digest.</b> Every role is scored, the top 10 are written to a digest and the dashboard is republished.</li>
    </ol>
    <h3>Time windows</h3>
    <ul>
      <li><b>Each search looks back ${win.primary_hours} hours,</b> or further, up to ${win.secondary_hours}, when it did not complete last time. Nothing is searched twice in a scan.</li>
      <li><b>This page opens on ${win.primary_hours} hours,</b> or on ${win.secondary_hours} when fewer than ${win.secondary_trigger_below} roles cleared the threshold in ${win.primary_hours}.</li>
      <li><b>Verified fresh</b> means inside ${win.primary_hours}h and either found on two or more platforms, or a single-platform timestamp under ${win.verified_single_platform_hours}h.</li>
      <li><b>Portal dates are not trusted alone.</b> A role seen only on an employer portal is marked “Portal date · verify”.</li>
      <li><b>A role known only from an alert email</b> shows when the alert arrived, because the email gives no posting time.</li>
      <li>LinkedIn shows “1 day ago” for anything from 24 to 48 hours. A listing returned by the ${win.primary_hours}h filter is placed between 24h and ${win.primary_hours}h.</li>
      <li>Freshness is recalculated in your browser each time the page opens, so scores drift down as a listing ages. Roles stay for ${win.retain_days} days after they were last seen.</li>
    </ul>
    <h3>What gets filtered out</h3>
    <ul>${sc.exclusions.map(x => `<li><b>${esc(x.label)}.</b>${x.kept_when ? ' ' + esc(x.kept_when) : ''}</li>`).join('')}</ul>
    <h3>Refresh</h3>
    <ul><li>The schedule and the Refresh button start the same GitHub Actions workflow. Nothing runs on a paid service.</li><li>GitHub may start scheduled runs late at busy times.</li></ul>
    <h3>Tracking and fit</h3>
    <ul><li>Marks, stages, notes, skip reasons and your profile stay in this browser, or in your own private repository if you connect one on the Tracker tab. They are never written to the public repository.</li>
      <li>Skip and Applied follow a role through reposts and new links. A mark matched only by employer and title stops counting for roles first posted more than ${REPOST_DAYS} days after you made it, and never covers a new requisition.</li>
      <li><b>Second look</b> on the Shortlist brings back skipped roles that are still open, were first seen in the last ${SECOND_LOOK_DAYS} days and score ${STRONG_SCORE}+ today.</li>
      <li>After a skip you can tap a reason. “Already applied” saves the role as Applied without a date, so it does not count as an application made today. The Tracker tab shows ${REASON_DAYS}-day totals.</li>
      <li><b>Applied today</b> counts the roles you marked Applied since midnight IST, towards ${DAILY_TARGET}. The list below it holds up to ${DAILY_TARGET} unmarked roles in India scoring ${STRONG_SCORE}+, without reposts, ordered by score and fit. It stays short when fewer qualify.</li>
      <li>Years and skills are read from the wording of each description. With a profile, the top 10 and the score sort move a role up or down by up to 5 points for skills, and down by up to 10 for experience. The score and tier shown do not change.</li></ul>
    <h3>Limits</h3>
    <ul><li>Sources are read logged-out. LinkedIn may rate limit; missing queries show as gaps under Coverage.</li><li>Scores are rule-based points, not a résumé match. Read the posting before applying.</li><li>${esc(sc.note)}</li></ul>
  </div>
  <div class="doc" style="max-width:none">
    <h2 class="h2">Scoring</h2>
    <div class="formula" data-testid="text-formula">FINAL_SCORE = min( cap,
    role fit        (0–${w.role})
  + skills match    (0–${w.skills})
  + employer tier   (0–${w.employer})
  + seniority       (0–${w.seniority})
  + location        (0–${w.location})
  + freshness       (0–${w.freshness}) )</div>
    <div class="tablewrap"><table><thead><tr><th>Band</th><th>Score</th><th>Meaning</th></tr></thead><tbody>${sc.bands.map(b => `<tr><td><span class="score ${bandCls(b.label)}" style="width:auto;height:auto;padding:4px 8px;display:inline-block">${esc(b.label)}</span></td><td>${esc(b.range)}</td><td>${esc(b.meaning)}</td></tr>`).join('')}<tr><td class="muted">Below</td><td>Under ${sc.threshold}</td><td>Filtered out</td></tr></tbody></table></div>
    <h3>Role fit, from the title</h3>
    <div class="tablewrap"><table><thead><tr><th>Class</th><th class="num">Points</th><th class="num">Cap</th><th>Matches</th></tr></thead><tbody>${roleRows}</tbody></table></div>
    <p>An adjacent title rises to ${sc.role.adjacent.boost_points} points when the description names ${sc.role.adjacent.boost_core_hits} or more core credit-risk terms. A bare grade title such as “Manager” or “Assistant Vice President” from a target employer’s credit-risk search scores ${sc.role.generic.points} when its description names “credit risk” and at least ${sc.role.generic.min_core_hits} core terms.</p>
    <h3>Skills match, from the description</h3>
    <div class="tablewrap"><table><thead><tr><th>Group</th><th class="num">Each</th><th class="num">Max</th><th>Terms</th></tr></thead><tbody>${skillRows}</tbody></table></div>
    <p>When a description has not been read, skills are estimated at ${Math.round(sc.skills.title_only_scale * 100)}% of the role-fit share and the role is tagged “Title only”.</p>
    <h3>Seniority</h3>
    <div class="tablewrap"><table><thead><tr><th>Grade</th><th class="num">Points</th><th class="num">Cap</th><th></th></tr></thead><tbody>${senRows}</tbody></table></div>
    <p>The cap keeps grades in the bands the master prompt assigns them: only VP, AVP and Director titles can reach Tier 1.</p>
    <h3>Employer</h3>
    <div class="tablewrap"><table><thead><tr><th>Tier</th><th>Group</th><th class="num">Points</th></tr></thead><tbody>${tierPts}<tr><td class="muted">—</td><td>Other financial-sector employer</td><td class="num">${sc.employer.non_target_financial}</td></tr><tr><td class="muted">—</td><td>Any other employer</td><td class="num">${sc.employer.non_target_other}</td></tr></tbody></table></div>
    <h3>Location and freshness</h3>
    <div class="tablewrap"><table><thead><tr><th>Rule</th><th class="num">Points</th></tr></thead><tbody>
      <tr><td>${Object.keys(sc.location.primary.cities).map(esc).join(', ')}</td><td class="num">${sc.location.primary.points}</td></tr>
      <tr><td>${Object.keys(sc.location.secondary.cities).map(esc).join(', ')}</td><td class="num">${sc.location.secondary.points}</td></tr>
      <tr><td>Remote or hybrid in India</td><td class="num">${sc.location.remote.points}</td></tr><tr><td>Elsewhere in India</td><td class="num">${sc.location.other_india.points}</td></tr>
      ${sc.freshness.age_points.map(a => `<tr><td>Posted within ${a.max_hours >= 168 ? '7 days' : a.max_hours + 'h'}</td><td class="num">${a.points}</td></tr>`).join('')}
      ${sc.freshness.applicant_points.map(a => `<tr><td>Up to ${a.max} applicants</td><td class="num">+${a.points}</td></tr>`).join('')}
    </tbody></table></div>
  </div></div></section>`;
}

/* ---------------------------------------------------------------- refresh */
function issueUrl() { return `${GH}/issues/new?` + new URLSearchParams({title: '[SCAN] Refresh requested from dashboard', body: 'Opened from the dashboard Refresh button. Submitting this issue starts a scan; the workflow closes it when the scan ends.'}).toString(); }
function openRefresh() {
  const running = S.run && S.run.status !== 'completed', token = store.get('token', '');
  const m = $('#modal');
  m.innerHTML = `<div class="in" data-testid="modal-refresh">
    <div class="dhead"><div><h2 class="h2">Refresh the scan</h2><p class="sub">A sharded scan takes about 20 to 30 minutes on GitHub Actions. This page updates itself when it finishes.</p></div><button class="btn ghost icon x" data-act="close-modal" data-testid="button-close-modal" aria-label="Close">${ico('x')}</button></div>
    ${running ? `<div class="note">${ico('info')}<span>A scan is already running. ${ext(S.run.html_url, 'Watch it on GitHub')}</span></div>` : ''}
    <div class="steps">
      ${token ? `<div class="step"><h3>Start now</h3><p>Uses the access token saved in this browser.</p><div class="row"><button class="btn primary" data-act="dispatch" data-testid="button-dispatch"${running ? ' disabled' : ''}>${ico('refresh')} Start scan</button><button class="btn" data-act="forget-token" data-testid="button-forget-token">Forget token</button></div></div>` : ''}
      <div class="step"><h3>${token ? 'Or start on GitHub' : 'Start on GitHub'}</h3><p>Opens a pre-filled scan request. Press “Create” on GitHub and the scan starts. Only the repository owner can trigger it.</p><div class="row">${ext(issueUrl(), 'Open scan request ' + ico('out'), 'btn' + (token ? '' : ' primary'), 'link-issue')}${ext(`${GH}/actions/workflows/${WORKFLOW}`, 'Run workflow page ' + ico('out'), 'btn', 'link-workflow')}</div></div>
      ${token ? '' : `<div class="step"><h3>One-click refresh</h3><p>Paste a fine-grained GitHub token limited to this repository with Actions read and write. It is stored only in this browser${store.persistent ? '' : ' tab'}.</p><div class="row"><label class="sr" for="tok">GitHub token</label><input type="password" id="tok" data-testid="input-token" placeholder="github_pat_…" autocomplete="off"><button class="btn" data-act="save-token" data-testid="button-save-token">Save and start</button></div><p>${ext('https://github.com/settings/personal-access-tokens/new', 'Create a token')}</p></div>`}
      <div class="step"><h3>Reload results</h3><p>Fetch the latest published data without starting a scan.</p><div class="row"><button class="btn" data-act="reload" data-testid="button-reload">Reload data</button></div></div>
    </div></div>`;
  if (!m.open) m.showModal();
}
async function dispatch(token) {
  try {
    const r = await fetch(`${API}/actions/workflows/${WORKFLOW}/dispatches`, {method: 'POST', headers: {Accept: 'application/vnd.github+json', Authorization: `Bearer ${token}`, 'Content-Type': 'application/json'}, body: JSON.stringify({ref: 'main'})});
    if (r.status === 204) { $('#modal').close(); toast('Scan started. This page updates when it finishes.'); S.run = {status: 'queued', created_at: new Date().toISOString(), html_url: `${GH}/actions/workflows/${WORKFLOW}`}; renderScanState(); clearTimeout(S._poll); S._poll = setTimeout(checkRun, 20000); return true; }
    toast(r.status === 401 || r.status === 403 ? 'GitHub rejected the token. Check its repository and Actions permission.' : `GitHub answered ${r.status}. Use the scan request link instead.`);
  } catch (e) { toast('Could not reach GitHub. Use the scan request link instead.'); }
  return false;
}
function toast(msg) { const t = $('#toast'); t.textContent = msg; t.classList.add('on'); clearTimeout(S._toast); S._toast = setTimeout(() => t.classList.remove('on'), 4500); }
function csv() {
  const rows = filtered(), q = v => `"${String(v ?? '').replace(/"/g, '""')}"`;
  const head = ['Score', 'Tier', 'Title', 'Company', 'Category', 'City', 'Posted (IST)', 'Age hours', 'Freshness', 'Applicants', 'Platforms', 'Apply URL', 'Filtered out', 'Experience asked', 'Must-have skills', 'Skill gaps', 'Stage'];
  const lines = [head.join(',')].concat(rows.map(({j, L}) => [L.total, L.band || '', j.title, j.company, j.tier || '', j.city, j.posted_at ? fmtIST(j.posted_at) : '', L.age == null ? '' : L.age.toFixed(1), L.fs.label, j.applicants_text || '', j.platforms.join(' '), applyUrl(j), L.excluded ? exLabel(L.excluded) : '', yearsText(j.req), (j.req?.must || []).join('; '), (L.fit?.gaps || []).join('; '), entryFor(j)?.stage || getMark(j)].map(q).join(',')));
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(['\ufeff' + lines.join('\r\n')], {type: 'text/csv'}));
  a.download = `credit-risk-roles-${new Date().toISOString().slice(0, 10)}.csv`;
  document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/* ---------------------------------------------------------------- render + events */
function render(keepFocus) {
  const main = $('#main');
  renderScanState(); renderTabs();
  if (!S.loaded) { main.innerHTML = `<section class="view"><div class="kpis">${'<div class="kpi"><div class="skeleton" style="height:28px;width:60%"></div><div class="skeleton" style="height:14px;width:80%;margin-top:10px"></div></div>'.repeat(6)}</div><div class="skeleton" style="height:320px"></div></section>`; return; }
  if (S.loadError || !S.cfg) { main.innerHTML = `<section class="view"><div class="panel empty" data-testid="error-load"><h3>Could not load the published data</h3><p>${esc(S.loadError || 'Unknown error')}</p><button class="btn primary" data-act="reload">Try again</button></div></section>`; return; }
  const focusId = keepFocus && document.activeElement?.id, pos = focusId === 'q' ? document.activeElement.selectionStart : null;
  main.innerHTML = ({shortlist: viewShortlist, tracker: viewTracker, employers: viewEmployers, launcher: viewLauncher, coverage: viewCoverage, logic: viewLogic}[S.tab])();
  if (S.tab === 'shortlist') syncSelection();
  renderSkipBar();
  if (focusId === 'q') { const q = $('#q'); q.focus(); q.setSelectionRange(pos, pos); }
}
function setTheme(t) { document.documentElement.dataset.theme = t; store.set('theme', t); $('#btn-theme').innerHTML = ico(t === 'dark' ? 'sun' : 'moon'); }

document.addEventListener('click', async e => {
  const t = e.target.closest('[data-tab],[data-act],[data-bulk-mark],[data-quick-save],[data-quick-skip],[data-set-mark],[data-reason],[data-open],[data-window],[data-band],[data-sort],[data-ecat],[data-check],[data-goto],#btn-refresh,#btn-theme');
  if (!t) return;
  if (e.target.closest('a[href]') && !t.dataset.goto) return;
  if (e.target.closest('select,input,label,textarea')) return;
  const d = t.dataset;
  if (d.bulkMark != null) return bulkMark(d.bulkMark);
  if (d.quickSave) {
    const j = S.jobs.find(x => x.id === d.quickSave);
    if (!j) return;
    const next = getMark(j) === 'saved' ? '' : 'saved';
    applyMarks([j], next);
    render();
    toast(next ? `Saved "${j.title}".` : 'Removed saved mark.');
    return;
  }
  if (d.quickSkip) {
    const j = S.jobs.find(x => x.id === d.quickSkip);
    if (!j) return;
    applyMarks([j], 'skip');
    render();
    toast(`Skipped "${j.title}".`);
    return;
  }
  if (d.reason) {
    const n = S.skipAsk?.ids.length, inDrawer = $('#drawer').open && $('#drawer [data-open-id]')?.dataset.openId;
    chooseReason(d.reason);
    render();
    if (inDrawer) openDrawer(inDrawer);
    toast(d.reason === 'already_applied' ? `${n > 1 ? n + ' roles' : 'Role'} saved as Applied.` : 'Reason saved.');
    return;
  }
  if (d.setMark != null) {
    const j = S.jobs.find(x => x.id === d.id);
    if (!j) return;
    applyMarks([j], d.setMark);
    render();
    toast(d.setMark ? `Marked "${j.title}" as Applied. ${appliedToday()} of ${DAILY_TARGET} today.` : `Reopened "${j.title}".`);
    return;
  }
  if (t.id === 'btn-refresh') return openRefresh();
  if (t.id === 'btn-theme') return setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
  if (d.tab) { S.tab = d.tab; S.skipAsk = null; render(); window.scrollTo(0, 0); return; }
  if (d.goto) { e.preventDefault(); $('#drawer').open && $('#drawer').close(); S.tab = d.goto; render(); window.scrollTo(0, 0); return; }
  if (d.open) return openDrawer(d.open);
  if (d.window != null) { S.f.window = +d.window; S.limit = 50; return render(); }
  if (d.band) { S.f.bands.has(d.band) ? S.f.bands.delete(d.band) : S.f.bands.add(d.band); S.limit = 50; return render(); }
  if (d.sort) { S.sort = S.sort.key === d.sort ? {key: d.sort, dir: -S.sort.dir} : {key: d.sort, dir: d.sort === 'company' ? 1 : -1}; return render(); }
  if (d.ecat != null) { S.empF.category = d.ecat; return render(); }
  if (d.check) { S.checks[d.check] = new Date().toISOString(); store.set('checks', S.checks); scheduleSync(); return render(); }
  switch (d.act) {
    case 'refresh': return openRefresh();
    case 'no-reason': S.skipAsk = null; return renderSkipBar();
    case 'more': S.limit += 50; return render();
    case 'clear-selection': S.selected.clear(); return syncSelection();
    case 'clear': S.f = {window: 0, bands: new Set(), category: '', city: '', platform: '', target: false, verified: false, atsOnly: false, indiaOnly: true, hideDone: true, hideReposts: false, onlyNew: false, second: false, excluded: false, q: ''}; return render();
    case 'csv': return csv();
    case 'close-drawer': return $('#drawer').close();
    case 'close-modal': return $('#modal').close();
    case 'reload': { $('#modal').open && $('#modal').close(); S.loaded = !!S.cfg; const ch = await load(true); render(); toast(S.loadError ? 'Could not load data.' : ch ? 'Results updated.' : 'Already showing the latest results.'); checkRun(); return; }
    case 'dispatch': return dispatch(store.get('token', ''));
    case 'save-token': { const v = $('#tok').value.trim(); if (!v) return toast('Paste a token first.'); if (await dispatch(v)) store.set('token', v); return; }
    case 'scan-resume': {
      const text = $('#pf-text').value; let n = 0;
      if (!text.trim()) return toast('Paste some text first.');
      for (const [label, rx] of Object.entries(skillTerms())) if (new RegExp(rx, 'i').test(text)) { const box = [...document.querySelectorAll('[data-skill]')].find(b => b.dataset.skill === label); if (box) { box.checked = true; n++; } }
      $('#pf-text').value = '';
      return toast(n ? `${n} skills found. Check them, then save.` : 'No listed skills found in that text.');
    }
    case 'save-profile':
      S.profile = {years: Math.max(0, Math.min(45, Math.round(+$('#pf-years').value) || 0)) || null, skills: [...document.querySelectorAll('[data-skill]:checked')].map(b => b.dataset.skill), t: new Date().toISOString()};
      store.set('profile', S.profile); scheduleSync(); render(); return toast('Profile saved. Roles are ranked by your fit.');
    case 'clear-profile': S.profile = {years: null, skills: [], t: new Date().toISOString()}; store.set('profile', S.profile); scheduleSync(); render(); return toast('Profile removed.');
    case 'sync-on': {
      const repo = $('#sy-repo').value.trim().replace(/^https:\/\/github\.com\//, '').replace(/(\.git)?\/?$/, ''), token = $('#sy-token').value.trim();
      if (!/^[\w.-]+\/[\w.-]+$/.test(repo) || !token) return toast('Enter the repository as owner/name, and its token.');
      S.sync = {repo, token}; S.syncChecked = false; S.syncError = null; S.syncedAt = null;
      await syncNow();
      if (S.syncError) { const why = S.syncError; S.sync = null; S.syncError = null; toast(why); return; } // keep what was typed
      store.set('sync', S.sync); render(); return toast('Connected. This browser now syncs with your private repository.');
    }
    case 'sync-now': await syncNow(); render(); return toast(S.syncError || 'Synced.');
    case 'sync-off': clearTimeout(S._sync); store.del('sync'); S.sync = null; S.syncError = null; render(); return toast('Disconnected. The private repository keeps its copy.');
    case 'forget-token': store.del('token'); toast('Token removed from this browser.'); return openRefresh();
  }
});
document.addEventListener('change', e => {
  const t = e.target, d = t.dataset;
  if (t.id === 'select-all-jobs') { S.selected = t.checked ? new Set(filtered().map(({j}) => j.id)) : new Set(); syncSelection(); }
  else if (d.selectJob != null) { t.checked ? S.selected.add(d.selectJob) : S.selected.delete(d.selectJob); syncSelection(); }
  else if (d.f) { S.f[d.f] = t.value; S.limit = 50; render(); }
  else if (d.t) { S.f[d.t] = t.checked; S.limit = 50; render(); }
  else if (d.et) { S.empF[d.et] = t.checked; render(); }
  else if (d.stage != null) { setEntry(d.stage, {stage: t.value}); const open = !!t.closest('#drawer'); render(); if (open) openDrawer(d.stage); }
  // Notes and dates are saved without redrawing: a redraw here would interrupt typing and swallow the click that left the field.
  else if (d.followup != null) {
    setEntry(d.followup, {followup: t.value}); S.stale = true;
    const due = t.closest('.track')?.querySelector('[data-due]');
    if (due) due.style.display = isDue(S.tracker[d.followup] || {}) ? '' : 'none';
  }
  else if (d.notes != null) { clearTimeout(S._notes); setEntry(d.notes, {notes: t.value.slice(0, 5000)}); S.stale = true; }
  else if (d.mark) {
    const j = S.jobs.find(x => x.id === d.mark);
    if (j) applyMarks([j], t.value);
    render();
  }
});
window.addEventListener('storage', e => { // another tab of this browser changed something
  if (!['crjs.marks', 'crjs.mark_fps', 'crjs.mark_at', 'crjs.tracker', 'crjs.skip_reasons', 'crjs.profile'].includes(e.key)) return;
  readTracking();
  if (!isTyping()) render();
});
document.addEventListener('input', e => { if (e.target.id === 'q') { S.f.q = e.target.value; S.limit = 50; clearTimeout(S._q); S._q = setTimeout(() => render(true), 120); }
  else if (e.target.dataset.notes != null) { const el = e.target; clearTimeout(S._notes); S._notes = setTimeout(() => setEntry(el.dataset.notes, {notes: el.value.slice(0, 5000)}), 500); } });
document.addEventListener('keydown', e => { const r = e.target.closest?.('tr[data-open]'); if (r && e.target === r && e.key === 'Enter') openDrawer(r.dataset.open); });
for (const id of ['drawer', 'modal']) $('#' + id).addEventListener('click', e => { if (e.target === e.currentTarget) e.currentTarget.close(); });
$('#drawer').addEventListener('close', () => { renderSkipBar(); if (S.stale) { S.stale = false; render(); } });
$('#skip-link').addEventListener('click', e => { e.preventDefault(); $('#main').focus(); });

document.querySelectorAll('[data-ico]').forEach(n => { n.innerHTML = ico(n.dataset.ico); });
setTheme(store.get('theme', null) || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
render();
load().then(() => { render(); checkRun(); syncNow(); });
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible' && S.cfg && Date.now() - Date.parse(S.syncedAt || 0) > 60000) syncNow(); });
setInterval(() => { if (document.visibilityState === 'visible' && S.loaded && !S.loadError) { renderScanState(); } }, 60000);
setInterval(async () => { if (document.visibilityState === 'visible') { if (await load(true) && !isTyping()) render(); checkRun(); syncNow(); } }, 15 * 60000);
})();
