#!/bin/bash
# Queue of 13 Dec 2026: RAG document-independence test + RAG with both Qwen 3.5 (thinking off).
# Run on the board inside tmux:  sudo bash night_c.sh 2>&1 | tee runs/night_c.log
cd /home/pedrolopez/Documents/estigia-bench-v1
export LC_ALL=C.UTF-8 LANG=C.UTF-8 HF_HOME=/home/pedrolopez/.cache/huggingface
N="sin ventilador ni disipador, junto a una ventana (casa)"
RAG=/home/pedrolopez/rag-venv/bin/python
$RAG bench.py run --plan config_rag_fys2024.yaml --model gemma3:1b --ambient-c 20 --stage rag-doc-fys2024 --note "$N, documento FYS nov 2024"
$RAG bench.py run --plan config_rag.yaml --model qwen3.5:0.8b --think off --ambient-c 20 --stage rag-v0 --note "$N"
$RAG bench.py run --plan config_rag.yaml --model qwen3.5:2b --think off --ambient-c 20 --stage rag-v0 --note "$N"
chown -R pedrolopez:pedrolopez runs
echo "=== FIN $(date) ==="
