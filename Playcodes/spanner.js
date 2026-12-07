// The only helper the Playwright tests need. After any API call, run:   await checkSpanner('PUT /pincodes/{promo}', res, { request, query })
// It sends what was sent / returned to validate_spanner.py (Python) and throws, failing the test, when Spanner does not match.
//
// Settings (environment variables):
//   MAPPING     mapping json (which table each api label writes)          default ../examples/pincode-demo/mapping.json
//   VALIDATOR   path to validate_spanner.py                               default ../validate_spanner.py
//   SPANNER_PROJECT, SPANNER_INSTANCE, SPANNER_DATABASE                   application default credentials
//   FAKE_DB     JSON file for a dry run without Spanner                   PYTHON   python executable (default python3)
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');

const OUT = 'spanner-reports';
let mark = Date.now();          // the call happened after the previous check: its time window starts here
let step = 0;

async function checkSpanner(api, res, { request, query } = {}) {
  const end = new Date();
  let response;
  try { response = await res.json(); } catch { response = undefined; }
  const record = { api, name: api, start: new Date(mark).toISOString(), end: end.toISOString(), status: res.status(), request, query, response };

  fs.mkdirSync(OUT, { recursive: true });
  const file = `${OUT}/step-${process.pid}-${++step}.json`;
  fs.writeFileSync(file, JSON.stringify({ records: [record] }, null, 2));

  const args = [process.env.VALIDATOR || '../validate_spanner.py', '--records', file, '--mapping', process.env.MAPPING || '../examples/pincode-demo/mapping.json',
    '--out', file.replace('.json', ''), '--retry-seconds', '3'];
  if (process.env.FAKE_DB) args.push('--fake-db', process.env.FAKE_DB);
  else args.push('--project', process.env.SPANNER_PROJECT || '', '--instance', process.env.SPANNER_INSTANCE || '', '--database', process.env.SPANNER_DATABASE || '');

  const r = spawnSync(process.env.PYTHON || 'python3', args, { encoding: 'utf8' });
  mark = Date.now();
  if (r.status !== 0) throw new Error(`Spanner check failed for ${api}\n${r.stdout}${r.stderr}`);   // HTML + CSV report: spanner-reports/
}

module.exports = { checkSpanner };
