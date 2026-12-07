// Normal Playwright API tests. After a call, one extra line checks Spanner.   Run:  npx playwright test
// Env: ENDPOINT, PROGRAM_MGMT_SERVICE, COOKIE, AUTH_USER, AUTH_PASS  +  SPANNER_PROJECT / SPANNER_INSTANCE / SPANNER_DATABASE  (or FAKE_DB for a dry run)
const { test, expect } = require('@playwright/test');
const { randomUUID } = require('node:crypto');
const { checkSpanner } = require('./spanner');

test('program: create and read back', async ({ request }) => {
  const headers = { 'content-type': 'application/json', Cookie: process.env.COOKIE || '' };
  const body = {
    programSummary: { name: `Promotion_${randomUUID().slice(0, 6)}`, description: '', startDate: '2027-01-18T00:00:00.000Z', endDate: '2027-07-01T00:00:00.000Z',
      country: 'US', ownerGroup: '44444444-4444-4444-8444-000000000001', localStartTimezone: 'UTC', localEndTimezone: 'UTC' },
    codeDescriptor: { profanityCheckEnabled: false, luhnsChecksumEnabled: false, pointValue: 0, dictionaryIds: [], length: 10, prefix: '', maxCount: 10000 },
  };

  const create = await request.post(`${process.env.PROGRAM_MGMT_SERVICE}/programs`, { data: body, headers });
  expect(create.status()).toBeLessThan(300);
  await checkSpanner('POST /programs', create, { request: body });                       // is it in the Program table, with what we sent?

  const programId = (await create.json()).id;
  const get = await request.get(`${process.env.PROGRAM_MGMT_SERVICE}/programs/${programId}`, { headers });
  expect(get.status()).toBe(200);
  await checkSpanner('GET /programs/{programId}', get, { query: { programId } });        // does the GET reply equal the table?
});

test('pincode: redeem, status, unredeem', async ({ request }) => {
  const promo = process.env.PROMO || 'PIN0000001';                                       // normally a row of your CSV
  const params = { consumerId: randomUUID(), transactionId: randomUUID(), programId: process.env.PROGRAM_ID || '11111111-2222-4333-8444-555555555555' };
  const query = { ...params, promo };                                                    // values the mapping can refer to as $query.x
  const url = `${process.env.ENDPOINT}/pincodes/${promo}.json`;
  const headers = { Authorization: 'Basic ' + Buffer.from(`${process.env.AUTH_USER || ''}:${process.env.AUTH_PASS || ''}`).toString('base64') };

  const put = await request.put(url, { params, headers });
  expect(put.status()).toBe(200);
  expect((await put.json()).status).toBe('REDEEMED');
  await checkSpanner('PUT /pincodes/{promo}', put, { query });

  const get = await request.get(url, { params, headers });
  expect((await get.json()).status).toBe('REDEEMED');
  await checkSpanner('GET /pincodes/{promo}', get, { query });

  const del = await request.delete(url, { params, headers });
  expect(del.status()).toBe(200);
  await checkSpanner('DELETE /pincodes/{promo}', del, { query });
});
