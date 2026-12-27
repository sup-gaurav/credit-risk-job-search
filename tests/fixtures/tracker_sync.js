// Browser test of the tracker, private sync, dated marks and fit. GitHub is simulated; nothing leaves this machine.
// Serve the repository root (python -m http.server 8765 --bind 127.0.0.1), then: node tests/fixtures/tracker_sync.js
const {chromium} = require('playwright'), fs = require('fs'), root = require('path').join(__dirname, '../..');
const ago = h => new Date(Date.now() - h * 3600e3).toISOString();
const DAY = 24, REPO = 'someone/job-tracker', file = {sha: null, text: null};
let alertFeed = {state: 'not_set_up'}, isPrivate = true, conflictOnce = false, writes = 0, count = 0;
const assert = (ok, what) => { if (!ok) throw new Error(what); count++; };
const job = (id, title, extra = {}) => ({id, role_key: `bank|${title.toLowerCase()}`, alt_ids: [], title, company: 'Bank', location: 'Pune, India', city: 'Pune', cities: ['Pune'],
  city_group: 'primary', platforms: ['linkedin'], posted_at: ago(3), precision: 'hour', posted_text: '3 hours ago', first_seen: ago(3), matched: {}, excluded: null, closed: false, reposted: false,
  sources: [{platform: 'linkedin', url: `https://www.linkedin.com/jobs/view/${id}`, via: []}], score: {base: 80, cap: 100, role: 35, skills: 20, employer: 10, seniority: 10, location: 5}, ...extra});

(async () => {
  const browser = await chromium.launch();
  async function device(jobs, seed = {}) {
    const ctx = await browser.newContext(), page = await ctx.newPage(), errors = [];
    page.setDefaultTimeout(5000);
    page.on('pageerror', e => errors.push(e.message));
    page.setJobs = list => { jobs = list; };
    await page.route('**/site/data/jobs.json*', r => r.fulfill({json: {jobs}}));
    await page.route('**/site/data/status.json*', r => r.fulfill({json: {state: 'complete', finished: ago(1), started: ago(2), funnel: {qualified_primary: 50}, sources: {linkedin: {state: 'ok'}, alerts: alertFeed}, queries: []}}));
    // The published config may be older than this checkout, so take the search settings from the repository.
    await page.route('**/site/data/config.json*', async r => r.fulfill({json: {...JSON.parse(fs.readFileSync(`${root}/site/data/config.json`)), search: JSON.parse(fs.readFileSync(`${root}/config/search.json`))}}));
    await page.route('https://api.fontshare.com/**', r => r.abort());
    await page.route('https://api.github.com/**', async r => {
      const req = r.request(), path = new URL(req.url()).pathname;
      const headers = {'access-control-allow-origin': '*', 'access-control-allow-headers': '*', 'access-control-allow-methods': '*'};
      if (req.method() === 'OPTIONS') return r.fulfill({status: 204, headers});
      if (path.includes('/actions/')) return r.fulfill({headers, json: {workflow_runs: []}});
      if (req.headers().authorization !== 'Bearer good') return r.fulfill({status: 401, headers, json: {}});
      if (path === `/repos/${REPO}`) return r.fulfill({headers, json: {private: isPrivate}});
      if (path.includes('/git/blobs/')) return r.fulfill({headers, body: file.text});
      if (req.method() === 'GET') return file.sha ? r.fulfill({headers, json: {sha: file.sha}}) : r.fulfill({status: 404, headers, json: {}});
      const body = req.postDataJSON();
      if (conflictOnce) { conflictOnce = false; const other = JSON.parse(file.text); other.checks.other_device = ago(0); file.text = JSON.stringify(other); file.sha += 'x'; }
      if ((body.sha || null) !== file.sha) return r.fulfill({status: 409, headers, json: {}});
      file.text = Buffer.from(body.content, 'base64').toString('utf8'); file.sha = 's' + ++writes;
      return r.fulfill({headers, json: {}});
    });
    await page.addInitScript(s => { if (!localStorage.getItem('seeded')) { localStorage.setItem('seeded', '1'); for (const [k, v] of Object.entries(s)) localStorage.setItem('crjs.' + k, JSON.stringify(v)); } }, seed);
    page.open = async () => { await page.goto('http://127.0.0.1:8765/site/'); await page.waitForSelector('[data-testid="kpi-0"]'); };
    page.errors = errors;
    await page.open();
    return page;
  }
  const row = (p, id) => p.locator(`[data-testid="row-role-${id}"]`).count();
  const connect = async (p, token = 'good') => {
    await p.click('[data-testid="tab-tracker"]');
    if (!await p.locator('[data-testid="input-sync-repo"]').isVisible()) await p.click('[data-testid="fold-sync"] > summary');
    await p.fill('[data-testid="input-sync-repo"]', `https://github.com/${REPO}`);
    await p.fill('[data-testid="input-sync-token"]', token);
    await p.click('[data-testid="button-sync-on"]');
  };
  const synced = p => p.waitForFunction(() => /^Synced/.test(document.querySelector('#sync-state')?.textContent || ''));
  try {
    // Dated marks: marks made before dates existed keep working, a much later vacancy with the same title does not inherit them
    const old = job('a1', 'VP Credit Risk'), saved = job('b1', 'AVP Model Risk'), plain = job('c1', 'Manager IFRS 9');
    const jobs = [old, saved, plain];
    const A = await device(jobs, {marks: {a1: 'skip', b1: 'saved'}, mark_fps: {'id:a1': 'skip', 'role:bank|vp credit risk': 'skip', 'url:linkedin.com/jobs/view/a1': 'skip', 'id:b1': 'saved'}});
    assert(!await row(A, 'a1') && await row(A, 'b1') && await row(A, 'c1'), 'earlier skip still hides the role');
    A.setJobs([job('a2', 'VP Credit Risk')]); await A.open();
    assert(!await row(A, 'a2'), 'a repost with a new id stays skipped');
    await A.evaluate(at => { const m = JSON.parse(localStorage.getItem('crjs.mark_at')); m['role:bank|vp credit risk'] = at; localStorage.setItem('crjs.mark_at', JSON.stringify(m)); }, ago(45 * DAY));
    A.setJobs([job('a3', 'VP Credit Risk'), job('a4', 'VP Credit Risk', {original_posted_at: ago(40 * DAY), reposted: true, role_key: 'bank|vp credit risk'})]); await A.open();
    assert(await row(A, 'a3'), 'a role first posted 45 days after the mark is shown');
    await A.click('[data-testid="toggle-hide-reposts"]');
    assert(!await row(A, 'a4'), 'a repost of the role that was marked stays hidden');
    A.setJobs([job('a5', 'VP Credit Risk', {vacancy: 'goldman:2', role_key: 'bank|vp credit risk|goldman:2', sources: old.sources})]); await A.open();
    assert(await row(A, 'a5'), 'a new requisition is shown although it inherited an advert link');
    await A.locator('[data-testid="select-mark-a5"]').selectOption('skip'); await A.open();
    assert(!await row(A, 'a5'), 'skipping the new requisition itself works');

    // Tracker
    A.setJobs(jobs); await A.open();
    await A.click('[data-testid="tab-tracker"]');
    assert(await A.locator('.track').count() === 1, 'the saved role is in the tracker');
    await A.locator('[data-testid="select-stage-b1"]').selectOption('interview');
    await A.locator('[data-testid="input-followup-b1"]').fill('2020-01-01'); await A.keyboard.press('Tab');
    await A.locator('[data-testid="input-notes-b1"]').fill('Panel – ₹ range <b>agreed</b>');
    await A.waitForTimeout(700);
    assert(await A.locator('.track [data-due]').isVisible(), 'an overdue follow-up is flagged');
    await A.click('[data-testid="tab-shortlist"]');
    assert(await A.locator('[data-testid="note-followups"]').count() === 1 && !await row(A, 'b1'), 'follow-up shown; a role at interview counts as applied');
    await A.locator('[data-testid="toggle-hide-done"]').click();
    await A.locator('[data-testid="row-role-c1"] .role').click();
    await A.locator('#drawer [data-testid="input-notes-c1"]').fill('from the panel'); await A.waitForTimeout(700);
    assert(await A.evaluate(() => JSON.parse(localStorage.getItem('crjs.tracker')).c1.notes) === 'from the panel', 'notes are saved from the role panel');
    await A.keyboard.press('Escape');

    // Sync: refusals first
    isPrivate = false; await connect(A); await A.waitForFunction(() => /public/.test(document.querySelector('#toast').textContent));
    assert(!file.text && await A.evaluate(() => localStorage.getItem('crjs.sync')) === null, 'a public repository is refused and nothing is written');
    isPrivate = true; await connect(A, 'bad'); await A.waitForFunction(() => /rejected/.test(document.querySelector('#toast').textContent));
    assert(!file.text, 'a bad token writes nothing');
    await connect(A); await synced(A);
    assert(JSON.parse(file.text).tracker.b1.notes === 'Panel – ₹ range <b>agreed</b>', 'notes reach the private file intact');
    assert(!/"token"|good/.test(file.text), 'the token is not in the file');

    const B = await device(jobs); await connect(B); await synced(B);
    assert(await B.locator('[data-testid="select-stage-b1"]').inputValue() === 'interview' && await B.locator('[data-testid="input-notes-b1"]').inputValue() === 'Panel – ₹ range <b>agreed</b>', 'the second device receives the tracker');
    const before = writes; await B.open(); await B.waitForTimeout(600);
    assert(writes === before, 'opening without changes writes nothing');
    await B.click('[data-testid="tab-shortlist"]');
    assert(!await row(B, 'a1'), 'skips reach the second device');
    // each device changes something different, and another save lands in between
    await B.click('[data-testid="tab-tracker"]'); await B.locator('[data-testid="select-stage-b1"]').selectOption('offer'); conflictOnce = true; await B.click('[data-testid="fold-sync"] > summary'); await B.click('[data-testid="button-sync-now"]');
    await B.waitForFunction(() => document.querySelector('#toast').textContent === 'Synced.');
    assert(JSON.parse(file.text).checks.other_device && JSON.parse(file.text).tracker.b1.stage === 'offer', 'a conflicting save is merged, not overwritten');
    await A.click('[data-testid="tab-shortlist"]'); await A.locator('[data-testid="select-mark-c1"]').selectOption('skip');
    await A.click('[data-testid="tab-tracker"]'); await A.click('[data-testid="fold-sync"] > summary'); await A.click('[data-testid="button-sync-now"]');
    await A.waitForFunction(() => document.querySelector('#toast').textContent === 'Synced.');
    const doc = JSON.parse(file.text);
    assert(doc.marks.c1 === 'skip' && doc.tracker.b1.stage === 'offer' && await A.locator('[data-testid="select-stage-b1"]').inputValue() === 'offer', 'changes from both devices are kept');
    // removing a mark must travel too
    await B.open(); await B.waitForTimeout(600); await B.click('[data-testid="toggle-hide-done"]'); await B.locator('[data-testid="select-mark-a1"]').selectOption('');
    await B.waitForTimeout(3500);
    assert(!JSON.parse(file.text).marks.a1, 'removing a mark is synced');
    await A.open(); await A.waitForTimeout(800); assert(await row(A, 'a1'), 'and the role is back on the first device');

    // Fit
    const asks = (min, max, must) => ({req: {years_min: min, years_max: max, must, nice: ['Tableau']}});
    const F = await device([job('f1', 'Role far', asks(18, 22, ['SAS', 'R'])), job('f2', 'Role near', asks(8, 12, ['Python', 'SQL'])), job('f3', 'Role none')]);
    await F.click('[data-testid="tab-tracker"]'); await F.fill('[data-testid="input-years"]', '10');
    await F.fill('[data-testid="input-resume"]', 'Built models in Python and SQL'); await F.click('[data-testid="button-scan-resume"]'); await F.click('[data-testid="button-save-profile"]');
    const profile = await F.evaluate(() => localStorage.getItem('crjs.profile'));
    assert(JSON.parse(profile).skills.includes('Python') && !profile.includes('Built models'), 'skills are kept, résumé text is not');
    await F.click('[data-testid="tab-shortlist"]');
    const order = await F.locator('.pick .t').evaluateAll(r => r.map(x => x.dataset.open));
    assert(order.join() === 'f2,f3,f1', 'the top 10 follows fit and hides nothing: ' + order);
    assert(await F.locator('[data-testid="row-role-f1"]', {hasText: '2 gaps'}).count() === 1, 'gaps are shown');
    await F.locator('[data-testid="row-role-f1"] .role').click();
    assert(/18–22 yrs[\s\S]*you have 10/.test(await F.locator('[data-testid="panel-asks"]').innerText()), 'the panel compares experience');
    // Second look
    const twin = {role_key: 'bank|vp twin'};
    const G = await device([job('g1', 'VP Undated'), job('g2', 'VP Dated', {posted_at: ago(9 * DAY), reposted: true}), job('g3', 'VP Long ago', {first_seen: ago(15 * DAY)}),
      job('g4', 'VP Weak', {score: {base: 60, cap: 100}}), job('g5', 'VP Closed', {closed: true}), job('g6', 'VP Unmarked'), job('g7', 'VP Twin', twin), job('g8', 'VP Twin', twin)],
    {marks: {g1: 'skip', g2: 'skip', g3: 'skip', g4: 'skip', g5: 'skip', g7: 'skip', g8: 'skip'}, mark_fps: {'id:g2': 'skip', 'id:g7': 'skip', 'id:g8': 'skip'}, mark_at: {'id:g2': ago(50), 'id:g7': ago(5), 'id:g8': ago(5)}});
    await G.click('[data-testid="toggle-second-look"]');
    const ids = () => G.locator('[data-testid^="row-role-"]').evaluateAll(r => r.map(x => x.dataset.open).sort().join());
    assert(await ids() === 'g1,g2,g7,g8', 'only strong, open, recent skips get a second look: ' + await ids());
    assert(/^First seen/.test(await G.locator('[data-testid="second-date-g1"]').innerText()) && /^Skipped 2d ago/.test(await G.locator('[data-testid="second-date-g2"]').innerText()), 'the skip date is shown, or first seen when there is none');
    await G.click('[data-testid="button-reopen-g1"]'); await G.click('[data-testid="button-reopen-g7"]'); await G.click('[data-testid="button-applied-g2"]');
    assert(await ids() === 'g8', 'handled roles leave the list: ' + await ids());
    await G.open();
    assert(await row(G, 'g1') && await row(G, 'g7') && !await row(G, 'g8'), 'reopened roles stay open after a reload, even beside a skipped role with the same title');
    const applied = await G.evaluate(() => JSON.parse(localStorage.getItem('crjs.tracker')).g2);
    assert(applied.stage === 'applied' && applied.applied, 'I applied saves the role as applied, with today as the date');

    // Skip reasons: recorded, counted, and carried between two devices, starting from a file saved before they existed
    const old2 = {schema: 1, marks: {h9: 'skip'}, mark_fps: {'id:h9': 'skip'}, mark_at: {'id:h9': ago(20)}, tracker: {h8: {title: 'Kept', company: 'Bank', stage: 'saved', notes: 'earlier note', t: ago(20)}}, checks: {}, profile: null};
    file.text = JSON.stringify(old2); file.sha = 'old';
    const list = ['h1', 'h2', 'h3', 'h4', 'h5', 'h9'].map((id, i) => job(id, `VP Role ${i}`));
    const reasons = p => p.evaluate(() => JSON.parse(localStorage.getItem('crjs.skip_reasons')));
    const syncTab = async p => { await p.click('[data-testid="tab-tracker"]'); await p.waitForTimeout(300); await p.evaluate(() => { document.querySelector('#toast').textContent = ''; }); await p.click('[data-testid="fold-sync"] > summary'); await p.click('[data-testid="button-sync-now"]'); await p.waitForFunction(() => document.querySelector('#toast').textContent === 'Synced.'); await p.waitForTimeout(100); };
    const C = await device(list), D = await device(list);
    await connect(C); await synced(C); await connect(D); await synced(D);
    assert(JSON.parse(file.text).tracker.h8.notes === 'earlier note' && JSON.parse(file.text).marks.h9 === 'skip', 'a sync file without skip reasons still loads and keeps its notes and marks');
    await C.click('[data-testid="tab-shortlist"]'); await D.click('[data-testid="tab-shortlist"]');
    await C.locator('[data-testid="select-mark-h1"]').selectOption('skip'); await C.click('[data-testid="reason-too_junior"]');
    assert(!await C.locator('#skip-bar').count() && (await reasons(C)).h1.reason === 'too_junior', 'one tap records the reason');
    await D.locator('[data-testid="select-mark-h2"]').selectOption('skip'); await D.click('[data-testid="reason-pay"]');
    await D.locator('[data-testid="row-role-h3"] .role').click(); await D.locator('#drawer [data-testid="select-stage-h3"]').selectOption('skip');
    await D.click('#drawer [data-testid="reason-already_applied"]');
    const h3 = await D.evaluate(() => [JSON.parse(localStorage.getItem('crjs.marks')).h3, JSON.parse(localStorage.getItem('crjs.tracker')).h3]);
    assert(h3[0] === 'applied' && h3[1].stage === 'applied' && !h3[1].applied, 'Already applied saves as Applied, without claiming it was today: ' + JSON.stringify(h3));
    await D.keyboard.press('Escape');
    await C.locator('[data-testid="select-job-h4"]').check(); await C.locator('[data-testid="select-job-h5"]').check(); await C.click('[data-testid="bulk-skip"]');
    assert(/Skipped 2 roles/.test(await C.locator('#skip-bar').innerText()), 'a bulk skip asks once'); await C.click('[data-testid="reason-location"]');
    await syncTab(C); await syncTab(D); await syncTab(C);
    const [rc, rd] = [await reasons(C), await reasons(D)];
    const want = {h1: 'too_junior', h2: 'pay', h3: 'already_applied', h4: 'location', h5: 'location'};
    for (const [id, why] of Object.entries(want)) assert(rc[id]?.reason === why && rd[id]?.reason === why && JSON.parse(file.text).skip_reasons[id].reason === why, `reason for ${id} is on both devices and in the file`);
    assert(await C.locator('[data-testid="skips-location"]').innerText() === 'Location\n2' && await D.locator('[data-testid="skips-too_junior"]').innerText() === 'Too junior\n1', 'the 30-day count matches on both devices');
    await C.click('[data-testid="tab-shortlist"]'); await C.click('[data-testid="toggle-second-look"]'); await C.click('[data-testid="button-reopen-h1"]');
    await syncTab(C); await syncTab(D);
    assert(!await D.locator('[data-testid="skips-too_junior"]').count(), 'reopening a role removes its reason on the other device too');
    await D.evaluate(at => { const r = JSON.parse(localStorage.getItem('crjs.skip_reasons')); r.h2.t = at; localStorage.setItem('crjs.skip_reasons', JSON.stringify(r)); }, ago(31 * DAY));
    await D.evaluate(() => localStorage.removeItem('crjs.sync')); await D.open(); await D.click('[data-testid="tab-tracker"]');
    assert(!await D.locator('[data-testid="skips-pay"]').count(), 'skips older than 30 days are not counted');

    // Naukri alert health
    const naukri = async p => { await p.open(); const short = await p.locator('[data-testid="note-naukri-short"]').count(); await p.click('[data-testid="tab-coverage"]'); const full = p.locator('[data-testid="note-naukri-health"]'); const text = await full.count() ? await full.innerText() : ''; await p.click('[data-testid="tab-shortlist"]'); return [short, text]; };
    assert((await naukri(F)).join() === '0,', 'no notice before alert emails are connected');
    alertFeed = {state: 'ok', returned: 60, linkedin: 59, naukri: 1, naukri_7d: 4, naukri_since: ago(9 * DAY)};
    let [short, text] = await naukri(F);
    assert(short === 1 && /4 roles in the last 7 days/.test(text) && ['credit risk modelling', 'model validation', 'model risk management', 'IFRS 9', 'ECL', 'credit policy', 'credit strategy'].every(k => text.includes(k)), 'under 5 a week lists the alerts to create: ' + text);
    alertFeed = {...alertFeed, naukri_since: ago(2 * DAY)}; [, text] = await naukri(F);
    assert(/when counting began/.test(text), 'the first week says when counting began');
    alertFeed = {...alertFeed, naukri_7d: 5}; assert((await naukri(F)).join() === '0,', '5 in a week is enough');

    // Daily target
    const strong = (id, base, extra) => job(id, `VP Target ${id}`, {score: {base, cap: 100}, ...extra});
    const istMidnight = Date.parse(new Intl.DateTimeFormat('en-CA', {timeZone: 'Asia/Kolkata'}).format(new Date()) + 'T00:00:00+05:30');
    const entry = at => ({title: 'x', company: 'Bank', stage: 'applied', applied: new Date(at).toISOString(), t: ago(1)});
    const H = await device([strong('t1', 76), strong('t2', 84), strong('t3', 80), strong('t4', 82), strong('t5', 78), strong('t6', 70), strong('t7', 90, {reposted: true}), strong('t8', 40)],
      {tracker: {done1: entry(istMidnight + 1000), done2: entry(istMidnight - 1000), done3: {...entry(istMidnight + 1000), stage: ''}}});
    const daily = () => H.locator('[data-testid="panel-daily"] li .t').evaluateAll(r => r.map(x => x.dataset.open).join());
    const target = () => H.locator('[data-testid="text-applied-today"]').innerText();
    assert(await target() === 'Applied today: 1 of 5', 'only applications since midnight IST count: ' + await target());
    assert(await daily() === 't2,t4,t3,t5,t1', 'the best five unmarked roles, best first, without reposts: ' + await daily());
    await H.click('[data-testid="daily-applied-t2"]');
    assert(await target() === 'Applied today: 2 of 5' && (await daily()).startsWith('t4,t3,t5,t1'), 'I applied counts today and the list moves on');
    await H.click('[data-testid="daily-skip-t4"]'); await H.click('[data-testid="reason-already_applied"]');
    assert(await target() === 'Applied today: 2 of 5', 'Already applied does not count towards today');
    await H.click('[data-testid="daily-skip-t3"]'); await H.click('[data-testid="daily-skip-t5"]');
    assert(await daily() === 't1,t6' && /Only 2 unmarked roles score 75\+/.test(await H.locator('[data-testid="text-daily-short"]').innerText()), 'a short list says so and is not padded: ' + await daily());

    for (const p of [A, B, C, D, F, G, H]) assert(!p.errors.length, 'page errors: ' + p.errors.join('; '));
    console.log(`PASS: ${count} tracker, sync and fit assertions`);
  } catch (e) { console.log('FAIL:', e.message); process.exitCode = 1; }
  await browser.close();
})();
