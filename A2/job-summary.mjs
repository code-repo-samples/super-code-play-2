// Markdown for the GitHub run summary page. Usage: node job-summary.mjs <folder> <expected runners>
import fs from 'node:fs';
import path from 'node:path';

const [dir = 'full', expected = '4'] = process.argv.slice(2);
const read = (f) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')); } catch { return null; } };
const m = read(path.join(dir, 'consolidated', 'report-model.json'));
const cell = (v) => String(v ?? 'N/A').replace(/\|/g, '\\|').replace(/[\r\n]+/g, ' ').replace(/</g, '&lt;');
const table = (head, rows) => ['| ' + head.join(' | ') + ' |', '|' + head.map(() => '---').join('|') + '|', ...rows.map((r) => '| ' + r.map(cell).join(' | ') + ' |'), ''].join('\n');
const pct = (a, b) => (a == null || !b ? 'N/A' : ((a * 100) / b).toFixed(2) + '%');
const time = (ms) => new Date(ms).toLocaleString('en-US', { timeZone: process.env.REPORT_TIME_ZONE || 'America/New_York', timeZoneName: 'short' });

const out = ['## k6 load test results', ''];
const ran = Array.from({ length: +expected }, (_, i) => {
  const id = 'runner-' + (i + 1), folder = path.join(dir, 'runners', id);
  const info = read(path.join(folder, 'run-info.json'));
  const has = fs.existsSync(path.join(folder, 'partial.json.gz'));
  return { id, has, result: !info ? 'No files received' : info.exitCode === 0 ? 'Passed' : info.exitCode === 99 ? 'Threshold breached' : info.exitCode === 124 ? 'Stopped at time limit' : 'Failed (exit ' + info.exitCode + ')' };
});
const withData = ran.filter((r) => r.has).length;
if (withData < +expected) out.push('> ⚠️ **Partial results:** ' + withData + ' of ' + expected + ' runners produced data.', '');

if (!m) out.push('No consolidated report could be built. Check the runner logs.', '');
else {
  const s = Math.round(m.durationSec);
  out.push(table(['Start', 'End', 'Duration', 'Requests', 'Passed', 'Failed', 'Failure %'], [[time(m.startMs), time(m.endMs), Math.floor(s / 60) + ' min ' + (s % 60) + ' sec', m.totalRequests, m.totalFailed == null ? null : m.totalRequests - m.totalFailed, m.totalFailed, pct(m.totalFailed, m.totalRequests)]]));
  out.push(table(['Avg TPS', 'Avg ms', 'P90 ms', 'P95 ms', 'Peak VUs', 'Iterations', 'Planned iterations not started'], [[(m.totalRequests / (m.durationSec || 1)).toFixed(2), m.latency?.avg, m.latency?.p90, m.latency?.p95, m.peakVus, m.iterations, m.droppedIterations ?? 0]]));
  out.push('### Transaction summary', table(['API', 'Requests', 'Failed', 'Failure %', 'Avg ms', 'P90 ms', 'P95 ms', 'SLA P90', 'Status'], m.apis.map((a) => [a.display, a.requests, a.failed, pct(a.failed, a.requests), a.avg, a.p90, a.p95, a.slaP90, a.status])));
  if (m.errors.length) out.push('### Errors', table(['API', 'HTTP status', 'Error code', 'Count'], m.errors.slice(0, 20).map((e) => [e.api, e.status, e.code, e.count])));
}
const sys = Object.fromEntries((m?.system || []).map((x) => [x.id, x]));
out.push('### Runners', table(['Runner', 'Result', 'Avg CPU %', 'Max CPU %', 'Avg memory %', 'Max memory %'], ran.map((r) => [r.id, r.result, sys[r.id]?.cpuAvg, sys[r.id]?.cpuMax, sys[r.id]?.memAvg, sys[r.id]?.memMax])));
out.push('Download the reports from **Artifacts** at the bottom of this page.');
console.log(out.join('\n'));
