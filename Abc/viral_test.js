import { check } from 'k6';
import { ROLLBACK, request, redeem, race, rollback, wrongUserRollback, status, won } from './common.js';
export { options } from './common.js';

export default function () {
  const a = request(__ENV.CODE); // new user every iteration
  const again = () => request(a.code, a.consumerId);
  const roll = Math.random();

  if (roll < 0.05) return race(a, again()); // same user, parallel requests
  if (!won(redeem(a))) return; // normal once the limit is reached

  check(redeem(again()), { 'same user rejected': (r) => !won(r) });
  if (roll < 0.1) wrongUserRollback(a);

  if (Math.random() < ROLLBACK) {
    if (!check(rollback(a), { 'rolled back': (r) => r.status < 300 })) return;
    status(a, false);
    redeem(again()); // may lose the freed slot to another user near the limit
  } else {
    status(a, true);
  }
}
