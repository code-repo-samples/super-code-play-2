// Pincode redeem -> status -> unredeem (PUT, GET, DELETE), Basic auth, one unique CSV row (promo, programId) per iteration.
// Env: ENDPOINT (= {{Endpoint}}, for example https://host/pcservices/rest/v7), AUTH_USER, AUTH_PASS
//      UNREDEEM=false  skips the DELETE, so the redeemed rows stay in Spanner for a later check (reset the pins afterwards)
//      RECORD_CALLS=true  records the first calls of each VU for validate_spanner.py (see spanner-mapping-pincode.json)
import http from 'k6/http';
import { group } from 'k6';
import encoding from 'k6/encoding';
import { fw } from './framework.js';

export const options = fw.options({
  sla: JSON.parse(open('./sla_pincode.json')),
  data: open('./data/pins.csv'),
  dataMode: 'unique',
  onExhaust: 'abort',
});

const ENDPOINT = __ENV.ENDPOINT;
const UNREDEEM = (__ENV.UNREDEEM || 'true') !== 'false';
const headers = {
  'content-type': 'application/json',
  Authorization: 'Basic ' + encoding.b64encode(`${fw.cfg.authUser}:${fw.cfg.authPass}`),
};

export default function () {
  const row = fw.data.row();                                   // { promo, programId }
  const consumerId = fw.faker.uuid();
  const transactionId = fw.faker.uuid();
  const url = `${ENDPOINT}/pincodes/${row.promo}.json?consumerId=${consumerId}&transactionId=${transactionId}&programId=${row.programId}`;
  const query = { promo: row.promo, consumerId, transactionId, programId: row.programId };

  group('redeem', function () {
    const res = http.put(url, null, { headers, tags: { name: '01_Redeem' } });
    fw.record('PUT /pincodes/{promo}', res, { query });
    fw.verify(res, '01_Redeem', {
      'redeem: status is 200': (r) => r.status === 200,
      'redeem: status REDEEMED': (r) => r.json('status') === 'REDEEMED',
    });
  });

  group('status', function () {
    const res = http.get(url, { headers, tags: { name: '02_Status' } });
    fw.record('GET /pincodes/{promo}', res, { query });
    fw.verify(res, '02_Status', {
      'status: status is 200': (r) => r.status === 200,
      'status: REDEEMED': (r) => r.json('status') === 'REDEEMED',
    });
  });

  if (UNREDEEM) {
    group('unredeem', function () {
      const res = http.del(url, null, { headers, tags: { name: '03_Unredeem' } });
      fw.record('DELETE /pincodes/{promo}', res, { query });
      fw.verify(res, '03_Unredeem', { 'unredeem: status is 200': (r) => r.status === 200 });
    });
  }
}

export function handleSummary(data) {
  return fw.handleSummary(data);
}
