/**
 * Job alert emails -> inbox/alerts.json in the dashboard repository.
 *
 * Runs in your own Google account with read-only Gmail access. It opens only messages from the senders
 * below and writes only: platform, job id, title, company, location, link, experience range and arrival time.
 * The email text, your address and the tracking or sign-in codes inside its links are never sent anywhere.
 *
 * Setup: see "Job alert emails" in the README. Run setup() once.
 */
const REPO = 'sup-gaurav/credit-risk-job-search';
const PATH = 'inbox/alerts.json';
const TRIGGER_PATH = 'inbox/scan_trigger.json';
const SCAN_INTERVAL_HOURS = 4;
const SENDERS = {
  linkedin: ['jobalerts-noreply@linkedin.com'],
  naukri: ['naukrialerts@naukri.com', 'jobalert@naukri.com'],
  iimjobs: ['alerts@iimjobs.com', 'noreply@iimjobs.com', 'jobalerts@iimjobs.com'],
  hirist: ['alerts@hirist.tech', 'noreply@hirist.tech', 'alerts@hirist.com'],
  indeed: ['alert@indeed.com', 'do-not-reply@indeed.com'],
  efinancialcareers: ['alerts@efinancialcareers.com', 'noreply@efinancialcareers.com', 'jobalerts@efinancialcareers.com'],
  glassdoor: ['noreply@glassdoor.com', 'jobalerts@glassdoor.com'],
  foundit: ['alerts@foundit.in', 'noreply@foundit.in', 'jobalerts@foundit.in'],
};
const DAYS = 3;
const HEARTBEAT_HOURS = 20; // write at least this often, so the dashboard can tell "no new roles" from "stopped"

function setup() {
  syncJobAlerts();
  ScriptApp.getProjectTriggers()
    .filter(t => ['syncJobAlerts', 'triggerScheduledScan'].includes(t.getHandlerFunction()))
    .forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('syncJobAlerts').timeBased().everyHours(2).create();
  ScriptApp.newTrigger('triggerScheduledScan').timeBased().everyHours(SCAN_INTERVAL_HOURS).create();
  const scanMsg = triggerScheduledScan();
  console.log(`Set up. Job alerts every 2h, scan trigger every ${SCAN_INTERVAL_HOURS}h. ${scanMsg}`);
}

function triggerScheduledScan() {
  const runsResp = UrlFetchApp.fetch(`https://api.github.com/repos/${REPO}/actions/workflows/scan.yml/runs?per_page=3`, {
    method: 'get',
    muteHttpExceptions: true,
    headers: {Accept: 'application/vnd.github+json'},
  });
  if (runsResp.getResponseCode() === 200) {
    const runs = (JSON.parse(runsResp.getContentText() || '{}').workflow_runs) || [];
    if (runs.some(r => r.status === 'queued' || r.status === 'in_progress')) {
      console.log('Scan already running or queued; skipping.');
      return 'Scan already running or queued.';
    }
    if (runs.length) {
      const ageHours = (Date.now() - Date.parse(runs[0].created_at)) / 36e5;
      if (ageHours < SCAN_INTERVAL_HOURS - 0.75) {
        const msg = `Last scan started ${ageHours.toFixed(1)}h ago; skipping.`;
        console.log(msg);
        return msg;
      }
    }
  }
  for (let attempt = 0; attempt < 3; attempt++) {
    const current = githubPath(TRIGGER_PATH, 'get');
    const body = {triggered_at: new Date().toISOString(), source: 'apps_script_4h'};
    const payload = {
      message: 'Trigger scheduled 4h scan',
      branch: 'main',
      content: Utilities.base64Encode(JSON.stringify(body, null, 2) + '\n', Utilities.Charset.UTF_8),
    };
    if (current.code === 200 && current.body && current.body.sha) payload.sha = current.body.sha;
    const saved = githubPath(TRIGGER_PATH, 'put', payload);
    if (saved.code === 200 || saved.code === 201) {
      console.log('Triggered scheduled 4h scan.');
      return 'Triggered scan.';
    }
    if (saved.code !== 409 && saved.code !== 422) throw new Error(`GitHub answered ${saved.code}: ${saved.body.message}`);
    Utilities.sleep(3000);
  }
  throw new Error('GitHub kept changing while triggering scan. The next run will try again.');
}

function parseEmail(platform, payload) {
  const htmlBody = bodyOf(payload, 'text/html');
  const textBody = bodyOf(payload, 'text/plain');
  switch (platform) {
    case 'linkedin': return parseLinkedIn(textBody);
    case 'naukri': return parseNaukri(htmlBody);
    case 'iimjobs': return parseIimjobs(htmlBody || textBody);
    case 'hirist': return parseHirist(htmlBody || textBody);
    case 'indeed': return parseIndeed(htmlBody || textBody);
    case 'efinancialcareers': return parseEfinancial(htmlBody || textBody);
    case 'glassdoor': return parseGlassdoor(htmlBody || textBody);
    case 'foundit': return parseFoundit(htmlBody || textBody);
    default: return {rows: [], unparsed: 0};
  }
}

function syncJobAlerts() {
  const found = {};
  let unparsed = 0;
  for (const platform of Object.keys(SENDERS)) {
    const query = `{${SENDERS[platform].map(s => 'from:' + s).join(' ')}} newer_than:${DAYS}d`;
    const list = Gmail.Users.Messages.list('me', {q: query, maxResults: 100}).messages || [];
    for (const {id} of list) {
      const message = Gmail.Users.Messages.get('me', id, {format: 'full'});
      const received = new Date(Number(message.internalDate)).toISOString();
      const result = parseEmail(platform, message.payload);
      unparsed += result.unparsed;
      for (const row of result.rows) {
        const key = `${platform}:${row.job_id}`;
        if (!found[key] || received < found[key].received) found[key] = Object.assign({platform: platform}, row, {received: received});
      }
    }
  }
  const rows = Object.keys(found).sort().map(k => found[k]);
  console.log(`${rows.length} roles read, ${unparsed} not understood. ${publish(rows, unparsed)}`);
}

/* ---------------------------------------------------------------- reading */
function bodyOf(part, mime) {
  if (!part) return '';
  if (part.mimeType === mime && part.body && part.body.data) {
    const data = part.body.data; // the Gmail service returns bytes; the plain API returns web-safe base64
    return Utilities.newBlob(typeof data === 'string' ? Utilities.base64DecodeWebSafe(data) : data).getDataAsString('UTF-8');
  }
  for (const child of part.parts || []) {
    const text = bodyOf(child, mime);
    if (text) return text;
  }
  return '';
}

/** Cards are separated by a dashed line: title, company and location on three lines, then "View job: <link>". */
function parseLinkedIn(text) {
  const rows = [];
  let unparsed = 0;
  for (const block of String(text || '').replace(/\r/g, '').split(/\n-{10,}\n/)) {
    const link = /View job:\s*https:\/\/www\.linkedin\.com\/(?:comm\/)?jobs\/view\/(\d{6,20})/.exec(block);
    if (!link) continue;
    const groups = block.slice(0, link.index).split(/\n\s*\n/).map(g => g.split('\n').map(clean).filter(Boolean)).filter(g => g.length >= 3);
    const card = groups.length ? groups[groups.length - 1].slice(-3) : null;
    if (card) rows.push({job_id: link[1], title: card[0], company: card[1], location: card[2], url: `https://www.linkedin.com/jobs/view/${link[1]}`});
    else unparsed++;
  }
  return {rows: rows, unparsed: unparsed};
}

/** Cards run company, rating, title, location, salary, experience, then a "View & apply" link. */
function parseNaukri(html) {
  const marked = String(html || '')
    .replace(/<(style|script|head)[\s\S]*?<\/\1>/gi, ' ')
    .replace(/<a\b[^>]*?href="([^"]*)"[^>]*>/gi, (tag, href) => { const job = naukriJob(href); return job ? `\n@@${job.id} ${job.url}\n` : '\n'; })
    .replace(/<[^>]+>/g, '\n');
  const rows = [], seen = {};
  let lines = [], unparsed = 0;
  for (const raw of marked.split('\n')) {
    const line = clean(raw), link = /^@@(\d+) (\S+)$/.exec(line);
    if (!link) { if (line) lines.push(line); continue; }
    if (!seen[link[1]]) {
      seen[link[1]] = true;
      const card = naukriCard(lines);
      if (card) rows.push(Object.assign({job_id: link[1], url: link[2]}, card));
      else unparsed++;
    }
    lines = [];
  }
  return {rows: rows, unparsed: unparsed};
}

function naukriJob(href) {
  let url = href.replace(/&amp;/g, '&');
  try { url = decodeURIComponent(url); } catch (e) { /* use it as it is */ }
  const hit = /https:\/\/www\.naukri\.com\/(?:[\w-]+\/)*job-listings-(?:[\w.-]*-)?(\d{6,20})(?=[?&#"]|$)/.exec(url);
  return hit ? {id: hit[1], url: hit[0]} : null;
}

function naukriCard(lines) {
  const at = lines.findIndex(l => /^\d{1,2}\s*(-|to)\s*\d{1,2}\s*(yrs?|years?)$/i.test(l));
  if (at >= 0) {
    const facts = lines.slice(0, at).filter(l => !/^\d(\.\d)?$/.test(l) && !/^\(?[\d,.k+]+\s*reviews?\)?$/i.test(l) && !/^not disclosed$|\blacs?\b|\blpa\b|₹/i.test(l));
    if (facts.length >= 3) {
      const [company, title, location] = facts.slice(-3);
      return {title: title, company: company, location: location, years: lines[at].match(/\d+/g).map(Number)};
    }
  }
  // Alternate Naukri alert layout without an explicit years line
  const alt = lines.filter(l => !/^\d(\.\d)?$/.test(l) && !/^\(?[\d,.k+]+\s*reviews?\)?$/i.test(l) && !/^view\s*&\s*apply$/i.test(l) && !/^not disclosed$|\blacs?\b|\blpa\b|₹/i.test(l));
  if (alt.length >= 3) {
    const [title, company, location] = alt.slice(-3);
    if (title && company && !/^\d+\s*days?\s*ago$/i.test(location)) return {title: title, company: company, location: location};
  }
  return null;
}

/** Generic HTML job-link extractor for email alerts whose cards wrap title, company and location around a job link. */
function parseAlertHtml(html, linkMatcher, normalizeUrl) {
  const rows = [], seen = {};
  let unparsed = 0;
  const rx = /<a\b[^>]*?href="([^"]*)"[^>]*>([\s\S]*?)<\/a>/gi;
  let m;
  while ((m = rx.exec(String(html || ''))) !== null) {
    let href = m[1].replace(/&amp;/g, '&');
    try { href = decodeURIComponent(href); } catch (e) { /* keep raw */ }
    const hit = linkMatcher(href);
    if (!hit || seen[hit.id]) continue;
    const anchorText = clean(m[2].replace(/<[^>]+>/g, ' '));
    const afterText = clean(String(html).slice(m.index + m[0].length, m.index + m[0].length + 400).replace(/<[^>]+>/g, '\n'));
    const parts = afterText.split(/\n+|\s{2,}|\s[·|]\s/).map(clean).filter(Boolean);
    const title = anchorText && anchorText.length >= 4 && !/^(view|apply|see)\b/i.test(anchorText) ? anchorText : (parts[0] || '');
    const company = title === anchorText ? (parts[0] || '') : (parts[1] || '');
    const location = title === anchorText ? (parts[1] || 'India') : (parts[2] || 'India');
    if (title && company) {
      seen[hit.id] = true;
      rows.push({job_id: hit.id, title: title, company: company, location: location, url: normalizeUrl(hit)});
    } else {
      unparsed++;
    }
  }
  return {rows: rows, unparsed: unparsed};
}

function parseIimjobs(html) {
  return parseAlertHtml(
    html,
    u => { const h = /https:\/\/www\.iimjobs\.com\/j\/[\w-]*?(\d{5,12})(?=[?&#/]|$)/i.exec(u); return h ? {id: h[1], url: h[0]} : null; },
    h => h.url
  );
}

function parseHirist(html) {
  return parseAlertHtml(
    html,
    u => { const h = /https:\/\/www\.hirist\.(?:tech|com)\/j\/[\w-]*?(\d{5,12})(?=[?&#/]|$)/i.exec(u); return h ? {id: h[1], url: h[0]} : null; },
    h => h.url
  );
}

function parseIndeed(html) {
  return parseAlertHtml(
    html,
    u => { const h = /https:\/\/(?:in\.)?indeed\.com\/(?:rc\/clk|viewjob)\?[^"'\s]*?\bjk=([A-Za-z0-9]{10,20})/i.exec(u); return h ? {id: h[1], url: `https://in.indeed.com/viewjob?jk=${h[1]}`} : null; },
    h => h.url
  );
}

function parseEfinancial(html) {
  return parseAlertHtml(
    html,
    u => { const h = /https:\/\/www\.efinancialcareers\.(?:com|in|co\.uk)\/jobs-[\w/-]+?(?:id|j)-?(\d{5,15})/i.exec(u); return h ? {id: h[1], url: h[0].split('?')[0]} : null; },
    h => h.url
  );
}

function parseGlassdoor(html) {
  return parseAlertHtml(
    html,
    u => { const h = /https:\/\/www\.glassdoor\.(?:com|co\.in)\/partner\/jobListing\.htm\?[^"'\s]*?\bjobListingId=(\d{6,15})/i.exec(u) || /https:\/\/www\.glassdoor\.(?:com|co\.in)\/job-listing\/[\w-]+-JV_[\w]*?(\d{6,15})/i.exec(u); return h ? {id: h[1], url: `https://www.glassdoor.co.in/job-listing/j-JV_IC1154532_KO0,1_KE2,3.htm?jl=${h[1]}`} : null; },
    h => h.url
  );
}

function parseFoundit(html) {
  return parseAlertHtml(
    html,
    u => { const h = /https:\/\/www\.foundit\.in\/job\/[\w-]*?-(\d{5,15})(?=[?&#/]|$)/i.exec(u); return h ? {id: h[1], url: h[0]} : null; },
    h => h.url
  );
}

function clean(text) {
  return String(text).replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/&#39;|&rsquo;/g, "'").replace(/&quot;/g, '"')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/[\u00a0\u034f\u200b-\u200f\ufeff]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 200);
}

/* ---------------------------------------------------------------- writing */
function publish(rows, unparsed) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const current = github('get');
    const old = current.code === 200 ? JSON.parse(Utilities.newBlob(Utilities.base64Decode(current.body.content.replace(/\s/g, ''))).getDataAsString('UTF-8')) : {};
    const quietHours = old.updated ? (Date.now() - Date.parse(old.updated)) / 36e5 : Infinity;
    if (JSON.stringify(old.rows) === JSON.stringify(rows) && quietHours < HEARTBEAT_HOURS) return 'Nothing new to publish.';
    const content = JSON.stringify({schema: 1, updated: new Date().toISOString(), unparsed: unparsed, rows: rows}, null, 1);
    const saved = github('put', {message: 'Update job alert roles', branch: 'main', content: Utilities.base64Encode(content, Utilities.Charset.UTF_8), sha: current.body.sha});
    if (saved.code === 200 || saved.code === 201) return 'Published.';
    if (saved.code !== 409 && saved.code !== 422) throw new Error(`GitHub answered ${saved.code}: ${saved.body.message}`);
    Utilities.sleep(3000); // a scan committed at the same moment: read the new version and try again
  }
  throw new Error('GitHub kept changing while saving. The next run will try again.');
}

function github(method, payload) {
  return githubPath(PATH, method, payload);
}

function githubPath(path, method, payload) {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) throw new Error('Add a script property named GITHUB_TOKEN first (Project Settings > Script Properties).');
  const options = {method: method, muteHttpExceptions: true, headers: {Authorization: `Bearer ${token}`, Accept: 'application/vnd.github+json'}};
  if (payload) { options.contentType = 'application/json'; options.payload = JSON.stringify(payload); }
  const response = UrlFetchApp.fetch(`https://api.github.com/repos/${REPO}/contents/${path}${payload ? '' : '?ref=main'}`, options);
  const code = response.getResponseCode();
  if (code === 401 || code === 403) throw new Error('GitHub refused the token. It needs Contents: Read and write on this repository.');
  return {code: code, body: JSON.parse(response.getContentText() || '{}')};
}
