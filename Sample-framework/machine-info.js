#!/usr/bin/env node
/* Prints details of the machine the test runs on and writes machine_<id>.json (picked up by merge.js).
 *   node scripts/machine-info.js --id runner-0 --out reports
 * Also appends a table to the GitHub job summary when GITHUB_STEP_SUMMARY is set. Linux, macOS and Windows safe (fields that are not available show "n/a"). */
const fs = require('fs'), os = require('os'), cp = require('child_process');
const arg = (k, d) => { const i = process.argv.indexOf('--' + k); return i > 0 && process.argv[i + 1] ? process.argv[i + 1] : d; };
const id = arg('id', 'machine-0'), out = arg('out', '.');
const sh = (c) => { try { return cp.execSync(c, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 5000 }).trim(); } catch (e) { return 'n/a'; } };
const read = (f) => { try { return fs.readFileSync(f, 'utf8').trim(); } catch (e) { return 'n/a'; } };
const osRelease = (read('/etc/os-release').match(/^PRETTY_NAME="?([^"\n]+)"?/m) || [])[1] || `${os.type()} ${os.release()}`;
let diskFreeGB = 'n/a'; try { const s = fs.statfsSync('.'); diskFreeGB = +(s.bavail * s.bsize / 2 ** 30).toFixed(1); } catch (e) { /* old node */ }
const cpus = os.cpus() || [];
const info = {
  machine: id, hostname: os.hostname(), runnerName: process.env.RUNNER_NAME || 'n/a', runnerOS: process.env.RUNNER_OS || os.platform(), runnerArch: process.env.RUNNER_ARCH || os.arch(),
  image: [process.env.ImageOS, process.env.ImageVersion].filter(Boolean).join(' ') || 'n/a',
  os: osRelease, kernel: os.release(), cpuModel: cpus.length ? cpus[0].model.replace(/\s+/g, ' ').trim() : 'n/a', cores: cpus.length,
  memTotalMB: Math.round(os.totalmem() / 2 ** 20), memFreeMB: Math.round(os.freemem() / 2 ** 20), diskFreeGB,
  openFilesLimit: sh('ulimit -n'), ephemeralPorts: read('/proc/sys/net/ipv4/ip_local_port_range').replace(/\s+/, '-'),
  k6: sh('k6 version').split('\n')[0] || 'n/a', node: process.version, time: new Date().toISOString(),
};
fs.mkdirSync(out, { recursive: true });
fs.writeFileSync(`${out}/machine_${id}.json`, JSON.stringify(info, null, 2));
const rows = [['Machine id', id], ['Runner / host', `${info.runnerName} / ${info.hostname}`], ['Image', info.image], ['OS', `${info.os} (${info.runnerArch}, kernel ${info.kernel})`],
  ['CPU', `${info.cpuModel} x ${info.cores}`], ['Memory', `${info.memTotalMB} MB total, ${info.memFreeMB} MB free`], ['Disk free', `${info.diskFreeGB} GB`],
  ['Open files limit', info.openFilesLimit], ['Ephemeral ports', info.ephemeralPorts], ['k6', info.k6], ['Node', info.node]];
const w = Math.max(...rows.map((r) => r[0].length));
console.log(`\nMACHINE ${id}\n` + rows.map((r) => `  ${r[0].padEnd(w)} : ${r[1]}`).join('\n') + '\n');
if (process.env.GITHUB_STEP_SUMMARY) {
  try { fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, `### Machine ${id}\n\n| | |\n|:--|:--|\n${rows.map((r) => `| ${r[0]} | ${r[1]} |`).join('\n')}\n\n`); } catch (e) { /* ignore */ }
}
