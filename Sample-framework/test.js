import http from 'k6/http';
import { group } from 'k6';
import { fw } from './framework.js';

// This script owns its SLA and its data. Scenarios (one per phase), thresholds and summary come from the SLA below.
export const options = fw.options({
  sla: JSON.parse(open('./sla.json')),
  // data: open('./data/users.csv'),   // optional CSV; leave out to use generated data
  dataMode: 'unique',                  // unique | random
  onExhaust: 'recycle',                // recycle | abort
});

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
    fw.verify(res, '02_CreateUser', {
      'create: status is 201': (r) => r.status === 201,
      'create: email echoed in body': (r) => r.body.includes(user.email),
    }, userId !== null);               // also fails (CORRELATION) when no id came back
  });
  if (!userId) return;                   // nothing to correlate, failure already recorded

  group('get user', function () {
    const res = http.get(`${BASE}/users/${userId}`, { headers, tags: { name: '03_GetUser' } });
    fw.verify(res, '03_GetUser', {
      'get: status is 200': (r) => r.status === 200,
      'get: body has same id': (r) => r.body.includes(userId),
    });
  });

  group('update user', function () {
    const newPhone = fw.faker.phone();
    const res = http.put(`${BASE}/users/${userId}`, JSON.stringify({ phone: newPhone }), { headers, tags: { name: '04_UpdateUser' } });
    fw.verify(res, '04_UpdateUser', {
      'update: status is 200': (r) => r.status === 200,
      'update: new phone in body': (r) => r.body.includes(newPhone),
    });
  });

  group('delete user', function () {
    const res = http.del(`${BASE}/users/${userId}`, null, { headers, tags: { name: '05_DeleteUser' } });
    fw.verify(res, '05_DeleteUser', {
      'delete: status is 204': (r) => r.status === 204,
    });
  });
}

export function handleSummary(data) {
  return fw.handleSummary(data);         // console summary + html + json (json feeds merge.js)
}
