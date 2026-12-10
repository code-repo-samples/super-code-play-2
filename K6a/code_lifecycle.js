/*
 * Codes Pincode / Code Lifecycle performance flow.
 *
 * Observed API patterns (verify exact request/query contract in your environment):
 *   POST   /pcservices/rest/v7/pincodes
 *   GET    /pcservices/rest/v7/pincodes/{code}.json
 *   PUT    /pcservices/rest/v7/pincodes/{code}.json   (redeem)
 *   DELETE /pcservices/rest/v7/pincodes/{code}.json   (unredeem)
 *
 * The same code, consumer, program and transaction relationship is preserved
 * through the lifecycle using context/template substitution.
 *
 * Run:
 *   k6 run --out json=results/code-raw.json code_lifecycle.js
 */

import { group } from "k6";
import http from "k6/http";
import { Counter, Trend, Rate } from "k6/metrics";
import { SharedArray } from "k6/data";
import { execution } from "k6/execution";
import {
  loadConfig, requestStep, recordTransaction, pickCsvRecord,
  makeRunContext, finishSummary, initializePhase,
} from "./framework.js";

const cfg = loadConfig("./config/code_lifecycle.json");
const run = makeRunContext("code-lifecycle", cfg);

const txDuration = new Trend("business_transaction_duration", true);
const txTotal = new Counter("business_transaction_total");
const txPass = new Counter("business_transaction_pass");
const txFail = new Counter("business_transaction_fail");
const txApiFail = new Counter("business_transaction_api_fail");
const txSlaFail = new Counter("business_transaction_sla_fail");
const txFunctionalFail = new Counter("business_transaction_functional_fail");
const txRate = new Rate("business_transaction_failure_rate");
const apiDuration = new Trend("api_request_duration", true);
const apiTotal = new Counter("api_request_total");
const apiFail = new Counter("api_request_fail");

const csvRows = new SharedArray("code lifecycle CSV data", () => pickCsvRecord(cfg.csv));

export const options = {
  scenarios: run.scenarios,
  thresholds: cfg.thresholds || {},
  summaryTrendStats: ["min", "max", "avg", "med", "p(90)", "p(95)", "p(99)"],
  tags: { workflow: "code_lifecycle", run_id: run.runId, worker_id: run.workerId },
};

export function setup() {
  return { startedEpochMs: Date.now(), runId: run.runId, workerId: run.workerId };
}

export function runCodeLifecycle() {
  const phase = execution.scenario.name;
  initializePhase(phase, run, cfg);

  const context = {
    ...run.context,
    ...csvRows[Math.floor(Math.random() * csvRows.length)],
  };
  const start = Date.now();
  let ok = true;
  let apiFailed = false;
  let reason = "";

  group(`phase=${phase} transaction=Code Lifecycle`, () => {
    for (const step of cfg.transaction.steps) {
      const result = requestStep(http, step, context, {
        baseUrl: run.baseUrl,
        headers: run.headers,
        phase,
        workflow: "code_lifecycle",
        runId: run.runId,
        workerId: run.workerId,
        apiDuration,
        apiTotal,
        apiFail,
      });
      if (!result.ok) {
        ok = false;
        apiFailed = true;
        reason = `Lifecycle step failed: ${step.name}`;
        break;
      }
    }
  });

  recordTransaction({
    name: "Code Lifecycle", phase, elapsed: Date.now() - start,
    slaMs: Number(cfg.transaction.slaMs || cfg.defaultSlaMs || 0),
    ok, apiFailed, reason,
    runId: run.runId, workerId: run.workerId,
    txDuration, txTotal, txPass, txFail, txApiFail,
    txSlaFail, txFunctionalFail, txRate,
  });
}

export function handleSummary(data) {
  return finishSummary({
    data, cfg, run, workflow: "Code Lifecycle",
    outputPrefix: "results/code-lifecycle",
  });
}
