#!/usr/bin/env bash
# Samples this machine's CPU and memory. Usage: monitor.sh <out.csv> [interval seconds]
out=$1
echo "timestamp,cpu_pct,mem_used_mb,mem_total_mb" > "$out"
first=1
# stdbuf keeps vmstat line-buffered so no samples are lost when it is stopped
stdbuf -oL vmstat -n "${2:-5}" | while read -r -a f; do
  [[ ${f[0]} =~ ^[0-9]+$ ]] || continue
  if [ "$first" ]; then first=; continue; fi   # first row is the average since boot
  cpu=$((100 - f[14] - f[15]))                 # 100 - idle - I/O wait
  mem=$(awk '/^MemTotal/{t=$2} /^MemAvailable/{a=$2} END{printf "%d,%d",(t-a)/1024,t/1024}' /proc/meminfo)
  echo "$(date -u +%FT%TZ),$cpu,$mem" >> "$out"
done
