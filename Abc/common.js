import http from 'k6/http';
import encoding from 'k6/encoding';
import { check } from 'k6';
import { uuidv4 } from 'https://jslib.k6.io/k6-utils/1.4.0/index.js';

const URL = __ENV.BASE_URL + '/redeem'; // CHANGE to your path
const RATE = Number(__ENV.RATE || 100);
export const ROLLBACK = Number(__ENV.ROLLBACK || 0.1); // use 0 for limit tests

export const options = {
  scenarios: { load: {
    executor: 'constant-arrival-rate', rate: RATE, timeUnit: '1s',
    duration: __ENV.DURATION || '5m', preAllocatedVUs: RATE, maxVUs: RATE * 5,
  } },
  thresholds: {
    checks: ['rate==1'],
    'http_req_duration{name:PUT}': ['p(95)<1000'],
    dropped_iterations: ['count==0'],
  },
};

const headers = {
  Authorization: 'Basic ' + encoding.b64encode(`${__ENV.API_USER}:${__ENV.API_PASS}`),
  'Content-Type': 'application/json',
};
const params = (name) => ({ headers, tags: { name }, timeout: '30s' });

export const request = (code, consumerId = uuidv4()) =>
  ({ code, consumerId, transactionId: uuidv4() });

export function won(res) {
  try { return res.status === 200 && res.json('redeemed') === true; } catch (e) { return false; }
}
function record(op, b, res) {
  console.log(`TXN|${op}|${b.transactionId}|${res.status}|${won(res)}|END`);
  check(res, { 'no server or auth error': (r) => [200, 400, 409, 422].includes(r.status) });
  return res;
}
export const redeem = (b) => record('PUT', b, http.put(URL, JSON.stringify(b), params('PUT')));

export function race(a, b) {
  const res = http.batch([a, b].map((x) => ['PUT', URL, JSON.stringify(x), params('PUT')]));
  record('PUT', a, res[0]);
  record('PUT', b, res[1]);
  check(res, { 'at most one winner': (r) => r.filter(won).length <= 1 });
}
export const rollback = (b) =>
  record('DELETE', b, http.del(URL, JSON.stringify(b), params('DELETE')));

export function wrongUserRollback(b) {
  const bad = { ...b, consumerId: uuidv4() };
  const res = http.del(URL, JSON.stringify(bad), params('DELETE'));
  check(res, { 'wrong user cannot roll back': (r) => r.status >= 400 && r.status < 500 });
}
export function status(b, expected) {
  const res = http.get(`${URL}?code=${encodeURIComponent(b.code)}&consumerId=${b.consumerId}&transactionId=${b.transactionId}`, params('GET'));
  check(res, { 'GET matches': () => won(res) === expected });
}
