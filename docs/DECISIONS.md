# Decision log · estigia-bench (v1.0 → v1.1)

Living record of the benchmark redesign (Objective 4 "Measurement and alignment", Pluton UPV · AI & Payload Department).
It records what was decided and why, what was **not** done and why, the ideas we dropped, and the open problems with the ideas we have to solve them, so whoever comes next does not walk the same path twice.

Last update: 13 Dec 2026 (D1–D39). Earlier Spanish copy (D1–D31): `docs/archive/DECISIONES_es_hasta_D31.md`.

**How to read it.** Part 1 is a one-page status table. Part 2 has every decision in full. Part 3 lists dropped ideas. Part 4 lists the open problems, each with the ideas on the table.

---

## Part 1 · Status at a glance

| ID | Decision (short) | Status | Why / what is missing |
|---|---|---|---|
| D1 | Tailor-made question bank before freezing | Done | Bank v1.0, 96 questions (D13, D15) |
| D2 | One load profile per use (real use / education) | Done, partly open | Both profiles run in S10. Still unknown what the research use asks the LLM |
| D3 | Two latencies (first word, total) | Done | In every report |
| D4 | Simulated session without cooldown | Done | It is S10 (D16, D24) |
| D5 | Concurrency suite, queued vs parallel | Half done | Only queued mode (`OLLAMA_NUM_PARALLEL=1`) measured. Parallel 2/4 not run yet: the board was busy with the full benchmarks (~30 min, next free slot) |
| D6 | Log real usage until June | Not started | Needs the chat app / ground side to save each interaction; nothing in the bench to do yet |
| D7 | Statistics and models where they help | Done | CIs, Wilcoxon, regression of prefill, prediction of the pass |
| D8 | Rebuild by families, not from scratch | Done | v1.0 |
| D9 | The pass is the central scenario | Done, one gap | LoRa message size limit still unknown |
| D10–D12 | Bank categories from data, R reports | Done | Dataset report in R Markdown |
| D13 | Bank v1.0 and weights per profile | Done | Weights provisional until real data (D6) |
| D14 | Reference model Estigia3 | Superseded by D33 | The team now evaluates gemma3:1b and Qwen 3.5; Estigia3 not run in v1.1 |
| D15 | Frozen parameters, 96 questions | Done | Mixed-model check of the 3 repetitions still pending |
| D16–D26 | Suites S0–S11 revised or new | Done | Some values provisional (D23 background load, D24 conversations, arrival rates) |
| D17/D18 | Power calibration with a USB-C meter | Not done | Needs the meter (hardware task). Energy figures are from the PMIC, below the real ones |
| D20 | Cause of the ×2 prompt length (phase 0) | Not found | Corrected in practice by the warm-up calibration; cause still unknown |
| D27 | RAG benchmark S12 in v1.1 | Done | 5 of 6 Trello items; RAGAS judge pending (D37) |
| D28 | Measure without fan | Done | All v1.1 runs |
| D29 | `--think` option | Done | Thinking off for chat (D33) |
| D30 | "Light RAG" sweep to cut latency | Tool ready, not run | Full benchmarks had priority on the board. Next free slot |
| D31 | Fan with 70 °C thermostat as "realistic" scenario | Superseded by D34 | Dropped: board by a window instead, until the thermal team gives the flight temperature |
| D32 | Realistic text in speed suites | Proposed | Waiting for the benchmark's original author to agree |
| D33 | Models and run order | Done | 6 valid runs + RAG runs |
| D34 | Thermal setup: bare board by a window, 20 °C | Done (provisional) | Until the flight heatsink exists |
| D35 | Control app (Estigia Lab) | Done | |
| D36 | Hand grading of 40 RAG answers | Done | AI pre-graded, checked by a person |
| D37 | RAGAS judge on a bigger computer | Pending | Needs the new 48 GB computer |
| D38 | One question bank per document version | Decided | Automatic quote check exists; versioned banks to write |
| D39 | Deliverables and reports | Done | English, branded, no recipient names |
| — | Migrate estigia-bench to llama.cpp | Not ours | Another member's Trello task; llama.cpp not installed on the board. D32's test shows it would not fix the speed gap |

---

## Part 2 · Decisions

**D1 · 1 Dec 2026 · Tailor-made prompts before freezing (option B).**
The v1.0 set is frozen until June, so it is designed now from the mission's expected use: usage profile, a bank of questions by category with weights, fixed parameters, frozen.
Why: freezing the 10 provisional questions of `evaluator.py` would carry a generic load for the whole year.

**D2 · 1 Dec 2026 · One load profile per use.**
Estigia has two uses: research and outreach (demos, also with children). Each profile is its own scenario and is reported separately, never averaged.
Open: what the research use really asks the LLM (telemetry is answered by the SVM).

**D3 · 1 Dec 2026 · Two latencies; each profile highlights its own.**
Time to first token (TTFT) and total time. Outreach cares about the first word; Energy and the rest care about the total. Every report says where the clock starts (HTTP call vs user input).

**D4 · 1 Dec 2026 · Simulated session without cooldown.**
Bank questions with random arrivals (fixed seed) and multi-turn conversations. No cooldown between questions: accumulated heat and throttling are exactly what we want to see.

**D5 · 1 Dec 2026 · Extra concurrency suite.**
Main use is one person at a time, but we measure how performance degrades with 1, 2 and 4 simultaneous users, with Ollama queuing vs serving in parallel.
Hypothesis: since we are memory-bound, batching may raise total tokens/s.
Status: queued mode measured for all models (S11). Parallel mode not run yet.

**D6 · 1 Dec 2026 · Log real usage until June.**
Each real interaction saved as JSONL (input/output tokens, turn, history, times, gap since the previous one, source) to validate the v1.0 weights and design v2.0 with data.
Status: not started; it belongs to the chat app / ground side.

**D7 · 1 Dec 2026 · Statistics and models where they help.**
Besides median and IQR: 95th percentile and confidence intervals. Models (quantile regression, mixed models, PCA for run quality control) only where they improve or clarify the result.

**D8 · 1 Dec 2026 · Structure by families.**
System (S0) and components (S3, S4) kept in concept but reviewed; sweeps S5 and S9 reviewed; scenarios new (one per profile, multi-turn, simulated session); stress redesigned (soak, duty cycles, thermal identification); concurrency new; energy calibrated (net and gross).
Why not rebuild everything: it does not improve the measurement and breaks the comparison with phase 0.

**D9 · 1 Dec 2026 · The central scenario is the pass (ConOps PLUTON-COP-001).**
The CM5 is off outside passes and powers on 30–60 s before AOS: every pass starts with a cold load and a cold KV cache. Pass up to ~7 min; LoRa opens around AOS + 0:45 and stops taking messages at LOS − 30 s: ~5–6 min of chat. Several people can write in the same pass.
Open: LoRa message size limit (not in the Drive; the link budget for messages is missing).

**D10 · 1 Dec 2026 · Bank categories from data.**
Source: `EstigiaDataset_3` (~1,100 training questions with answers in es/en/ca). Multilingual embeddings + clustering, name each group, remove telemetry, count tokens per question and language.

**D11 · 1 Dec 2026 · Dataset analysis results.**
1,008 unique questions after cleaning. k-means on multilingual embeddings: silhouette low for every k (0.17–0.21); k = 10 chosen (k = 6 put 39 % in one group). Topics: chat with Estigia, satellites, UPV, LoRa, CubeSats, orbits, NLP/AI, ESA, space missions, rockets. The "estigia" label behaves as a catch-all, so the bank uses the 10 data topics. The input is dominated by the system prompt (123–154 tokens), not the question (median 9–15). The es/en/ca columns are shifted by exactly 2 rows in the whole file; corrected copy saved (`EstigiaDataset_3_corregido.csv`), documented for whoever fine-tunes.

**D12 · 1 Dec 2026 · Every analysis goes to a report.**
R Markdown → PDF for statistics; Python only where R has nothing (embeddings, tokenizers). Since 12 Dec the run reports are HTML → PDF with the department's branding (D39).

**D13 · 1 Dec 2026 · Bank v1.0 and weights per profile.**
Fixed bank; profiles are weights over it: real use 30 % chat / 70 % technical; education 60 % chat / 40 % technical. Technical weight proportional to each topic's size. If June's real data disagree, the weights change, not the bank.

**D14 · 1 Dec 2026 · Reference model Estigia3 (superseded by D33).**
Estigia3 (salamandra-estigiaV6-Q5_K_M) was the model in `evaluator.py`. The v1.0 design does not depend on the model, only the numbers do.

**D15 · 1 Dec 2026 · Frozen parameters and bank size.**
System prompt frozen by hash; questions in Spanish; output cap 300 tokens; temperature 0 (production uses 0.3: noted limitation); cold cache on the first question of each pass; mandatory metadata (bank hash, room temperature). Size: 96 questions (24 chat, 8 per technical topic) × 3 repetitions: ±8 % CI on the profile mean, ~62 min per model.
Open: confirm the 3 repetitions with a mixed model.

**D16 · 4 Dec 2026 · S10 (the pass) inside estigia-bench, method v1.0.**
S6/S7 removed (S10 replaces them); bank hash in the method hash; `ambient_temp_c` and `bank_sha` in `meta.json`. Phase 0 reproducible with `config_v1_fase0.yaml`.

**D17 · 4 Dec 2026 · S0 revised (memory and disk).**
Bandwidth with 3 processes (flight) and 4 (board maximum); ceiling from the median repetition; disk read ×3; automatic "contaminated run" warning if bandwidth drops >5 % vs 12.84 GB/s.

**D18 · 4 Dec 2026 · S1 revised (idle power).**
Idle temperature = median of the last idle minute; net energy per answer (gross − idle × duration); warning when power is not calibrated (the PMIC only sees board rails).
Not done: calibration with a USB-C meter (hardware).

**D19 · 4 Dec 2026 · S2 revised and cold loads in S10.**
Every load in flight is cold: page cache dropped before each pass (needs sudo; otherwise skipped and recorded as `load_mode`). Bug fixed: S10 was reloading warm. Optional Ollama service start time.

**D20 · 4 Dec 2026 · S3 revised and synthetic prompt length.**
Piecewise calibration with 3 points, correction from the warm-up, context guard (`context_overflow`). Simulated with the real tokenizer: target 2048 → 2047.
Not found: the cause of phase 0's ×2 length; corrected in practice.

**D21 · 4 Dec 2026 · S4 unchanged; S5 extended to 4×4.**
New points P = 160 and N = 128 put the grid inside real use. Cost ~8 min per run.

**D22 · 4 Dec 2026 · S8 redesigned: thermal characterisation.**
Starts cold; 10 min heating; 5 min cooling; drop = last minute vs first 30 s; optional 5 duty cycles (1 min on / 2 min off). Curves for the thermal team's RC model.

**D23 · 4 Dec 2026 · S9: threads with the free core busy.**
Variant with 3 threads + a 4th core loaded by a process simulating the satellite (`cpu` or `mem`). Load levels PROVISIONAL until we know what runs there.

**D24 · 4 Dec 2026 · S10: conversations, energy per pass, Ollama config.**
Per-profile table; energy integrated per pass; `server_env` in metadata (`OLLAMA_NUM_PARALLEL`); 20 % chance of a follow-up question, up to 3 turns, with history. Values PROVISIONAL.

**D25 · 4 Dec 2026 · S11: several users at once.**
1, 2 and 4 users in closed loop, 120 s per level. Queued vs parallel is set outside the bench (`tools/ollama_parallel.sh N`); `tools/compare_s11.py` compares runs. Overlapping requests report energy per pass or per level, not per request.

**D26 · 4 Dec 2026 · Physical ceiling fixed.**
The input embedding table is not read per token when the output tensor is separate; Estigia3 dropped from an impossible 120 % to ~95 % of the ceiling.

**D27 · 11 Dec 2026 · RAG benchmark: suite S12 in v1.1, v1.0 untouched.**
Trello card "Benchmark del RAG". RAG bank v1: 37 questions (30 with a verbatim evidence quote checked against the PDF, 7 with no answer in the documents, asked against each index). Retrieval scored by text (a passage hits if it holds ≥ 80 % of the quote, in order), so the score survives re-chunking. Same question with and without RAG, paired, in Spanish and English. Answer quality by a judge outside the board (RAGAS, `tools/eval_rag.py`) plus hand grades. The team's RAG plugs in through a two-method adapter. Separate plan `config_rag.yaml` (method v1.1-rag); v1.0 hashes unchanged.
Findings while building it: the FYS proposal used was Oct 2022 (Nov 2022 and Nov 2024 versions exist, see D38); keyword search alone (BM25) found the evidence 87 % in English and 13 % in Spanish: search must be multilingual.

**D28 · 11 Dec 2026 · Measure without fan from now on.**
No fan in flight. The CM5 also has no heatsink yet (bare chip, worst case): 80–85 °C and throttling under continuous generation. Each run says so in `--note`.

**D29 · 11 Dec 2026 · Reasoning models: `--think` option.**
Qwen 3.5 spent its tokens "thinking" in a channel the bench did not count (2 of 29 served). `--think off` asks Ollama not to reason (part of the plan hash); when it reasons, thinking is logged apart and TTFT stays the first visible word.

**D30 · 11 Dec 2026 · "Light RAG" sweep (tool ready, not run).**
The RAG adds 700–1,100 prompt tokens; search itself takes ~80 ms. `tools/rag_sweep.py` compares 6 variants (800 or 400-character chunks, k = 3 or 2, trimming to the most similar sentences) on hit@k vs prompt tokens, and whether a similarity threshold can skip the RAG for chat questions. Only the winner then goes through full S12.
Not run yet: the board was used for the full benchmarks first.

**D31 · 11 Dec 2026 · Thermal: fan with a 70 °C thermostat (superseded by D34).**
Idea: a PWM fan that starts at 70 °C as a "realistic" scenario next to the bare-chip worst case. Dropped on 12 Dec (D34).

**D32 · 13 Dec 2026 · PROPOSED: realistic text in the speed suites.**
Problem: the synthetic suites (S3/S4/S5/S8/S9) make the model count "1, 2, 3…". Qwen 3.5 0.8B writes predictable text much faster: 12.2 tok/s counting vs 7.7 on a real question (raw prompt); with the chat template and system prompt 7.2 and 6.8. gemma3:1b gives 15.1 vs 15.2: not affected. So the "slow in chat" Qwen is not Ollama's chat path, and migrating to llama.cpp would not fix it (`tools/chat_vs_raw.py`, 3 reps, 200 tokens).
Proposal: (a) use realistic text in the generation suites, or (b) declare S10/S11 (chat) the reference speed and keep the synthetic suites for hardware comparisons only. Waiting for the original author's agreement.

**D33 · 12 Dec 2026 · Models measured and run order.**
Instead of Estigia3 (D14): gemma3:1b (the model the team's RAG uses) and the two Qwen 3.5 candidates (0.8B and 2B), with thinking off and on. Order: RAG first (Trello priority), then full benchmarks with thinking off, then thinking-on runs with only the chat suites (S10 + S11), since thinking only changes how a chat answer is produced. All runs queued overnight on the board.
Result: 6 valid runs (12–13 Dec). Thinking on gave 0 % visible answers in both Qwen (≈255 of 300 tokens spent thinking), so chat uses thinking off.

**D34 · 12 Dec 2026 · Thermal setup until the flight heatsink exists.**
No fan emulation (D31 dropped): the bare board runs next to a window at home, room at 20 °C, written in each run. Peak temperatures 77–85 °C. A contact of the team is designing the flight heatsink and will give the expected temperature; then everything is run again.

**D35 · 12–13 Dec 2026 · Control app: Estigia Lab.**
Mac app (opens from the Dock, runs as a background service) that talks to the board over SSH: launch queues on the board, live progress with finish time, board queue, history grouped by model (full benchmarks vs single suites, runs still on the board, copy to Mac), compare two runs, export reports. The board's sudo password is typed once per launch and never stored. The interface never runs on the CM5 (it would pollute measurements).

**D36 · 13 Dec 2026 · Hand grading of 40 RAG answers (instead of 15).**
40 answers from the gemma RAG run, stratified by language and question type, graded on four questions: faithful to the passages, agrees with the expected answer, right language, says it does not know when it should. Grades were pre-filled by an AI and checked one by one by a team member (no changes). Known risk: anchoring on the pre-fill; written in the report as such.
Results: faithful 33/40 (+2 partly), correct 25/40 (+2 partly), right language 32/40, abstains when it should 12/12. With the evidence in the top 3 it answers correctly 13/19; without it 0/9.

**D37 · 13 Dec 2026 · The RAGAS judge waits for a bigger computer.**
A good judge must be much larger than the model under test and from another family; it does not fit on an 8 GB laptop. Plan: on the new 48 GB computer, run the judge on the same 40 answers, measure agreement with the hand grades (Cohen's kappa), stability over two runs and cost (`tools/ragas_agreement.py`). RAGAS 0.4.4 sends telemetry by default: switched off in `eval_rag.py`.

**D38 · 13 Dec 2026 · One question bank per document version.**
Document-independence test: same code and bank, FYS proposal swapped for its Nov 2024 version (`config_rag_fys2024.yaml`). The code ran unchanged. But the 2024 version is rewritten: 10 of 11 FYS evidence quotes are gone (checked against the PDF before the run, `analysis/fys_evidence_versions.json`), and evidence found fell 82 % → 9 %, as predicted. On those questions gemma said "I don't know" only 25 % of the time; otherwise it answered from the newer design, sometimes right, sometimes wrong.
Decision: a question bank belongs to one version of a document; before each run the quote check verifies the bank against the PDF and lists the questions to rewrite.

**D39 · 12–13 Dec 2026 · Deliverables and reports.**
Everything for the team and the Drive in English; code may stay in Spanish. Reports as branded PDFs (department header, mission patch watermark): one per model, a comparison of all models, Qwen size × thinking, RAG task report, and a guide to how the benchmark works. No recipient names inside documents. Every pass result carries "how to read it" caveats: one question at a time (`OLLAMA_NUM_PARALLEL=1`), assumed arrival rate, answer length cap, no heatsink. Check: a simple prediction from service times matched the measured share served (Qwen 0.8B: 44 % predicted vs 45 % measured).

---

## Part 3 · Dropped or postponed ideas

**X1 · Validate the 10 current questions and freeze (option A).** Dropped: poor length distribution, not based on any analysis of real use.

**X2 · Build v1.0 only from real data (option C).** Postponed to v2.0: the data do not exist yet.

**X3 · A user simulator to discover real use.** Dropped for that purpose: circular, it reproduces its own assumptions. Used only to rehearse sessions (D4).

**X4 · Measure everything with a fan because space is cold.** Dropped: no convection in vacuum, the inside can be at 55–62 °C; a fan is an upper bound, not the reference.

**X5 · llama-bench as the main measurement in the migration.** Dropped: it skips tokenisation and sampling, so it is not comparable. Use llama-server over HTTP.

**X6 · Rebuild every suite from scratch.** Dropped: same measurements, lost comparison with phase 0.

**X7 · Fan with a 70 °C thermostat as the realistic case (D31).** Dropped on 12 Dec: a guess on top of a guess; better to wait for the thermal team's number (D34).

**X8 · Blind hand grading of 10 answers before reviewing the AI pre-grades.** Proposed on 13 Dec to measure anchoring; dropped to keep the grading simple. The pre-grading is stated in every report (D36).

**X9 · Migrate to llama.cpp to fix Qwen's chat speed.** Dropped as a fix: D32 shows the gap comes from the content, not from Ollama. The migration itself is another member's task.

---

## Part 4 · Open problems and the ideas we have

| # | Problem | Evidence | Ideas to solve it |
|---|---|---|---|
| P1 | Synthetic speed overstates Qwen 0.8B | 12.2 vs 7.7 tok/s (D32) | Realistic text in S3–S9, or S10/S11 as reference speed |
| P2 | Passes overloaded with Qwen | 45 % / 22 % served; 18–20 requests hit the 900 s timeout | Gemma; parallel mode test (D5); drop requests after LOS instead of waiting 900 s; shorter answer cap |
| P3 | Thinking eats the answer | 0 % visible with thinking on | Keep thinking off for chat; if reasoning is wanted, a larger cap only for it and its cost measured |
| P4 | RAG adds ~14 s before the first word (gemma) | +693 prompt tokens at ~42 tok/s reading | D30 sweep: chunks of 400, k = 2, sentence trimming; skip RAG for chat questions with a similarity threshold. Model choice matters too: qwen3.5 0.8b reads ~3× faster and answers with RAG in 6.9 s (first word +4.6 s) vs gemma 16.0 s (+14.3 s); its answer quality still needs the judge (14 Dec runs) |
| P5 | Spanish search is weak | Evidence found es 63 % vs en 80 % | Translate the question to English before searching; a multilingual embedding with better Spanish; hybrid with BM25 |
| P6 | Without the right passage the answer is always wrong | 0/9 correct | Fix P5 first; then retrieval quality is the main lever |
| P7 | Gemma answers a neighbouring question or copies tables | 868 MHz chosen vs dropped; 20 Wh vs 11.7 h; raw table row | Prompt that asks to answer only the question asked; passage titles in the context; measure at scale with the judge |
| P8 | "I don't know" always in Spanish | 6/20 English questions answered in Spanish | Fallback in the question's language |
| P9 | The bank breaks when a document changes | FYS 2024: 10/11 quotes gone | Versioned banks + automatic quote check before each run (D38); decide which documents fly |
| P10 | No judge yet | Plumbing tested with a simulated judge | New computer (D37) |
| P11 | Board too hot without heatsink | 77–85 °C, throttling | Flight heatsink from the thermal team; rerun everything; S8 curves for their model |
| P12 | Energy below the real value | PMIC sees only board rails | USB-C meter calibration (D18) |
| P13 | Qwen 0.8B faster with 2 threads | 13.7 vs 11.9 tok/s | Check with the 4th core busy (D23) before changing anything |
| P14 | The original dashboard does not show the new suites | Expects S6/S7; no S10–S12, no model label | Agree with its author: add S10–S12, or use the department reports |
| P15 | Research use undefined | D2 | Ask the research side what they will ask the LLM |
| P16 | LoRa message size unknown | D9 | Link budget from the comms team |
