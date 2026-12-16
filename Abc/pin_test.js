import exec from 'k6/execution';
import { check } from 'k6';
import { SharedArray } from 'k6/data';
import { ROLLBACK, request, redeem, race, rollback, wrongUserRollback, status, won } from './common.js';
export { options } from './common.js';

// codes.csv: header "code", then one unused PIN per line
const codes = new SharedArray('codes', () =>
  open('./codes.csv').split('\n').slice(1).map((s) => s.trim()).filter(Boolean));

export default function () {
  const i = Number(__ENV.OFFSET || 0) + exec.scenario.iterationInTest;
  if (i >= codes.length) exec.test.abort('Ran out of unused PINs');
  const a = request(codes[i]);
  const roll = Math.random();

  if (roll < 0.05) return race(a, request(a.code)); // two users, same instant
  if (!won(redeem(a))) return;

  const second = redeem(request(a.code));
  check(second, { 'second user rejected': (r) => !won(r) });
  if (roll < 0.1) wrongUserRollback(a);

  if (Math.random() < ROLLBACK) {
    if (!check(rollback(a), { 'rolled back': (r) => r.status < 300 })) return;
    status(a, false);
    const b = request(a.code);
    check(redeem(b), { 'redeemable after rollback': won });
  } else {
    status(a, true);
  }
}
