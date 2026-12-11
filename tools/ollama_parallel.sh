#!/usr/bin/env bash
# Set how many questions Ollama serves at the same time (OLLAMA_NUM_PARALLEL) and restart it.
#   sudo tools/ollama_parallel.sh 1   -> queue: one answer at a time
#   sudo tools/ollama_parallel.sh 4   -> parallel: up to 4 answers at once
# Used to run S11 once per mode (decision D25). It writes a systemd drop-in, so it is easy to undo:
#   sudo rm /etc/systemd/system/ollama.service.d/parallel.conf && sudo systemctl daemon-reload && sudo systemctl restart ollama
set -euo pipefail
N="${1:?usage: sudo $0 <number of parallel answers, e.g. 1 or 4>}"
[[ "$N" =~ ^[0-9]+$ ]] || { echo "N must be a number"; exit 1; }
[[ $EUID -eq 0 ]] || { echo "run it with sudo"; exit 1; }
mkdir -p /etc/systemd/system/ollama.service.d
printf '[Service]\nEnvironment="OLLAMA_NUM_PARALLEL=%s"\n' "$N" > /etc/systemd/system/ollama.service.d/parallel.conf
systemctl daemon-reload
systemctl restart ollama
for _ in $(seq 1 60); do curl -sf http://127.0.0.1:11434/api/version >/dev/null && break; sleep 0.5; done
echo "Ollama restarted with OLLAMA_NUM_PARALLEL=$N"
systemctl show ollama --property=Environment
