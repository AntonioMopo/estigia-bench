# Estigia Lab

A small local web app to run and read **estigia-bench** on the CM5 without typing commands.
It runs on your laptop, opens in the browser and talks to the board over SSH.

| Section | What it does |
| --- | --- |
| **Board** | Temperature, throttling, load, memory, storage; models installed; runs on the board with a *Copy to Mac* button; upload a document (e.g. for the RAG); run one command on the board. |
| **Benchmarks** | Build a queue of runs (model, what to measure, thinking on/off, room °C, note) and get the exact lines to start it in `tmux`. One-click launch comes next. |
| **Live** | What is being measured now, which part, progress, when the run and the whole queue will end, temperature chart, last measurement and log. |
| **Results** | Every finished run as readable cards (number + what it means + verdict), comparison of several runs (best value highlighted), Pedro's dashboard with the chosen runs, and **Export report**: a PDF study + Excel workbook comparing the chosen runs (composite ranking, bootstrap confidence intervals, Mann-Whitney tests with Cliff's delta, OLS latency model with predictions, heat regression, Pareto front). |
| **RAG** | Evidence found by language, question type and document, missed questions, extra tokens and waiting time; the light-RAG versions (accuracy vs tokens). |
| **Judge** | Placeholder for answer-quality grading with RAGAS. |

## It does not disturb the measurements
While a benchmark runs on the board ("measuring"), the app reads only the temperature,
the running process and the last log lines, **once a minute**, and blocks heavy actions
(commands, uploads, copying an unfinished run). Nothing of the app runs on the board.

## Install (once)
1. Python 3.10+ with PyYAML (`pip install pyyaml`; already there if the bench runs).
   For the exported report also: `pip install numpy pandas scipy matplotlib openpyxl`
   (all included in Anaconda).
2. An SSH key for the board and a host alias called `estigia` in `~/.ssh/config`:
   ```
   ssh-keygen -t ed25519 -f ~/.ssh/estigia_cm5
   ssh-copy-id -i ~/.ssh/estigia_cm5.pub pedrolopez@192.168.2.2
   ```
   ```
   Host estigia
     HostName 192.168.2.2
     User pedrolopez
     IdentityFile ~/.ssh/estigia_cm5
     AddKeysToAgent yes
     UseKeychain yes        # macOS only
   ```
   Check: `ssh estigia hostname` must answer without asking anything.

## Run
```bash
python3 app/estigia_lab.py        # opens http://127.0.0.1:8765
```
Settings (host alias, bench folder on the board, folder for results on the laptop, port,
polling) can be changed in `app/config.json`, e.g.
`{"host": "estigia", "local_runs": "~/Desktop/PLUTON/runs"}`.

## How the estimates work
Each part of the benchmark starts with a typical duration. Every time the app watches a
part finish, it stores how long it took (per model) in `app/data/suite_durations.json`,
so the estimates get better with use. Bigger models start with longer estimates.

## Test without a board
`ESTIGIA_MOCK_HOME=/path/to/fake/home ESTIGIA_LOCAL_RUNS=/tmp/runs python3 app/estigia_lab.py`
runs every "board" command locally inside that folder.
