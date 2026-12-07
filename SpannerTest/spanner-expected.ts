// Records what each API call should have written to Spanner, and saves it as expected.json for validate_spanner.py.
// Works in Playwright (TypeScript runs as is) or any Node test code. No dependencies.
//
//   const rec = new ExpectedRecorder();                       // one per worker; file defaults to expected-<pid>.json
//   const tx  = rec.begin('Create order', 'POST /orders', payload);
//   const res = await tx.call(() => request.post('/orders', { data: payload }));   // records start/end around the call
//   const id  = (await res.json()).id;
//   tx.insert('Orders', { OrderId: id }, {
//        CustomerId: '$payload.customerId',                   // value read from the payload by the validator
//        Status: 'NEW', CreatedAt: '$NOT_NULL' }, { commitTimestamp: 'CreatedAt' });
//   rec.save();                                              // call in afterAll
//
// Special values: '$NOT_NULL' '$NULL' '$ANY' '$REGEX:^abc' '$payload.path[0].x'  ('$$text' = literal "$text")
import * as fs from 'node:fs';

export type Expected = Record<string, unknown>;
export type Key = Record<string, unknown> | unknown[] | string | number;
export interface CheckOptions { commitTimestamp?: string; captureBefore?: boolean }
interface Check { table: string; operation: 'insert' | 'update' | 'upsert' | 'delete'; key?: Key; expected?: Expected; commitTimestamp?: string; captureBefore?: boolean }

export class Tx {
  readonly checks: Check[] = [];
  start?: string;
  end?: string;
  readonly name: string;
  readonly api: string;
  readonly payload?: unknown;
  readonly retrySeconds?: number;
  constructor(name: string, api: string, payload?: unknown, retrySeconds?: number) {
    this.name = name; this.api = api; this.payload = payload; this.retrySeconds = retrySeconds;
  }

  /** Wraps the API call and records its start and end time (used to prove a row belongs to this call). */
  async call<T>(fn: () => Promise<T>): Promise<T> {
    this.start = new Date().toISOString();
    try { return await fn(); } finally { this.end = new Date().toISOString(); }
  }
  private add(operation: Check['operation'], table: string, key: Key | undefined, expected?: Expected, o: CheckOptions = {}) {
    this.checks.push({ table, operation, key, expected, ...o });
    return this;
  }
  insert(table: string, key?: Key, expected: Expected = {}, o?: CheckOptions) { return this.add('insert', table, key, expected, o); }
  update(table: string, key?: Key, expected: Expected = {}, o?: CheckOptions) { return this.add('update', table, key, expected, o); }
  upsert(table: string, key?: Key, expected: Expected = {}, o?: CheckOptions) { return this.add('upsert', table, key, expected, o); }
  delete(table: string, key: Key) { return this.add('delete', table, key); }

  /** Maps columns to payload paths: fromPayload({ CustomerId: 'customer.id' }) -> { CustomerId: '$payload.customer.id' } */
  static fromPayload(map: Record<string, string>): Expected {
    return Object.fromEntries(Object.entries(map).map(([c, p]) => [c, '$payload' + (p.startsWith('[') ? '' : '.') + p]));
  }
  toJSON() {
    return { name: this.name, api: this.api, start: this.start, end: this.end, retrySeconds: this.retrySeconds, payload: this.payload, checks: this.checks };
  }
}

export class ExpectedRecorder {
  private txs: Tx[] = [];
  private file: string;
  constructor(file: string = process.env.EXPECTED_FILE ?? `expected-${process.pid}.json`) { this.file = file; }
  begin(name: string, api: string, payload?: unknown, retrySeconds?: number): Tx {
    const tx = new Tx(name, api, payload, retrySeconds);
    this.txs.push(tx);
    return tx;
  }
  save(): string {
    fs.writeFileSync(this.file, JSON.stringify({ version: 1, transactions: this.txs }, null, 2));
    return this.file;
  }
}

// ---------------------------------------------------------------------------------------------------------------
// Simple mode: record every call, let the mapping file (mapping.json) say which tables it writes.
//   const rec = new CallRecorder();                                   // writes records.json (RECORDS_FILE to change)
//   const res = await rec.call('POST /programs', { request: body }, () => request.post('/programs', { data: body }));
//   const programId = (await res.json()).id;
//   await rec.call('POST /releases', { request: rel, query: { programId } }, () => request.post(`/releases?programId=${programId}`, { data: rel }));
//   rec.save();      // afterAll; then run:  python validate_spanner.py --records records.json --mapping mapping.json ...
interface CallRecord { api: string; name: string; start: string; end: string; status?: number; request?: unknown; query?: unknown; response?: unknown }
export class CallRecorder {
  private records: CallRecord[] = [];
  private file: string;
  constructor(file: string = process.env.RECORDS_FILE ?? `records-${process.pid}.json`) { this.file = file; }
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  async call<T extends { json(): Promise<any>; status(): number }>(api: string, info: { request?: unknown; query?: unknown; name?: string }, send: () => Promise<T>): Promise<T> {
    const start = new Date().toISOString();
    const res = await send();
    const end = new Date().toISOString();
    let response: unknown;
    try { response = await res.json(); } catch { response = undefined; }
    this.records.push({ api, name: info.name ?? api, start, end, status: res.status(), request: info.request, query: info.query, response });
    return res;
  }
  save(): string {
    fs.writeFileSync(this.file, JSON.stringify({ records: this.records }, null, 2));
    return this.file;
  }
}
