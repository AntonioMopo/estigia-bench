#!/bin/bash
# Double-click to open Estigia Lab. Close this window to stop the app.
cd "$(dirname "$0")"
if lsof -i :8765 >/dev/null 2>&1; then open http://127.0.0.1:8765; exit 0; fi
for P in "$HOME/opt/anaconda3/bin/python3" "$HOME/anaconda3/bin/python3" "/opt/anaconda3/bin/python3" python3; do
  command -v "$P" >/dev/null 2>&1 && { PY="$P"; break; }
done
"$PY" estigia_lab.py
