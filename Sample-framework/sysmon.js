#!/usr/bin/env node
/* CPU / memory / network sampler for the whole test duration (Linux, reads /proc).
 *   node scripts/sysmon.js --id runner-0 --out reports [--interval 2] &      then  kill -TERM <pid>   when the test ends
 * Writes sysmon_<id>.csv (one row per sample) and, on SIGTERM/SIGINT, sysmon_<id>.json (summary used by merge.js).
 * k6 CPU is the share of the WHOLE machine used by processes named "k6". */
const fs = require('fs'), os = require('os');
const arg = (k, d) => { const i = process.argv.indexOf('--' + k); return i > 0 && process.argv[i + 1] ? process.argv[i + 1] : d; };
const id = arg('id', 'machine-0'), out = arg('out', '.'), interval = Math.max(0.5, parseFloat(arg('interval', '2')));
fs.mkdirSync(out, { recursive: true });
const csv = `${out}/sysmon_${id}.csv`, sum = `${out}/sysmon_${id}.json`;
const cores = os.cpus().length || 1, CLK = 100, PAGE = 4096;
const read = (f) => { try { return fs.readFileSync(f, 'utf8'); } catch (e) { return ''; } };
const cpuNow = () => { const v = read('/proc/stat').split('\n')[0].trim().split(/\s+/).slice(1).map(Number); return v.length > 4 ? { idle: v[3] + (v[4] || 0), total: v.reduce((a, b) => a + b, 0) } : null; };
const mem = () => { const t = {}; read('/proc/meminfo').split('\n').forEach((l) => { const m = /^(\w+):\s+(\d+)/.exec(l); if (m) t[m[1]] = +m[2]; }); return { total: (t.MemTotal || 0) / 1024, used: ((t.MemTotal || 0) - (t.MemAvailable || t.MemFree || 0)) / 1024 }; };
const net = () => { let rx = 0, tx = 0; read('/proc/net/dev').split('\n').slice(2).forEach((l) => { const [n, r] = l.split(':'); if (!r || n.trim() === 'lo') return; const f = r.trim().split(/\s+/).map(Number); rx += f[0] || 0; tx += f[8] || 0; }); return { rx, tx }; };
const k6 = () => { let ticks = 0, rss = 0; let ds = []; try { ds = fs.readdirSync('/proc').filter((d) => /^\d+$/.test(d)); } catch (e) { /* none */ }
  ds.forEach((d) => { if (!/^k6/.test(read(`/proc/${d}/comm`).trim())) return; const st = read(`/proc/${d}/stat`); const i = st.lastIndexOf(')'); const f = st.slice(i + 2).split(' ');
    ticks += (+f[11] || 0) + (+f[12] || 0); rss += (+(read(`/proc/${d}/statm`).split(' ')[1]) || 0) * PAGE / 2 ** 20; }); return { ticks, rss }; };

const rows = []; let prev = { t: Date.now(), cpu: cpuNow(), net: net(), k6: k6() }; const t0 = Date.now();
fs.writeFileSync(csv, 'elapsed_s,cpu_pct,mem_used_mb,mem_pct,load1,k6_cpu_pct,k6_rss_mb,net_rx_mbps,net_tx_mbps\n');
function sample() {
  const now = { t: Date.now(), cpu: cpuNow(), net: net(), k6: k6() }, dt = (now.t - prev.t) / 1000 || interval, m = mem();
  const dTot = now.cpu && prev.cpu ? now.cpu.total - prev.cpu.total : 0, dIdle = now.cpu && prev.cpu ? now.cpu.idle - prev.cpu.idle : 0;
  const r = {
    elapsed: (now.t - t0) / 1000, cpu: dTot > 0 ? 100 * (1 - dIdle / dTot) : 0, memMB: m.used, memPct: m.total ? 100 * m.used / m.total : 0, load1: +(read('/proc/loadavg').split(' ')[0]) || 0,
    k6cpu: Math.min(100, Math.max(0, (now.k6.ticks - prev.k6.ticks) / CLK / dt / cores * 100)), k6rss: now.k6.rss,
    rx: Math.max(0, (now.net.rx - prev.net.rx) * 8 / dt / 1e6), tx: Math.max(0, (now.net.tx - prev.net.tx) * 8 / dt / 1e6), memTotalMB: m.total,
  };
  rows.push(r); prev = now;
  fs.appendFileSync(csv, [r.elapsed.toFixed(1), r.cpu.toFixed(1), r.memMB.toFixed(0), r.memPct.toFixed(1), r.load1, r.k6cpu.toFixed(1), r.k6rss.toFixed(0), r.rx.toFixed(2), r.tx.toFixed(2)].join(',') + '\n');
}
const col = (k) => rows.map((r) => r[k]), avg = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : 0), max = (a) => (a.length ? Math.max(...a) : 0);
const p95 = (a) => { if (!a.length) return 0; const s = a.slice().sort((x, y) => x - y); return s[Math.min(s.length - 1, Math.ceil(0.95 * s.length) - 1)]; };
function finish() {
  clearInterval(timer);
  if (Date.now() - prev.t > 300) sample();
  const memTotal = rows.length ? rows[0].memTotalMB : 0;
  const s = { machine: id, intervalSec: interval, samples: rows.length, durationSec: +((Date.now() - t0) / 1000).toFixed(1), cores, memTotalMB: Math.round(memTotal),
    cpuAvg: avg(col('cpu')), cpuP95: p95(col('cpu')), cpuMax: max(col('cpu')), memAvgMB: avg(col('memMB')), memMaxMB: max(col('memMB')), memMaxPct: max(col('memPct')),
    k6CpuAvg: avg(col('k6cpu')), k6CpuMax: max(col('k6cpu')), k6RssMaxMB: max(col('k6rss')), loadMax: max(col('load1')),
    netRxPeakMbps: max(col('rx')), netTxPeakMbps: max(col('tx')), netRxAvgMbps: avg(col('rx')), netTxAvgMbps: avg(col('tx')) };
  s.pressure = s.cpuP95 >= 85 || s.memMaxPct >= 90;
  fs.writeFileSync(sum, JSON.stringify(s, null, 2));
  console.log(`[sysmon ${id}] ${s.samples} samples over ${s.durationSec}s: CPU avg ${s.cpuAvg.toFixed(1)}% p95 ${s.cpuP95.toFixed(1)}% max ${s.cpuMax.toFixed(1)}%, memory max ${Math.round(s.memMaxMB)} MB (${s.memMaxPct.toFixed(0)}%), k6 CPU avg ${s.k6CpuAvg.toFixed(1)}% max ${s.k6CpuMax.toFixed(1)}%, k6 RSS max ${Math.round(s.k6RssMaxMB)} MB${s.pressure ? '  ** load generator pressure **' : ''}`);
  process.exit(0);
}
const timer = setInterval(sample, interval * 1000);
process.on('SIGTERM', finish); process.on('SIGINT', finish);
console.log(`[sysmon ${id}] sampling every ${interval}s into ${csv}`);
