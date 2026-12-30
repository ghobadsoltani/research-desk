#!/usr/bin/env bash
# Cloud runner loop: one GitHub Actions job performs several research cycles
# spaced by INTERVAL_SECONDS (default 1800 = every 30 minutes).
#
# Why: GitHub's cron scheduler can delay or skip a scheduled trigger, mostly at
# :00 and :30. Running 11 cycles inside one job (about 5 hours, under the 6h
# job limit) while the workflow schedule fires every 10 minutes at off-peak
# minutes means a fresh trigger is almost always queued to start the next job
# right after this one ends. Each successful cycle commits its own data.
set -u

cycles="${CYCLES:-11}"
interval="${INTERVAL_SECONDS:-1800}"
case "$cycles" in (*[!0-9]*|'') echo "invalid CYCLES=$cycles"; exit 2;; esac
case "$interval" in (*[!0-9]*|'') echo "invalid INTERVAL_SECONDS=$interval"; exit 2;; esac
if [ "$cycles" -lt 1 ]; then cycles=1; fi
if [ "$interval" -lt 1 ]; then interval=1; fi

git config user.name "research-desk-bot"
git config user.email "research-desk-bot@users.noreply.github.com"

ok_count=0
for ((i = 1; i <= cycles; i++)); do
  cycle_start=$(date +%s)
  echo "=== research cycle ${i}/${cycles} start $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="

  if python -m phase1.cli run-once; then
    ok_count=$((ok_count + 1))
    git add data
    if git diff --cached --quiet; then
      echo "no data changes this cycle"
    else
      git commit -m "data: research run $(date -u +%Y%m%dT%H%M%SZ)"
      pushed=0
      for attempt in 1 2 3; do
        if git push; then
          pushed=1
          break
        fi
        echo "push failed (attempt ${attempt}); rebasing on origin/main"
        git pull --rebase --autostash origin main || true
        sleep 5
      done
      if [ "$pushed" -ne 1 ]; then
        echo "WARNING: could not push data for this cycle; retrying next cycle"
      fi
    fi
  else
    echo "cycle failed; next cycle will try again"
  fi

  if [ "$i" -lt "$cycles" ]; then
    now=$(date +%s)
    elapsed=$((now - cycle_start))
    wait=$((interval - elapsed))
    if [ "$wait" -lt 1 ]; then wait=1; fi
    echo "sleeping ${wait}s until next cycle"
    sleep "$wait"
  fi
done

echo "finished ${ok_count}/${cycles} successful cycles"
if [ "$ok_count" -eq 0 ]; then
  exit 1
fi
