import http from 'k6/http';
import { check, group } from 'k6';
import { fw } from './framework.js';

// scenarios (one per phase), SLA thresholds and summary settings all come from sla.json via the framework
export const options = fw.options();

export default function () {
  const BASE = fw.baseUrl;
  const user = fw.data.row();            // unique / random row (csv or generated)
  const headers = fw.auth.headers();     // bearer token; login is handled + reported as 01_Login
  if (!headers) return;

  let userId;

  group('create user', function () {
    const payload = JSON.stringify({
      firstName: user.firstName,
      lastName: user.lastName,
      email: user.email,
      phone: user.phone,
      address: user.address,
    });
    const res = http.post(`${BASE}/users`, payload, { headers, tags: { name: '02_CreateUser' } });

    userId = fw.extract(res, 'id');      // correlation: id returned here is used by the next calls
    const ok = check(res, {
      'create: status is 201': (r) => r.status === 201,
      'create: email echoed in body': (r) => r.body.includes(user.email),
    });
    fw.track(res, '02_CreateUser', ok);
  });
  if (!userId) return;                   // nothing to correlate, failure already recorded

  group('get user', function () {
    const res = http.get(`${BASE}/users/${userId}`, { headers, tags: { name: '03_GetUser' } });
    const ok = check(res, {
      'get: status is 200': (r) => r.status === 200,
      'get: body has same id': (r) => r.body.includes(userId),
    });
    fw.track(res, '03_GetUser', ok);
  });

  group('update user', function () {
    const newPhone = fw.faker.phone();
    const res = http.put(`${BASE}/users/${userId}`, JSON.stringify({ phone: newPhone }), { headers, tags: { name: '04_UpdateUser' } });
    const ok = check(res, {
      'update: status is 200': (r) => r.status === 200,
      'update: new phone in body': (r) => r.body.includes(newPhone),
    });
    fw.track(res, '04_UpdateUser', ok);
  });

  group('delete user', function () {
    const res = http.del(`${BASE}/users/${userId}`, null, { headers, tags: { name: '05_DeleteUser' } });
    const ok = check(res, {
      'delete: status is 204': (r) => r.status === 204,
    });
    fw.track(res, '05_DeleteUser', ok);
  });
}

export function handleSummary(data) {
  return fw.handleSummary(data);         // console summary + html + json (json feeds merge.js)
}
