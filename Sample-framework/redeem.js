// Redeem -> status -> unredeem, with Basic auth.
//   code            : from data/codes.csv, unique for the whole execution (across phases and runners); the run aborts when the codes run out
//   consumerId/txnId: generated per iteration, always unique
// Env: BASE_URL, AUTH_USER, AUTH_PASS   (in the workflow: MIX_<ENV>_BASE_URL, MIX_<ENV>_AUTH_USER, MIX_<ENV>_AUTH_PASS)
import http from 'k6/http';
import { group } from 'k6';
import encoding from 'k6/encoding';
import { fw } from './framework.js';

export const options = fw.options({
  sla: JSON.parse(open('./sla_redeem.json')),
  data: open('./data/codes.csv'),      // column: code
  dataMode: 'unique',
  onExhaust: 'abort',                  // never reuse a code
});

// ---- change the URLs here --------------------------------------------------------------------------------
const REDEEM_URL   = (c, t) => `${fw.baseUrl}/consumers/${c}/transactions/${t}/redeem`;   // PUT
const STATUS_URL   = (c, t) => `${fw.baseUrl}/consumers/${c}/transactions/${t}`;          // GET
const UNREDEEM_URL = (c, t) => `${fw.baseUrl}/consumers/${c}/transactions/${t}/redeem`;   // DELETE
const EXPECT = { redeemed: 'REDEEMED', status: 'REDEEMED', unredeemed: 'UNREDEEMED' };    // text to find in each response body
// -----------------------------------------------------------------------------------------------------------

const AUTH = 'Basic ' + encoding.b64encode(`${fw.cfg.authUser}:${fw.cfg.authPass}`);
const headers = { Authorization: AUTH, 'Content-Type': 'application/json' };

export default function () {
  const code = fw.data.row().code;            // unique csv row
  const consumerId = fw.faker.uuid();         // unique every iteration
  const txnId = fw.faker.uuid();
  const ids = { consumerId, txnId };

  let ok = true;

  group('redeem', function () {
    const res = http.put(REDEEM_URL(consumerId, txnId), JSON.stringify({ code, consumerId, transactionId: txnId }), { headers, tags: { name: '01_Redeem' } });
    ok = fw.verify(res, '01_Redeem', {
      'redeem: status is 200': (r) => r.status === 200,
      [`redeem: body has ${EXPECT.redeemed}`]: (r) => (r.body || '').includes(EXPECT.redeemed),
    });
  });
  if (!ok) return;                            // failure is logged with the response; nothing to check or unredeem

  group('status', function () {
    const res = http.get(STATUS_URL(consumerId, txnId), { headers, tags: { name: '02_GetStatus' } });
    ok = fw.verify(res, '02_GetStatus', {
      'status: status is 200': (r) => r.status === 200,
      [`status: body has ${EXPECT.status}`]: (r) => (r.body || '').includes(EXPECT.status),
    });
  });

  group('unredeem', function () {            // runs even when the status check failed, so the redemption is cleaned up
    const res = http.del(UNREDEEM_URL(consumerId, txnId), null, { headers, tags: { name: '03_Unredeem' } });
    fw.verify(res, '03_Unredeem', {
      'unredeem: status is 200': (r) => r.status === 200,
      [`unredeem: body has ${EXPECT.unredeemed}`]: (r) => (r.body || '').includes(EXPECT.unredeemed),
    });
  });
}

export function handleSummary(data) {
  return fw.handleSummary(data);
}
