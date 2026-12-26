// Runs tools/job_alerts/Code.gs with stand-ins for Google's services and GitHub. Prints one JSON line.
const fs = require('fs'), path = require('path'), vm = require('vm');
const DASH = '-'.repeat(57), SECRET = 'SECRETCODE';
const card = (title, company, city, id) => `${title}\n${company}\n${city}\n\n3 connections\nView job: https://www.linkedin.com/comm/jobs/view/${id}/?trackingId=x&otpToken=${SECRET}`;
const linkedin = ['Hi Person,\nBank A is hiring. This is based on your alert for “credit risk”.\n' + card('VP Credit Risk', 'Bank A', 'Mumbai', 4400000001),
  card('Manager\u200b – Model Risk', 'Bank B &amp; Co', 'Pune', 4400000002), 'View job: https://www.linkedin.com/comm/jobs/view/4400000003/?x=1',
  `See all jobs on LinkedIn: https://www.linkedin.com/comm/jobs/search-results/?otpToken=${SECRET}`].join(`\n\n${DASH}\n\n`);
const cell = t => `<tr><td style="x">${t}</td></tr>`;
const link = (to, text) => `<a href="https://dl.naukri.com?data=${SECRET}&amp;redirect=${encodeURIComponent(to)}" target="_blank">${text}</a>`;
const naukri = `<style>td{}</style><table>${cell('Hi Person,')}${cell('Bank C')}${cell('4.1')}${cell('AVP IFRS 9')}${cell('Hybrid - Mumbai, Pune')}${cell('₹33-47 Lacs')}${cell('8-13 Yrs')}
  ${cell(link('https://www.naukri.com/aurus/job-listings-251200000001?src=mail', 'View &amp; apply'))}
  ${cell('Bank D')}${cell('Credit Risk Lead')}${cell('Gurugram')}${cell('Not Disclosed')}${cell('10 to 15 years')}${cell(link('https://www.naukri.com/job-listings-credit-risk-lead-251200000002?src=mail', 'Apply'))}
  ${cell('Head of something')}${cell(link('https://www.naukri.com/job-listings-x-251200000003', 'Express interest'))}${cell(link('https://www.naukri.com/mnjuser/settings', 'Unsubscribe'))}</table>`;
const bytes = s => [...Buffer.from(s, 'utf8')], now = Date.now();
const mail = {
  l1: {internalDate: String(now - 3600e3), payload: {mimeType: 'multipart/alternative', parts: [{mimeType: 'text/plain', body: {data: bytes(linkedin)}}, {mimeType: 'text/html', body: {data: bytes('<p>no</p>')}}]}},
  l2: {internalDate: String(now - 7200e3), payload: {mimeType: 'text/plain', body: {data: Buffer.from(card('VP Credit Risk', 'Bank A', 'Mumbai', 4400000001)).toString('base64url')}}},
  n1: {internalDate: String(now - 1800e3), payload: {mimeType: 'text/html', body: {data: bytes(naukri)}}},
};
const queries = [], calls = [];
let file = null, conflicts = 1;
const reply = (code, body) => ({getResponseCode: () => code, getContentText: () => JSON.stringify(body)});
const ctx = vm.createContext({
  console: {log() {}},
  Gmail: {Users: {Messages: {list: (me, o) => { queries.push(o.q); return {messages: (o.q.includes('linkedin') ? ['l1', 'l2'] : ['n1']).map(id => ({id}))}; }, get: (me, id) => mail[id]}}},
  Utilities: {newBlob: b => ({getDataAsString: () => Buffer.from(b).toString('utf8')}), base64DecodeWebSafe: s => bytes(Buffer.from(s, 'base64url').toString('utf8')),
    base64Decode: s => bytes(Buffer.from(s, 'base64').toString('utf8')), base64Encode: s => Buffer.from(s, 'utf8').toString('base64'), Charset: {UTF_8: 'UTF-8'}, sleep() {}},
  PropertiesService: {getScriptProperties: () => ({getProperty: () => 'token'})},
  UrlFetchApp: {fetch: (url, o) => {
    calls.push(o.method);
    if (o.method === 'get') return file ? reply(200, {sha: file.sha, content: file.content}) : reply(404, {message: 'Not Found'});
    const body = JSON.parse(o.payload);
    if (conflicts-- > 0) return reply(409, {message: 'conflict'});
    file = {sha: 'sha' + calls.length, content: body.content};
    return reply(file ? 200 : 201, {});
  }},
});
vm.runInContext(fs.readFileSync(path.join(__dirname, '../../tools/job_alerts/Code.gs'), 'utf8'), ctx);
ctx.syncJobAlerts();
const first = calls.length;
ctx.syncJobAlerts(); // nothing changed: one read, no write
const text = Buffer.from(file.content, 'base64').toString('utf8');
process.stdout.write(JSON.stringify({queries, first, second: calls.slice(first), leaked: text.includes(SECRET) || text.includes('Person'), saved: JSON.parse(text)}));
