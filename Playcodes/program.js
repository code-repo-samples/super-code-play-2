// Program create -> get (POST, GET) with a Cookie header.
// Env: PROGRAM_MGMT_SERVICE (= {{program-mgmt-service}}, for example https://host/api/program-mgmt), COOKIE (valid for the whole run)
//      RECORD_CALLS=true  records the first calls of each VU for validate_spanner.py (see spanner-mapping-pincode.json)
import http from 'k6/http';
import { group } from 'k6';
import { fw } from './framework.js';

export const options = fw.options({ sla: JSON.parse(open('./sla_program.json')) });

const SERVICE = __ENV.PROGRAM_MGMT_SERVICE;
const headers = { 'content-type': 'application/json', Cookie: __ENV.COOKIE || '' };
const DIGITS = '0123456789'.split('');

function day(offset) {                                          // YYYY-MM-DDT00:00:00.000Z, offset days from today
  return new Date(Date.now() + offset * 86400000).toISOString().slice(0, 10) + 'T00:00:00.000Z';
}

export default function () {
  const body = {
    programSummary: {
      name: `Promotion_${fw.faker.alphanum(6)}`, description: '', startDate: day(fw.faker.int(10, 60)), endDate: day(fw.faker.int(100, 365)),
      country: 'US', ownerGroup: '44444444-4444-4444-8444-000000000001', localStartTimezone: 'UTC', localEndTimezone: 'UTC',
    },
    codeDescriptor: {
      profanityCheckEnabled: false, luhnsChecksumEnabled: false, pointValue: 0, dictionaryIds: [], length: 10, prefix: '', maxCount: 10000,
      characterSet: { numbers: DIGITS.map((c) => ({ code: c, synonym: '', id: fw.faker.uuid(), checked: true })) },   // add the other sets from your Postman body
    },
  };
  let programId;

  group('create program', function () {
    const res = http.post(`${SERVICE}/programs`, JSON.stringify(body), { headers, tags: { name: '01_CreateProgram' } });
    fw.record('POST /programs', res, { request: body });
    programId = fw.extract(res, 'id');
    fw.verify(res, '01_CreateProgram', { 'create: status is 200/201': (r) => r.status === 200 || r.status === 201 }, programId !== null);
  });
  if (!programId) return;

  group('get program', function () {
    const res = http.get(`${SERVICE}/programs/${programId}`, { headers, tags: { name: '02_GetProgram' } });
    fw.record('GET /programs/{programId}', res, { query: { programId } });
    fw.verify(res, '02_GetProgram', {
      'get: status is 200': (r) => r.status === 200,
      'get: same id': (r) => r.body.includes(programId),
    });
  });
}

export function handleSummary(data) {
  return fw.handleSummary(data);
}
