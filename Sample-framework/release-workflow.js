// Program -> release -> lot -> batch -> submit, each step using the ids returned by the previous ones.
// A failed step stops the iteration (the failure is logged with the response), so later calls never run on missing ids.
// Program name and dates are random; release/lot dates are in the future.
// Env: BASE_URL, COOKIE (full cookie header value, valid for the whole run)   LOG_IDS=false to stop the one-line id log
import http from 'k6/http';
import { group } from 'k6';
import { fw } from './framework.js';

export const options = fw.options({
  sla: JSON.parse(open('./sla_release.json')),   // no csv: everything here is generated
});

// ---- change the URLs, bodies and id paths here -----------------------------------------------------------
const URL = {
  program: () => `${fw.baseUrl}/programs`,
  release: (p) => `${fw.baseUrl}/releases?programId=${p}`,
  lot:     (p, r) => `${fw.baseUrl}/lots?programId=${p}&releaseId=${r}`,
  batch:   (p, r, l) => `${fw.baseUrl}/batches?programId=${p}&releaseId=${r}&lotId=${l}`,
  submit:  (b, r) => `${fw.baseUrl}/batches/${b}/submit?releaseId=${r}`,
};
const ID = 'id';      // where each response keeps its id. Use a path such as 'data.id' if it is nested
// -----------------------------------------------------------------------------------------------------------

const headers = { Cookie: __ENV.COOKIE || '', 'Content-Type': 'application/json' };
const LOG_IDS = (__ENV.LOG_IDS || 'true') !== 'false';

const pad = (n) => String(n).padStart(2, '0');
const futureDate = (minDays, maxDays) => {      // YYYY-MM-DD, between min and max days from now
  const d = new Date(Date.now() + fw.faker.int(minDays, maxDays) * 86400000);
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
};

export default function () {
  const tag = fw.faker.alphanum(6);
  const startDate = futureDate(10, 60);
  const endDate = futureDate(90, 365);
  let programId, releaseId, lotId, batchId, ok;

  group('create program', function () {
    const body = { name: `${fw.faker.company()} Program ${tag}`, owner: fw.faker.fullName(), startDate, endDate, party: fw.faker.company() };
    const res = http.post(URL.program(), JSON.stringify(body), { headers, tags: { name: '01_CreateProgram' } });
    programId = fw.extract(res, ID);
    ok = fw.verify(res, '01_CreateProgram', { 'program: status is 200/201': (r) => r.status === 200 || r.status === 201 }, programId !== null);
  });
  if (!ok) return;

  group('create release', function () {
    const body = { name: `Release ${tag}`, releaseDate: futureDate(10, 120), notes: fw.faker.alphanum(20) };
    const res = http.post(URL.release(programId), JSON.stringify(body), { headers, tags: { name: '02_CreateRelease' } });
    releaseId = fw.extract(res, ID);
    ok = fw.verify(res, '02_CreateRelease', { 'release: status is 200/201': (r) => r.status === 200 || r.status === 201 }, releaseId !== null);
  });
  if (!ok) return;

  group('create lot', function () {
    const body = { name: `Lot ${tag}`, quantity: fw.faker.int(10, 500), expiryDate: futureDate(180, 720) };
    const res = http.post(URL.lot(programId, releaseId), JSON.stringify(body), { headers, tags: { name: '03_CreateLot' } });
    lotId = fw.extract(res, ID);
    ok = fw.verify(res, '03_CreateLot', { 'lot: status is 200/201': (r) => r.status === 200 || r.status === 201 }, lotId !== null);
  });
  if (!ok) return;

  group('create batch', function () {
    const body = { name: `Batch ${tag}`, scheduledDate: futureDate(10, 120) };
    const res = http.post(URL.batch(programId, releaseId, lotId), JSON.stringify(body), { headers, tags: { name: '04_CreateBatch' } });
    batchId = fw.extract(res, ID);
    ok = fw.verify(res, '04_CreateBatch', { 'batch: status is 200/201': (r) => r.status === 200 || r.status === 201 }, batchId !== null);
  });
  if (!ok) return;

  group('submit batch', function () {
    const res = http.post(URL.submit(batchId, releaseId), JSON.stringify({ batchId, releaseId }), { headers, tags: { name: '05_SubmitBatch' } });
    ok = fw.verify(res, '05_SubmitBatch', { 'submit: status is 200/202': (r) => r.status === 200 || r.status === 202 });
  });

  if (ok && LOG_IDS) console.log(JSON.stringify({ level: 'INFO', event: 'WORKFLOW_DONE', programId, releaseId, lotId, batchId, programName: `Program ${tag}` }));
}

export function handleSummary(data) {
  return fw.handleSummary(data);
}
