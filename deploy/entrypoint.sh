#!/usr/bin/env bash
# Run `phase1.cli run-once` forever, every RUN_INTERVAL_S seconds (default 900 = 15 min).
# One failed run never stops the loop; the next tick tries again.
set -u

INTERVAL="${RUN_INTERVAL_S:-900}"
LOG_DIR="/app/data/state"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/scheduler.log"
CONFIG_TMP="/tmp/research-desk-config.yaml"

# Build a container config once: the LLM stays off unless OLLAMA is reachable
# from here (OLLAMA_BASE_URL is set and LLM_ENABLED=true).
python - "$CONFIG_TMP" <<'PY'
import os, sys, yaml
src = "/app/config.yaml"
cfg = yaml.safe_load(open(src, encoding="utf-8")) or {}
llm = cfg.setdefault("llm", {})
if os.environ.get("LLM_ENABLED", "false").lower() == "true" and os.environ.get("OLLAMA_BASE_URL"):
    llm["enabled"] = True
    llm["base_url"] = os.environ["OLLAMA_BASE_URL"]
    if os.environ.get("LLM_MODEL"):
        llm["model"] = os.environ["LLM_MODEL"]
else:
    llm["enabled"] = False
yaml.safe_dump(cfg, open(sys.argv[1], "w", encoding="utf-8"), allow_unicode=True, sort_keys=False)
PY
export RESEARCH_DESK_CONFIG="$CONFIG_TMP"

log() { echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] $*" >> "$LOG_FILE"; }

log "scheduler started; interval=${INTERVAL}s; config=${RESEARCH_DESK_CONFIG}"
while true; do
  log "run-once start"
  if python -m phase1.cli run-once >> "$LOG_FILE" 2>&1; then
    log "run-once ok"
  else
    code=$?
    log "run-once failed exit=${code} (will retry next tick)"
  fi
  sleep "$INTERVAL"
done
