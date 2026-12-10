/*
 * Codes Program Lifecycle performance flow.
 *
 * Flow:
 *   Program -> Promotion -> Release -> Lots -> Batch -> Dispatch Batch
 *
 * Confirmed relationship rules:
 * - Release request includes programId; one Program can have multiple Releases.
 * - Lot request includes programId, promotionId and releaseId.
 * - Batch request includes programId and releaseId; one Batch may contain many Lots.
 * - Dispatch is called once per Batch and does not receive Lot IDs.
 *
 * API endpoint paths and bodies not confirmed in the supplied contract are
 * deliberately externalized to config/program_lifecycle.json.
 *
 * Run:
 *   k6 run --out json=results/program-raw.json program_lifecycle.js
 *
 * Environment:
 *   BASE_URL, API_TOKEN or API_BASIC_AUTH, RUN_ID, WORKER_ID, ENVIRONMENT
 */

import { group, check, sleep } from "k6";
import http from "k6/http";
import { Counter, Trend, Rate } from "k6/metrics";
import { SharedArray } from "k6/data";
import { execution } from "k6/execution";
import {
  loadConfig, requestStep, recordTransaction, pickCsvRecord,
  makeRunContext, finishSummary, initializePhase, transactionNames,
} from "./framework.js";

const cfg = loadConfig("./config/program_lifecycle.json");
const run = makeRunContext("program-lifecycle", cfg);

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

const csvRows = new SharedArray("program lifecycle CSV data", () => pickCsvRecord(cfg.csv));
const names = transactionNames(cfg.transactions);

export const options = {
  scenarios: run.scenarios,
  thresholds: cfg.thresholds || {},
  summaryTrendStats: ["min", "max", "avg", "med", "p(90)", "p(95)", "p(99)"],
  tags: { workflow: "program_lifecycle", run_id: run.runId, worker_id: run.workerId },
};

export function setup() {
  return { startedEpochMs: Date.now(), runId: run.runId, workerId: run.workerId };
}

/*
 * One iteration is one business transaction chain. The configured phase
 * scenario selects a weighted transaction. Keep transactions independently
 * measurable so phase-wise tables can be produced from the tagged Trend data.
 */
export function runProgramLifecycle() {
  const phase = execution.scenario.name;
  initializePhase(phase, run, cfg);
  const selected = run.selectTransaction(cfg.transactions);
  if (!selected) return;

  const context = {
    ...run.context,
    ...csvRows[Math.floor(Math.random() * csvRows.length)],
    programId: "", promotionId: "", releaseId: "", lotId: "", batchId: "",
  };

  const start = Date.now();
  let ok = true;
  let apiFailed = false;
  let functionalReason = "";
  let transaction = selected.name;

  group(`phase=${phase} transaction=${transaction}`, () => {
    for (const step of selected.steps) {
      const result = requestStep(http, step, context, {
        baseUrl: run.baseUrl,
        headers: run.headers,
        phase,
        workflow: "program_lifecycle",
        runId: run.runId,
        workerId: run.workerId,
        apiDuration,
        apiTotal,
        apiFail,
      });
      if (!result.ok) {
        ok = false;
        apiFailed = true;
        functionalReason = `Prerequisite/API step failed: ${step.name}`;
        break; // Do not execute dependent operations after a failed prerequisite.
      }
    }
  });

  const elapsed = Date.now() - start;
  recordTransaction({
    name: transaction, phase, elapsed,
    slaMs: Number(selected.slaMs || cfg.defaultSlaMs || 0),
    ok, apiFailed, reason: functionalReason,
    runId: run.runId, workerId: run.workerId,
    txDuration, txTotal, txPass, txFail, txApiFail,
    txSlaFail, txFunctionalFail, txRate,
  });
}

export function handleSummary(data) {
  return finishSummary({
    data, cfg, run, workflow: "Program Lifecycle",
    outputPrefix: "results/program-lifecycle",
  });
}
