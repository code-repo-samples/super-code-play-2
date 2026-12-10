/*
 * Optional Node.js multi-worker raw JSON merger.
 *
 * Usage:
 *   node merge_reports.js --input worker-a/results --input worker-b/results --output merged
 *
 * This utility is optional. Ordinary one-machine execution is k6-native and
 * produces its report from handleSummary(). Multi-worker percentile merging
 * requires raw JSONL from every worker and recomputes percentiles from samples.
 */
"use strict";
const fs = require("node:fs");
const path = require("node:path");

function args(argv) {
  /** Parse repeated input directories and output directory. */
  const result = { inputs: [], output: "merged" };
  for (let i = 2; i < argv.length; i += 1) {
    if (argv[i] === "--input") result.inputs.push(argv[++i]);
    else if (argv[i] === "--output") result.output = argv[++i];
    else throw new Error(`Unexpected argument ${argv[i]}`);
  }
  if (!result.inputs.length) throw new Error("Supply at least one --input directory.");
  return result;
}
function readLines(file) {
  /** Read JSONL points, ignoring incomplete final lines after abrupt termination. */
  if (!fs.existsSync(file)) return [];
  return fs.readFileSync(file, "utf8").split(/\r?\n/).filter(Boolean).flatMap((line) => {
    try { return [JSON.parse(line)]; } catch (_) { return []; }
  });
}
function percentile(values, p) {
  /** Calculate nearest-rank percentile from all worker observations. */
  if (!values.length) return null;
  const sorted = [...values].sort((a,b) => a-b);
  return sorted[Math.max(0, Math.ceil(p * sorted.length) - 1)];
}
function main() {
  /** Merge timestamped k6 points and write raw combined artifact plus run status. */
  const options = args(process.argv);
  const points = [];
  const workers = [];
  let complete = true;
  for (const input of options.inputs) {
    const dir = path.resolve(input);
    const raw = readLines(path.join(dir, "raw.jsonl"));
    const summaryExists = fs.existsSync(path.join(dir, "summary.json"));
    if (!summaryExists) complete = false;
    workers.push({ directory: dir, rawPoints: raw.length, summaryPresent: summaryExists });
    points.push(...raw);
  }
  const grouped = new Map();
  for (const point of points) {
    const metric = point.metric || "";
    if (metric !== "business_transaction_duration") continue;
    const tags = point.data && point.data.tags ? point.data.tags : {};
    const key = `${tags.phase || "unknown"}|${tags.transaction || "unknown"}`;
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key).push(Number(point.data.value));
  }
  const rows = [...grouped.entries()].map(([key, values]) => ({
    phase: key.split("|")[0], transaction: key.split("|")[1],
    total: values.length, min: Math.min(...values),
    max: Math.max(...values), avg: values.reduce((a,b)=>a+b,0)/values.length,
    p90: percentile(values, 0.90), p95: percentile(values, 0.95),
  }));
  fs.mkdirSync(options.output, { recursive: true });
  fs.writeFileSync(path.join(options.output, "combined-raw.jsonl"), points.map((p)=>JSON.stringify(p)).join("\n"));
  fs.writeFileSync(path.join(options.output, "combined-summary.json"), JSON.stringify({
    status: complete ? "COMPLETED" : "PARTIAL / INTERRUPTED",
    workers, rawPointCount: points.length, transactionRows: rows,
    note: "Percentiles recomputed from all raw samples; do not average worker percentiles."
  }, null, 2));
  console.log(`Merged ${workers.length} workers and ${points.length} raw points. Status: ${complete ? "COMPLETED" : "PARTIAL / INTERRUPTED"}`);
}
try { main(); } catch (error) { console.error(error.message); process.exitCode = 1; }
