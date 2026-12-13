// Estigia Lab front-end. Plain JS, no build step.
const $ = s => document.querySelector(s);
const api = (p, opt) => fetch(p, opt).then(async r => { const j = await r.json(); if (!r.ok) throw new Error(j.error || r.status); return j; });
const post = (p, body) => api(p, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmtMin = m => m == null ? "—" : (m >= 60 ? `${Math.floor(m / 60)} h ${Math.round(m % 60)} min` : `${Math.round(m)} min`);
const hm = d => d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: !P.clock24 });
const clock = m => { const d = new Date(Date.now() + m * 60000); return hm(d) + (d.getDate() !== new Date().getDate() ? " (tomorrow)" : ""); };
let ST = {}, MODELS = [], tempChart = null, current = "board";

// ---------------- preferences (this browser) ----------------
const BOARD_CARDS = { temp: "Temperature", throttle: "Throttling", running: "Running", cpu: "CPU load", mem: "Memory free", disk: "Storage", uptime: "Up for" };
const LIVE_PANELS = { lpTemp: "Temperature chart", lpQueue: "Next in the queue", lpLast: "Last measurement", lpLog: "Log" };
const PREF_DEFAULTS = { theme: "pluton", accent: "#F39200", zoom: 100, density: "comfortable", meanings: true, clock24: true, startTab: "board",
  boardCards: Object.keys(BOARD_CARDS), hideCards: [], hideCompare: [], livePanels: Object.keys(LIVE_PANELS),
  tempWarn: 70, tempHot: 80, patch: true, notifyDone: false, notifyHot: false, refreshS: 30, qAmb: 20, qNote: "no fan, no heatsink", qThink: "" };
const PKEY = "estigiaLab.prefs";
let P = (() => { try { return { ...PREF_DEFAULTS, ...JSON.parse(localStorage.getItem(PKEY) || "{}") }; } catch (e) { return { ...PREF_DEFAULTS }; } })();
function savePrefs() { try { localStorage.setItem(PKEY, JSON.stringify(P)); } catch (e) {} applyPrefs(); }
const cssVar = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
function applyPrefs() {
  document.documentElement.dataset.theme = P.theme;
  document.documentElement.style.setProperty("--accent", P.accent);
  document.body.style.zoom = P.zoom / 100;
  document.body.classList.toggle("compact", P.density === "compact");
  document.body.classList.toggle("nomeanings", !P.meanings);
  document.body.classList.toggle("nopatch", !P.patch);
  Object.keys(LIVE_PANELS).forEach(id => { const e = document.getElementById(id); if (e) e.classList.toggle("hidden", !P.livePanels.includes(id)); });
  const th = $("#tempHelp"); if (th) th.textContent = `Above ~${P.tempHot} °C the CM5 slows itself down (throttling).`;
  if (typeof Chart !== "undefined") { Chart.defaults.color = cssVar("--muted"); Chart.defaults.borderColor = cssVar("--line"); }
  if (tempChart) { tempChart.destroy(); tempChart = null; drawTemps(); }
  if (ragChart && current === "rag") loadRag();
  ["#qAmb", "#qNote", "#qThink"].forEach((s, i) => { const e = $(s); if (e && !e.dataset.touched) e.value = [P.qAmb, P.qNote, P.qThink][i]; });
  restartTimers();
}
let timers = [];
function restartTimers() {
  timers.forEach(clearInterval);
  timers = [setInterval(refreshStatus, P.refreshS * 1000), setInterval(() => { if (current === "live") loadLive(); if (current === "bench") loadBoardQueue(); }, P.refreshS * 1000)];
}
let wasMeasuring = null, lastHotAlert = 0;
function notify(body) {
  if (!("Notification" in window)) return;
  if (Notification.permission === "granted") new Notification("Estigia Lab", { body });
}

// ---------------- tabs ----------------
document.querySelectorAll("nav a").forEach(a => a.onclick = () => show(a.dataset.tab));
function show(tab) {
  current = tab;
  document.querySelectorAll("nav a").forEach(a => a.classList.toggle("on", a.dataset.tab === tab));
  document.querySelectorAll("main section").forEach(s => s.classList.toggle("hidden", s.id !== "tab-" + tab));
  ({ board: loadBoard, bench: () => { loadBench(); loadBoardQueue(); loadLaunchList(); }, live: loadLive, results: loadResults, rag: loadRag, history: () => hHome(), settings: loadSettings }[tab] || (() => {}))();
}

// ---------------- status (all tabs) ----------------
async function refreshStatus() {
  try { ST = await api("/api/status"); } catch (e) { ST = { connected: false, error: e.message }; }
  const c = $("#conn");
  if (ST.connected) {
    c.innerHTML = `🟢 <b>${esc(ST.host)}</b> connected<br><span class="small">${ST.temp_c ?? "—"} °C · ${ST.measuring ? "measuring" : "idle"}</span>`;
  } else c.innerHTML = "🔴 Not connected";
  if (ST.connected) {
    if (wasMeasuring && !ST.measuring && P.notifyDone) notify("The benchmark finished. Copy the run to the Mac from Board.");
    wasMeasuring = !!ST.measuring;
    if (P.notifyHot && ST.temp_c >= P.tempHot && Date.now() - lastHotAlert > 15 * 60000) { lastHotAlert = Date.now(); notify(`The board is at ${ST.temp_c} °C (throttling likely).`); }
  }
  document.title = (ST.measuring ? "⏳ " : "") + "Estigia Lab";
  document.body.classList.toggle("measuring", !!ST.measuring);
  $("#measBanner").classList.toggle("hidden", !ST.measuring);
  $("#offBanner").classList.toggle("hidden", !!ST.connected);
  $("#offErr").textContent = ST.connected ? "" : (ST.error || "");
  if (current === "board") renderBoardCards();
  drawTemps();
}

function card(t, v, u, m, badge, lvl) {
  return `<div class="card"><div class="t">${esc(t)}</div><div class="v">${v ?? "—"}<span class="u">${esc(u || "")}</span></div>
  ${m ? `<div class="m">${m}</div>` : ""}${badge ? `<span class="badge ${lvl || "info"}">${esc(badge)}</span>` : ""}</div>`;
}

function renderBoardCards() {
  if (!ST.connected) { $("#boardCards").innerHTML = ""; return; }
  const th = ST.throttled || {}, run = (ST.running || [])[0];
  const tLvl = ST.temp_c >= P.tempHot ? "bad" : ST.temp_c >= P.tempWarn ? "warn" : "good";
  const C = {
    temp: card("Temperature", ST.temp_c, "°C", `The CM5 slows itself down above ~${P.tempHot} °C.`, ST.temp_c >= P.tempHot ? "Hot: throttling likely" : ST.temp_c >= P.tempWarn ? "Warm" : "Cool", tLvl),
    throttle: card("Throttling", th.ok_now ? "No" : "Yes", "", th.ok_now ? (th.since_boot?.length ? "Not now, but it happened since boot: " + esc(th.since_boot.join(", ")) : "Not since boot.") : "Now: " + esc((th.now || []).join(", ")), th.ok_now ? "Full speed now" : "Slowed down now", th.ok_now ? "good" : "bad"),
    running: card("Running", run ? esc(run.model) : "Nothing", "", run ? `${esc(run.stage || "")}${run.think ? " · thinking " + run.think : ""}${run.suites ? "<br>parts: " + esc(run.suites) : ""}` : (ST.queue_waiting ? "A queue is waiting for its turn." : "The board is free."), run ? "Measuring" : (ST.queue_waiting ? "Queue waiting" : "Idle"), run ? "info" : "good"),
    cpu: card("CPU load", ST.load ? ST.load[0].toFixed(1) : "—", "of 4 cores", "Average number of busy cores in the last minute (the benchmark uses 3)."),
    mem: card("Memory free", ST.ram_free_mb ? (ST.ram_free_mb / 1024).toFixed(1) : "—", `of ${(ST.ram_total_mb / 1024).toFixed(0)} GB`, "RAM available right now."),
    disk: card("Storage", ST.disk?.free, "free", `${ST.disk?.used} used of ${ST.disk?.size} (${ST.disk?.pct}).`),
    uptime: card("Up for", ST.uptime_h, "h", "Time since the board was powered on."),
  };
  $("#boardCards").innerHTML = Object.keys(BOARD_CARDS).filter(k => P.boardCards.includes(k)).map(k => C[k]).join("");
}

function drawTemps() {
  const pts = (ST.temps || []).map(([t, v]) => ({ x: hm(new Date(t * 1000)), y: v }));
  const cv = $("#tempChart"); if (!cv || typeof Chart === "undefined") return;
  if (!tempChart) tempChart = new Chart(cv, { type: "line", data: { labels: [], datasets: [{ label: "°C", data: [], borderColor: P.accent, tension: .25, pointRadius: 0 }, { label: `throttling (~${P.tempHot} °C)`, data: [], borderColor: cssVar("--bad"), borderDash: [6, 4], pointRadius: 0 }] }, options: { animation: false, plugins: { legend: { display: true } }, scales: { y: { suggestedMin: 40, suggestedMax: 90 } } } });
  tempChart.data.labels = pts.map(p => p.x);
  tempChart.data.datasets[0].data = pts.map(p => p.y);
  tempChart.data.datasets[1].data = pts.map(() => P.tempHot);
  tempChart.update();
}

// ---------------- board ----------------
async function loadBoard() {
  renderBoardCards();
  $("#localRunsPath").textContent = ST.config?.local_runs || "";
  $("#upDest").value = (ST.config?.bench_dir || "~/Documents/estigia-bench-v1") + "/rag_docs";
  try {
    MODELS = await api("/api/models");
    $("#models").innerHTML = MODELS.length ? `<table><tr><th>Model</th><th>Size</th><th>Downloaded</th></tr>${MODELS.map(m => `<tr><td class="mono">${esc(m.name)}</td><td>${esc(m.size)}</td><td>${esc(m.modified)}</td></tr>`).join("")}</table>` : "No models (or Ollama is stopped).";
  } catch (e) { $("#models").textContent = e.message; }
  try {
    const rr = await api("/api/runs/remote");
    $("#remoteRuns").innerHTML = rr.length ? `<table><tr><th>Run</th><th>Status</th><th></th></tr>${rr.slice(0, 40).map(r => `<tr><td class="mono small">${esc(r.name)}</td><td>${r.status === "complete" ? '<span class="badge good">complete</span>' : `<span class="badge warn">${esc(r.status)}</span>`}</td><td><button data-pull="${esc(r.name)}">Copy to Mac</button></td></tr>`).join("")}</table>` : "No runs.";
    document.querySelectorAll("[data-pull]").forEach(b => b.onclick = async () => {
      b.disabled = true; b.textContent = "Copying…";
      try { await post("/api/pull", { name: b.dataset.pull }); b.textContent = "✓ On the Mac"; } catch (e) { b.textContent = "Error"; alert(e.message); }
    });
  } catch (e) { $("#remoteRuns").textContent = e.message; }
}
$("#cmdBtn").onclick = async () => {
  const out = $("#cmdOut"); out.classList.remove("hidden"); out.textContent = "Running…";
  try { const r = await post("/api/exec", { cmd: $("#cmd").value, force: $("#force").checked }); out.textContent = r.output || `(no output, exit code ${r.code})`; }
  catch (e) { out.textContent = "⛔ " + e.message; }
};
$("#cmd").onkeydown = e => { if (e.key === "Enter") $("#cmdBtn").click(); };
$("#upBtn").onclick = async () => {
  const f = $("#upFile").files[0]; if (!f) return alert("Choose a file first.");
  $("#upOut").textContent = "Uploading…";
  try {
    const r = await api("/api/push", { method: "POST", headers: { "X-Filename": f.name, "X-Dest": $("#upDest").value }, body: f });
    $("#upOut").textContent = "✓ Sent to " + r.dest;
  } catch (e) { $("#upOut").textContent = "⛔ " + e.message; }
};

// ---------------- benchmarks: queue running on the board ----------------
const PLAN_NAME = q => q.plan && q.plan.includes("rag") ? "RAG (S12)" : q.suites ? q.suites.replace(/_[a-z]+/g, "").replace(/,/g, " + ") : q.plan && q.plan.includes("quick") ? "Quick check" : "Full benchmark";
async function loadBoardQueue() {
  let Q; try { Q = await api("/api/queue"); } catch (e) { $("#bq").textContent = e.message; return; }
  if (!Q.connected) { $("#bq").innerHTML = `<div class="card">The board is not connected.</div>`; return; }
  if (!Q.queues.length) { $("#bq").innerHTML = `<div class="card">${Q.waiting ? "A queue is waiting for its turn." : "No queue is running on the board."}</div>`; return; }
  const icon = s => s === "done" ? '<span class="badge good">✓ done</span>' : s === "running" ? '<span class="badge info">▶ running</span>' : '<span class="badge">⏳ waiting</span>';
  $("#bq").innerHTML = Q.queues.map(q => {
    const left = q.items.filter(i => i.state === "pending").length, done = q.items.filter(i => i.state === "done").length;
    const last = q.items.filter(i => i.eta_end_min != null).map(i => i.eta_end_min).pop();
    return `<div class="card" style="padding:0;overflow:hidden"><div style="padding:12px 16px" class="row"><b class="mono">${esc(q.script)}</b>
      <span class="muted small">${done} done · ${q.items.length - done - left} running · ${left} waiting${last != null ? " · whole queue ends ≈ <b>" + clock(last) + "</b>" : ""}</span></div>
      <table style="border:0;border-radius:0"><tr><th>#</th><th>State</th><th>Model</th><th>What</th><th>Thinking</th><th>Takes</th><th>Ends</th><th>Run folder</th></tr>
      ${q.items.map((i, n) => `<tr${i.state === "running" ? ' style="background:var(--infobg)"' : ""}><td>${n + 1}</td><td>${icon(i.state)}</td><td class="mono">${esc(i.model || "")}</td>
        <td>${esc(PLAN_NAME(i))}<div class="muted small">${esc(i.stage || "")}</div></td><td>${esc(i.think || "default")}</td>
        <td>${i.state === "done" ? "—" : fmtMin(i.expected_min)}</td><td>${i.eta_end_min != null ? clock(i.eta_end_min) : "—"}</td>
        <td class="mono small">${i.run ? esc(i.run) + (i.state === "done" && i.run_status ? ` <span class="badge ${i.run_status === "complete" ? "good" : "warn"}">${esc(i.run_status)}</span>` : "") : "—"}</td></tr>`).join("")}</table></div>`;
  }).join("");
}

// ---------------- benchmarks (queue builder) ----------------
let QUEUE = [];
const PLAN = { full: { label: "Full v1.0", args: "", py: "EST" }, rag: { label: "RAG (S12)", args: "--plan config_rag.yaml", py: "RAG" },
  chat: { label: "Chat parts (S10, S11)", args: "--suites S10_pass,S11_concurrency", py: "EST" }, quick: { label: "Quick check", args: "--plan config_quick.yaml", py: "EST" } };
async function loadBench() {
  if (!MODELS.length) { try { MODELS = await api("/api/models"); } catch (e) {} }
  $("#qModel").innerHTML = MODELS.map(m => `<option>${esc(m.name)}</option>`).join("");
  renderQueue();
}
$("#qAdd").onclick = () => { QUEUE.push({ model: $("#qModel").value, plan: $("#qPlan").value, think: $("#qThink").value, amb: $("#qAmb").value, note: $("#qNote").value }); renderQueue(); };
function renderQueue() {
  $("#qList").innerHTML = QUEUE.length ? `<table><tr><th>#</th><th>Model</th><th>What</th><th>Thinking</th><th>Note</th><th></th></tr>${QUEUE.map((q, i) => `<tr><td>${i + 1}</td><td class="mono">${esc(q.model)}</td><td>${PLAN[q.plan].label}</td><td>${q.think || "default"}</td><td>${esc(q.note)}</td><td><button data-del="${i}">Remove</button></td></tr>`).join("")}</table>` : "Empty.";
  document.querySelectorAll("[data-del]").forEach(b => b.onclick = () => { QUEUE.splice(+b.dataset.del, 1); renderQueue(); });
  if (!QUEUE.length) { $("#qScript").textContent = "Add runs to the queue first."; return; }
  const name = "queue_" + new Date().toISOString().slice(0, 16).replace(/[-:T]/g, "");
  const dir = (ST.config?.bench_dir || "~/Documents/estigia-bench-v1").replace("~", "/home/pedrolopez");
  const lines = QUEUE.map(q => {
    const stage = q.plan === "full" ? "v1.0-baseline" : q.plan === "rag" ? "rag" : q.plan === "chat" ? (q.think === "on" ? "think-on" : "chat") : "smoke";
    return `$${PLAN[q.plan].py} bench.py run --model ${q.model} ${PLAN[q.plan].args} ${q.think ? "--think " + q.think : ""} --ambient-c ${q.amb} --stage ${stage} --note "${q.note.replace(/"/g, "'")}"`.replace(/ +/g, " ");
  });
  const body = `#!/bin/bash\ncd ${dir}\nexport HF_HOME=/home/pedrolopez/.cache/huggingface LC_ALL=C.UTF-8 LANG=C.UTF-8\nRAG=/home/pedrolopez/rag-venv/bin/python\nEST=/home/pedrolopez/estigia-venv/bin/python\n${lines.join("\n")}\nchown -R pedrolopez:pedrolopez runs\necho "=== FIN $(date) ==="\n`;
  BUILT = { name: name + ".sh", text: body };
  $("#qScript").textContent = `cd ${dir}\ncat > ${name}.sh <<'E'\n${body}E\nsudo bash ${name}.sh 2>&1 | tee runs/${name}.log`;
}
// ---------------- launch on the board ----------------
let BUILT = null, LCHK = null;
async function loadLaunchList() {
  let S = []; try { S = await api("/api/launch/scripts"); } catch (e) {}
  const keep = $("#lSrc").value;
  $("#lSrc").innerHTML = S.map(s => `<option value="${esc(s.name)}">${esc(s.name)} · ${s.runs} run(s) · saved ${new Date(s.mtime * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}</option>`).join("")
    + `<option value="__builder">The new queue built above</option>`;
  if (keep && [...$("#lSrc").options].some(o => o.value === keep)) $("#lSrc").value = keep;
}
function launchBody() {
  const v = $("#lSrc").value;
  if (v !== "__builder") return { name: v };
  if (!BUILT) throw new Error("Add runs to the new queue above first.");
  return { ...BUILT };
}
$("#lSrc").onchange = () => { $("#lGo").classList.add("hidden"); $("#lPre").innerHTML = "Press <b>Check</b>."; $("#lMsg").innerHTML = ""; };
$("#lCheck").onclick = async () => {
  $("#lMsg").innerHTML = ""; $("#lGo").classList.add("hidden");
  let b; try { b = launchBody(); } catch (e) { $("#lPre").textContent = e.message; return; }
  $("#lPre").innerHTML = "Checking the board…";
  let R; try { R = await post("/api/launch/preflight", b); } catch (e) { $("#lPre").textContent = e.message; return; }
  LCHK = b;
  const act = f => f.action === "copy" ? `<span class="badge info">will copy${f.mb ? " · " + f.mb + " MB" : ""}</span>` : f.action === "on board" ? '<span class="badge good">✓ already on the board</span>' : '<span class="badge bad">✗ missing</span>';
  $("#lPre").innerHTML = `<table><tr><th>#</th><th>Model</th><th>What</th><th>Thinking</th><th>Takes</th></tr>
    ${(R.items || []).map((i, n) => `<tr><td>${n + 1}</td><td class="mono">${esc(i.model)}${i.model_ok ? "" : ' <span class="badge bad">not on board</span>'}</td><td>${esc(PLAN_NAME(i))}<div class="muted small">${esc(i.stage || "")}</div></td><td>${esc(i.think || "default")}</td><td>${fmtMin(i.expected_min)}</td></tr>`).join("")}</table>
    <p style="margin:10px 0 4px"><b>Total ≈ ${fmtMin(R.total_min)}</b> · if launched now it ends ≈ <b>${R.total_min != null ? clock(R.total_min) : "—"}</b> · log: <span class="mono">${esc(R.log || "")}</span></p>
    <table><tr><th>File</th><th>On the board</th><th></th></tr>${(R.files || []).map(f => `<tr><td>${esc(f.what)}</td><td class="mono small">${esc(f.remote)}</td><td>${act(f)}</td></tr>`).join("")}</table>
    ${R.problems?.length ? `<div class="card" style="margin-top:10px;border-color:var(--bad)">⚠️ ${R.problems.map(esc).join("<br>⚠️ ")}</div>` : '<p class="small" style="margin-top:8px">✓ Board free · ✓ models downloaded · ✓ files found</p>'}`;
  if (R.ok) { $("#lGo").classList.remove("hidden"); $("#lPwBox").classList.toggle("hidden", !R.needs_password); $("#lPw").value = ""; }
};
$("#lLaunch").onclick = async () => {
  if (!LCHK) return;
  const pw = $("#lPw").value; $("#lPw").value = "";
  $("#lLaunch").disabled = true; $("#lMsg").innerHTML = "Copying files and starting the queue… (big documents take a few seconds)";
  try {
    const r = await post("/api/launch", { ...LCHK, password: pw || null });
    $("#lMsg").innerHTML = `<div class="card" style="border-color:var(--good)">✅ <b>Queue launched.</b> Copied: ${esc((r.copied || []).join(", ") || "nothing")}. It runs on its own (you can close the app or the Mac). Log on the board: <span class="mono">${esc(r.log)}</span>. Follow it in <b>Live</b>.</div>`;
    $("#lGo").classList.add("hidden");
    setTimeout(() => { loadBoardQueue(); refreshStatus(); }, 4000);
  } catch (e) { $("#lMsg").innerHTML = `<div class="card" style="border-color:var(--bad)">❌ ${esc(e.message)}</div>`; }
  $("#lLaunch").disabled = false;
};
$("#qCopy").onclick = () => navigator.clipboard.writeText($("#qScript").textContent).then(() => $("#qCopy").textContent = "✓ Copied");

// ---------------- live ----------------
async function loadLive() {
  let L; try { L = await api("/api/live"); } catch (e) { return; }
  const r = L.running;
  $("#liveNone").classList.toggle("hidden", !!r); $("#liveBox").classList.toggle("hidden", !r);
  if (!r) { $("#liveNone").innerHTML = L.sweep_running ? "The RAG version sweep is running (retrieval only, ~10 min)." : (L.queue?.length ? `Nothing running; ${L.queue.length} run(s) waiting in the queue.` : "Nothing is running right now."); return; }
  $("#lvModel").textContent = r.model; $("#lvStage").textContent = `${r.stage || ""}${r.think ? " · thinking " + r.think : ""}${r.note ? " · " + r.note : ""}`;
  const cur = L.suites.find(s => s.state === "running");
  $("#lvSuite").textContent = cur ? cur.suite.replace("_", " ") : "starting…";
  $("#lvSuiteTime").textContent = cur ? `${fmtMin(L.current_elapsed_min)} in · usually ~${fmtMin(cur.expected_min)}` : "";
  $("#lvEta").textContent = fmtMin(L.eta_run_min); $("#lvEtaClock").textContent = "around " + clock(L.eta_run_min);
  $("#lvEtaAll").textContent = fmtMin(L.eta_all_min); $("#lvEtaAllClock").textContent = "around " + clock(L.eta_all_min);
  const tot = L.suites.reduce((a, s) => a + s.expected_min, 0), left = L.suites.reduce((a, s) => a + s.left_min, 0);
  $("#lvBar").style.width = Math.max(2, 100 * (1 - left / tot)) + "%";
  $("#lvChips").innerHTML = L.suites.map(s => `<div class="chip ${s.state}"><b>${esc(s.suite.split("_")[0])}</b>${esc(s.suite.split("_").slice(1).join(" "))}<br><span class="muted">${s.state === "done" ? "✓ done" : s.state === "running" ? "▶ now" : "~" + fmtMin(s.expected_min)}</span></div>`).join("");
  $("#lvQueue").innerHTML = L.queue.length ? `<table><tr><th>Model</th><th>What</th><th>Takes</th><th>Ends</th></tr>${L.queue.map(q => `<tr><td class="mono small">${esc(q.model)}</td><td class="small">${esc(q.stage || "")}${q.think ? " · thinking " + q.think : ""}</td><td>${fmtMin(q.expected_min)}</td><td>${q.eta_end_min != null ? clock(q.eta_end_min) : "—"}</td></tr>`).join("")}</table>` : "Nothing after this run.";
  $("#lvLast").textContent = L.last_request || "—";
  $("#lvLog").textContent = (L.last_lines || []).join("\n");
  drawTemps();
}

// ---------------- results ----------------
let RUNS = [];
async function loadResults() {
  RUNS = await api("/api/runs/local");
  $("#localRuns").innerHTML = RUNS.length ? `<table><tr><th></th><th>Run</th><th>Started</th><th>Status</th><th>Note</th><th></th></tr>${RUNS.map(r => `<tr><td><input type="checkbox" data-tick="${esc(r.name)}"></td><td><b>${esc(r.label)}</b><div class="mono small muted">${esc(r.name)}</div></td><td class="small">${esc((r.started || "").replace("T", " "))}</td><td>${r.status === "complete" ? '<span class="badge good">complete</span>' : `<span class="badge warn">${esc(r.status)}</span>`}</td><td class="small">${esc(r.note || "")}</td><td><button data-view="${esc(r.name)}">Open</button></td></tr>`).join("")}</table>` : "No runs on the Mac yet. Copy them from Board → Runs on the board.";
  document.querySelectorAll("[data-view]").forEach(b => b.onclick = () => viewRun(b.dataset.view));
}
const ticked = () => [...document.querySelectorAll("[data-tick]:checked")].map(x => x.dataset.tick);
$("#resReload").onclick = loadResults;
async function viewRun(name) {
  const s = await api("/api/run?name=" + encodeURIComponent(name));
  const passes = s.cards.filter(c => c.key.startsWith("pass_"));
  $("#runView").innerHTML = `<h2>${esc(s.label)}</h2><p class="sub">${esc(s.note || "")} · room ${s.ambient_c ?? "—"} °C · ${esc((s.started || "").replace("T", " "))} → ${esc((s.finished || "").slice(11, 16))} · method ${esc(s.method)}</p>
   <div class="grid">${s.cards.filter(c => !P.hideCards.includes(c.key.startsWith("pass_") ? "pass" : c.key)).map(c => card(c.title, c.value, c.unit, esc(c.meaning), c.verdict, c.level)).join("")}</div>
   ${s.warnings.length ? `<h2>Warnings</h2><div class="card small">${s.warnings.map(w => "• " + esc(w)).join("<br>")}</div>` : ""}
   ${s.verdicts.length ? `<h2>Diagnosis</h2><div class="card small">${s.verdicts.map(v => `• <b>${esc(v.signal)}</b>: ${esc(v.then)}`).join("<br>")}</div>` : ""}`;
  $("#runView").scrollIntoView({ behavior: "smooth" });
}
$("#cmpBtn").onclick = async () => {
  const t = ticked(); if (t.length < 2) return alert("Tick at least two runs.");
  const c = await api("/api/compare?runs=" + encodeURIComponent(t.join(",")));
  $("#runView").innerHTML = `<h2>Comparison</h2><p class="sub">Green = best of the group for that row.</p><table><tr><th>Metric</th>${c.runs.map(r => `<th>${esc(r)}</th>`).join("")}</tr>
   ${c.rows.filter(r => !P.hideCompare.includes(r.key)).map(r => `<tr><td>${esc(r.metric)} <span class="muted small">(${r.better === "max" ? "higher" : "lower"} is better)</span></td>${r.values.map((v, i) => `<td class="${r.best[i] ? "best" : ""}">${v ?? "—"}</td>`).join("")}</tr>`).join("")}</table>`;
};
$("#dashBtn").onclick = async () => {
  const t = ticked(); if (!t.length) return alert("Tick the runs to include.");
  const r = await post("/api/dashboard", { runs: t }); window.open(r.url, "_blank");
};

$("#expBtn").onclick = async () => {
  const t = ticked(); if (!t.length) return alert("Tick the runs to compare (one or more).");
  $("#expOut").innerHTML = "Building the report (statistics and charts, ~20 s)…";
  try {
    const r = await post("/api/export", { runs: t });
    $("#expOut").innerHTML = `✓ Report ready · best overall: <b>${esc(r.best)}</b>${r.pdf ? ` · <a href="${r.pdf}" target="_blank">Open PDF</a>` : ""}${r.xlsx ? ` · <a href="${r.xlsx}" download>Download Excel</a>` : ""}`;
  } catch (e) { $("#expOut").textContent = "⛔ " + e.message; }
};

// ---------------- RAG ----------------
let ragChart = null;
async function loadRag() {
  const R = await api("/api/rag");
  let h = "";
  if (R.s12.length) {
    h += `<h2>RAG runs (answers generated on the board)</h2>`;
    for (const r of R.s12) {
      const a = r.s12.all, rows = [["All", a], ...Object.entries(r.s12.by_lang).map(([k, v]) => ["Language: " + k, v]), ...Object.entries(r.s12.by_type).map(([k, v]) => ["Type: " + k, v]), ...Object.entries(r.s12.by_doc).map(([k, v]) => ["Document: " + k, v])];
      h += `<div class="card"><b>${esc(r.label)}</b> <span class="mono small muted">${esc(r.name)}</span>
       <div class="grid" style="margin-top:10px">${card("Evidence found", a.hit_at_k_pct?.toFixed(0), "%", "Share of questions whose retrieved passages contain the expected evidence.")}${card("Extra prompt", a.extra_prompt_tokens?.toFixed(0), "tokens", "What the retrieved text adds to every question.")}${card("Extra wait", a.extra_ttft_s?.toFixed(1), "s", "Extra time to the first word, same question with and without RAG.")}${card("Search", a.retrieval_ms?.toFixed(0), "ms", "Time to find the passages.")}</div>
       <table style="margin-top:12px"><tr><th>Group</th><th>Questions</th><th>Evidence found</th><th>MRR</th><th>Extra tokens</th><th>Extra wait (s)</th></tr>${rows.map(([n, x]) => `<tr><td>${esc(n)}</td><td>${x.n}</td><td>${x.hit_at_k_pct == null ? "—" : x.hit_at_k_pct.toFixed(0) + " %"}</td><td>${x.mrr?.toFixed(2) ?? "—"}</td><td>${x.extra_prompt_tokens?.toFixed(0) ?? "—"}</td><td>${x.extra_ttft_s?.toFixed(1) ?? "—"}</td></tr>`).join("")}</table>
       <p class="small">Missed: ${r.misses.length ? esc(r.misses.join(", ")) : "none"}</p></div>`;
    }
  }
  if (R.sweeps.length) {
    const s = R.sweeps[R.sweeps.length - 1];
    h += `<h2>Light-RAG versions (${esc(s.name)})</h2><p class="sub">Retrieval only: how often the context holds the evidence vs how many tokens it adds. Up and to the left is better.</p>
     <canvas id="ragChart" height="110"></canvas>
     <table style="margin-top:12px"><tr><th>Version</th><th>Chunk</th><th>k</th><th>Trim</th><th>Spanish</th><th>English</th><th>Tokens (median)</th><th>Search (ms)</th></tr>
     ${[...new Set(s.rows.map(r => r.variant))].map(v => { const g = l => s.rows.find(r => r.variant === v && r.lang === l) || {}; return `<tr><td class="mono">${esc(v)}</td><td>${g("all").chunk}</td><td>${g("all").k}</td><td>${g("all").trim || "—"}</td><td>${(+g("es").hit_pct).toFixed(0)} %</td><td>${(+g("en").hit_pct).toFixed(0)} %</td><td>${(+g("all").prompt_tokens_median).toFixed(0)}</td><td>${(+g("all").search_ms_median).toFixed(0)}</td></tr>`; }).join("")}</table>`;
    if (s.router.length) h += `<h2>Skip the RAG on chat questions?</h2><p class="sub">If the best passage is less similar than the threshold, answer without RAG. Good threshold: skips most chat, loses almost no technical hits.</p><table><tr><th>Version</th><th>Threshold</th><th>Chat skipped</th><th>Technical skipped</th><th>Hits lost</th></tr>${s.router.filter(r => r.variant === s.rows[0].variant).map(r => `<tr><td class="mono small">${esc(r.variant)}</td><td>${r.threshold}</td><td>${r.chat_skipped_pct} %</td><td>${r.technical_skipped_pct} %</td><td>${r.hits_lost_pct} %</td></tr>`).join("")}</table>`;
  }
  $("#ragBox").innerHTML = h || "No RAG results on the Mac yet. Copy a RAG run or a rag-sweep folder from Board → Runs on the board.";
  if (R.sweeps.length && typeof Chart !== "undefined") {
    const s = R.sweeps[R.sweeps.length - 1], vs = [...new Set(s.rows.map(r => r.variant))];
    const ds = ["es", "en"].map((l, i) => ({ label: l === "es" ? "Spanish" : "English", backgroundColor: i ? "#2f5bea" : "#e07a1f", data: vs.map(v => { const r = s.rows.find(x => x.variant === v && x.lang === l); return { x: +r.prompt_tokens_median, y: +r.hit_pct, v }; }) }));
    if (ragChart) ragChart.destroy();
    ragChart = new Chart($("#ragChart"), { type: "scatter", data: { datasets: ds }, options: { plugins: { tooltip: { callbacks: { label: c => `${c.raw.v}: ${c.raw.y}% · ${c.raw.x} tokens` } } }, scales: { x: { title: { display: true, text: "prompt tokens (fewer = faster)" } }, y: { title: { display: true, text: "evidence found (%)" }, min: 0, max: 100 } } } });
  }
}

// ---------------- settings ----------------
const THEMES = { pluton: ["Pluton", "#08111f", "#f4f6fb"], light: ["Light", "#141a2a", "#f6f7f9"], dark: ["Dark", "#0a0e18", "#0f1422"], contrast: ["High contrast", "#000", "#fff"] };
const PLUTON_ORANGE = "#F39200";
const ACCENTS = ["#F39200", "#2f5bea", "#0e7490", "#12805c", "#7a3fd1", "#b42318"];
const TABS = { board: "Board", bench: "Benchmarks", live: "Live", results: "Results", history: "History", rag: "RAG", settings: "Settings" };
let SI = null;
const flash = (sel, txt = "✓ Saved") => { const e = $(sel); e.innerHTML = `<span class="saved">${txt}</span>`; setTimeout(() => e.innerHTML = "", 2500); };
const seg = (sel, opts, val, set) => {
  $(sel).innerHTML = opts.map(([v, l]) => `<button data-v="${v}" class="${String(v) === String(val) ? "on" : ""}">${l}</button>`).join("");
  $(sel).querySelectorAll("button").forEach(b => b.onclick = () => { set(isNaN(+b.dataset.v) ? b.dataset.v : +b.dataset.v); savePrefs(); renderSettings(); });
};
const checks = (sel, items, isOn, toggle) => {
  $(sel).innerHTML = items.map(([k, l]) => `<label><input type="checkbox" data-k="${esc(k)}" ${isOn(k) ? "checked" : ""}>${esc(l)}</label>`).join("");
  $(sel).querySelectorAll("input").forEach(i => i.onchange = () => { toggle(i.dataset.k, i.checked); });
};
const listToggle = (key, invert) => (k, on) => { const s = new Set(P[key]); (invert ? !on : on) ? s.add(k) : s.delete(k); P[key] = [...s]; savePrefs(); };
async function loadSettings() {
  try { SI = await api("/api/settings"); } catch (e) { SI = null; }
  renderSettings();
}
function renderSettings() {
  $("#sTheme").innerHTML = Object.entries(THEMES).map(([k, [l, nav, bg]]) => `<button class="theme ${P.theme === k ? "on" : ""}" data-k="${k}"><div class="pv"><i style="background:${nav}"></i><div style="background:${bg}"><b style="background:${k === "pluton" ? "linear-gradient(90deg,#F8B133,#E3342F)" : P.accent};width:60%"></b><b style="background:${k === "dark" ? "#2a3347" : "#d0d5dd"};width:80%"></b></div></div><span>${l}</span></button>`).join("");
  $("#sTheme").querySelectorAll(".theme").forEach(b => b.onclick = () => {
    const k = b.dataset.k;
    if (k === "pluton" && P.accent === "#2f5bea") P.accent = PLUTON_ORANGE;          // brand colour with the brand theme
    if (k !== "pluton" && P.theme === "pluton" && P.accent === PLUTON_ORANGE) P.accent = "#2f5bea";
    P.theme = k; savePrefs(); renderSettings();
  });
  $("#sAccent").innerHTML = ACCENTS.map(c => `<button class="sw ${P.accent === c ? "on" : ""}" style="background:${c}" data-c="${c}" title="${c}"></button>`).join("") + `<input type="color" id="sAccentCustom" value="${P.accent}" title="Other colour" style="width:36px;height:32px;padding:2px">`;
  $("#sAccent").querySelectorAll(".sw").forEach(b => b.onclick = () => { P.accent = b.dataset.c; savePrefs(); renderSettings(); });
  $("#sAccentCustom").onchange = e => { P.accent = e.target.value; savePrefs(); renderSettings(); };
  seg("#sZoom", [[90, "S"], [100, "M"], [115, "L"], [130, "XL"], [150, "XXL"]], P.zoom, v => P.zoom = v);
  seg("#sDensity", [["comfortable", "Comfortable"], ["compact", "Compact"]], P.density, v => P.density = v);
  seg("#sRefresh", [[15, "15 s"], [30, "30 s"], [60, "1 min"], [120, "2 min"]], P.refreshS, v => P.refreshS = v);
  $("#sMeanings").checked = P.meanings; $("#sMeanings").onchange = e => { P.meanings = e.target.checked; savePrefs(); };
  $("#sPatch").checked = P.patch; $("#sPatch").onchange = e => { P.patch = e.target.checked; savePrefs(); };
  $("#sClock").checked = P.clock24; $("#sClock").onchange = e => { P.clock24 = e.target.checked; savePrefs(); };
  $("#sStart").innerHTML = Object.entries(TABS).map(([k, l]) => `<option value="${k}" ${P.startTab === k ? "selected" : ""}>${l}</option>`).join("");
  $("#sStart").onchange = e => { P.startTab = e.target.value; savePrefs(); };
  checks("#sBoardCards", Object.entries(BOARD_CARDS), k => P.boardCards.includes(k), listToggle("boardCards"));
  checks("#sLive", Object.entries(LIVE_PANELS), k => P.livePanels.includes(k), listToggle("livePanels"));
  const cardKeys = SI ? SI.card_keys.map(c => [c.key, c.title]) : [];
  checks("#sResCards", cardKeys, k => !P.hideCards.includes(k), listToggle("hideCards", true));
  const cmpKeys = SI ? SI.compare_keys.map(c => [c.key, c.title]) : [];
  checks("#sCmpRows", cmpKeys, k => !P.hideCompare.includes(k), listToggle("hideCompare", true));
  [["#sWarm", "tempWarn"], ["#sHot", "tempHot"], ["#sAmb", "qAmb"], ["#sNote", "qNote"], ["#sThink", "qThink"]].forEach(([s, k]) => {
    $(s).value = P[k]; $(s).onchange = e => { P[k] = e.target.type === "number" ? +e.target.value : e.target.value; savePrefs(); };
  });
  const askPerm = on => { if (on && "Notification" in window && Notification.permission === "default") Notification.requestPermission(); };
  $("#sNotifyDone").checked = P.notifyDone; $("#sNotifyDone").onchange = e => { P.notifyDone = e.target.checked; askPerm(P.notifyDone); savePrefs(); };
  $("#sNotifyHot").checked = P.notifyHot; $("#sNotifyHot").onchange = e => { P.notifyHot = e.target.checked; askPerm(P.notifyHot); savePrefs(); };
  if (!SI) { $("#sConnOk").textContent = "Cannot read the app settings."; return; }
  const C = SI.config;
  $("#sPoll").value = C.poll_s; $("#sPollM").value = C.poll_measuring_s;
  $("#sHost").value = C.host; $("#sBenchDir").value = C.bench_dir; $("#sLocal").value = C.local_runs;
  const fm = C.export_formats || ["pdf", "xlsx"];
  checks("#sFormats", [["pdf", "PDF report"], ["xlsx", "Excel workbook"]], k => fm.includes(k), () => {});
  const secs = C.export_sections || Object.keys(SI.sections);
  checks("#sSections", Object.entries(SI.sections), k => secs.includes(k), () => {});
  renderWeights(C.export_weights || SI.weights_default);
}
const W_LABEL = { speed: "Writing speed", pass_uso_real: "Pass, real use", pass_educativo: "Pass, educational", prefill: "Reading speed", energy: "Energy per pass", heat: "Max temperature", users: "Several users", load: "Cold load", idle_power: "Power at rest", rag: "RAG evidence found" };
function renderWeights(w) {
  const keys = Object.keys(W_LABEL);
  const tot = keys.reduce((a, k) => a + (+w[k] || 0), 0) || 1;
  $("#sWeights").innerHTML = keys.map(k => `<div class="wrow"><span>${W_LABEL[k]}</span><input type="range" min="0" max="50" step="5" value="${Math.round((+w[k] || 0) * 100)}" data-w="${k}"><b>${Math.round(100 * (+w[k] || 0) / tot)}%</b></div>`).join("");
  $("#sWeights").querySelectorAll("input").forEach(i => i.oninput = () => { const nw = {}; $("#sWeights").querySelectorAll("input").forEach(x => nw[x.dataset.w] = +x.value / 100); renderWeights(nw); });
}
const curWeights = () => { const w = {}; $("#sWeights").querySelectorAll("input").forEach(x => { if (+x.value > 0) w[x.dataset.w] = +x.value / 100; }); return w; };
const checked = sel => [...$(sel).querySelectorAll("input:checked")].map(i => i.dataset.k);
$("#sWDefault").onclick = () => renderWeights(SI.weights_default);
$("#sSaveRep").onclick = async () => {
  const f = checked("#sFormats"), s = checked("#sSections");
  if (!f.length) return alert("Choose at least one file type.");
  SI = await post("/api/settings", { export_formats: f, export_sections: s.length === Object.keys(SI.sections).length ? null : s, export_weights: curWeights() });
  flash("#sRepOk");
};
$("#sSavePoll").onclick = async () => { SI = await post("/api/settings", { poll_s: +$("#sPoll").value, poll_measuring_s: +$("#sPollM").value }); renderSettings(); flash("#sPollOk"); };
$("#sTest").onclick = async () => {
  $("#sConnOk").textContent = "Testing…";
  try {
    const r = await post("/api/settings/test", { host: $("#sHost").value, bench_dir: $("#sBenchDir").value });
    $("#sConnOk").innerHTML = r.ok ? (r.bench_found ? `<span class="saved">✓ Board answers and the benchmark folder is there</span>` : `<span class="badge warn">Board answers, but no bench.py in that folder</span>`) : `<span class="badge bad">No answer: ${esc(r.output)}</span>`;
  } catch (e) { $("#sConnOk").textContent = "⛔ " + e.message; }
};
$("#sSaveConn").onclick = async () => {
  SI = await post("/api/settings", { host: $("#sHost").value.trim(), bench_dir: $("#sBenchDir").value.trim(), local_runs: $("#sLocal").value.trim() });
  flash("#sConnOk"); refreshStatus();
};
$("#sRestart").onclick = async () => {
  $("#sRestartOk").textContent = "Restarting…";
  try { await post("/api/restart", {}); } catch (e) {}
  for (let i = 0; i < 40; i++) { await new Promise(r => setTimeout(r, 500)); try { await api("/api/settings"); location.reload(); return; } catch (e) {} }
  $("#sRestartOk").textContent = "It did not come back. Open 'Configurar Estigia Lab' in the BENCHAPPV1 folder.";
};
$("#sExport").onclick = () => { const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([JSON.stringify(P, null, 2)], { type: "application/json" })); a.download = "estigia-lab-settings.json"; a.click(); };
$("#sImport").onchange = async e => { try { P = { ...PREF_DEFAULTS, ...JSON.parse(await e.target.files[0].text()) }; savePrefs(); renderSettings(); } catch (err) { alert("That file is not an Estigia Lab settings file."); } };
$("#sReset").onclick = () => { if (confirm("Reset look and layout to the defaults?")) { P = { ...PREF_DEFAULTS }; savePrefs(); renderSettings(); } };

// ---------------- history ----------------
let HIST = null;
const fmtDate = s => s ? new Date(s).toLocaleString([], { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: !P.clock24 }) : "—";
const nf = v => v == null ? "—" : (typeof v === "number" ? (Math.abs(v) >= 100 ? v.toFixed(0) : +v.toFixed(2)) : esc(v));
const statusBadge = s => s === "complete" ? '<span class="badge good">complete</span>' : `<span class="badge warn">${esc(s || "?")}</span>`;
function crumbs(parts) { $("#hCrumbs").innerHTML = parts.map(([l, fn], i) => i < parts.length - 1 ? `<a data-c="${i}">${esc(l)}</a>` : `<b>${esc(l)}</b>`).join("  ›  "); $("#hCrumbs").querySelectorAll("a").forEach(a => a.onclick = parts[+a.dataset.c][1]); }
async function hHome() {
  crumbs([["History", hHome]]);
  try { HIST = await api("/api/history"); } catch (e) { $("#hBody").textContent = e.message; return; }
  const keys = ["speed", "pass_uso_real", "heat", "energy"];
  const BEST = { speed: "Fastest writing (tok/s)", pass_uso_real: "Best pass, real use (%)", heat: "Coolest max (°C)", energy: "Least energy / pass (Wh)" };
  $("#hBody").innerHTML = `<h1>History</h1><p class="sub">Every benchmark copied to the Mac, grouped by model. Open a model to see its benchmarks, open a benchmark to see each part.</p>
   <div class="row" style="margin-bottom:14px"><button class="primary" id="hCmp">⚖️ Compare two benchmarks</button>
     ${HIST.models.reduce((a, m) => a + m.n_copyable, 0) ? `<button id="hCopyAll">⬇ Copy every finished run from the board to the Mac (${HIST.models.reduce((a, m) => a + m.n_copyable, 0)})</button><span id="hCopyOut" class="small"></span>` : ""}
     ${HIST.board_connected ? "" : '<span class="muted small">Board not connected: showing only the runs already on the Mac.</span>'}</div>
   ${HIST.models.length ? `<div class="grid">${HIST.models.map(m => `<div class="card mcard" data-m="${esc(m.model)}"><div class="name">${esc(m.model)}</div>
     <div class="m">${m.n_full} full benchmark${m.n_full === 1 ? "" : "s"} · ${m.n_runs} run${m.n_runs === 1 ? "" : "s"} in total${m.thinking.length ? " · thinking " + m.thinking.join("/") : ""}</div>
     <div class="kv">${keys.filter(k => m.best[k] != null).map(k => `<span>${BEST[k]}</span><b>${nf(m.best[k])}</b>`).join("")}</div>
     ${m.n_board ? `<div class="m" style="margin-top:8px"><span class="badge warn">${m.n_board} on the board, not on the Mac yet</span></div>` : ""}
     <div class="help" style="margin-top:10px">Last: ${fmtDate(m.last)}</div></div>`).join("")}</div>` : `<div class="card">No runs yet${HIST.board_connected ? "" : " (the board is not connected, so only the Mac copies are listed)"}.</div>`}`;
  $("#hBody").querySelectorAll("[data-m]").forEach(c => c.onclick = () => hModel(c.dataset.m));
  $("#hCmp").onclick = () => hCompare();
  if ($("#hCopyAll")) $("#hCopyAll").onclick = () => copyRuns(HIST.models.flatMap(m => m.runs).filter(r => r.copyable), "#hCopyOut", hHome);
}
async function copyRuns(runs, outSel, after) {
  for (let i = 0; i < runs.length; i++) {
    $(outSel).textContent = ` Copying ${i + 1} of ${runs.length}: ${runs[i].name}…`;
    try { await post("/api/pull", { name: runs[i].name }); } catch (e) { $(outSel).textContent = " ⛔ " + e.message; return; }
  }
  $(outSel).textContent = " ✓ Done";
  after();
}
function hModel(model) {
  const m = HIST.models.find(x => x.model === model); if (!m) return hHome();
  crumbs([["History", hHome], [model, () => hModel(model)]]);
  const SHORT = { speed: "Writing tok/s", prefill: "Reading tok/s", load: "Cold load s", pass_uso_real: "Pass real use %", pass_educativo: "Pass educ. %", users: "Users tok/s", heat: "Max °C", idle_power: "Rest W", energy: "Wh / pass", rag: "RAG %" };
  const cols = HIST.compare_keys.filter(c => !P.hideCompare.includes(c.key) && m.runs.some(r => r.metrics[c.key] != null));
  const groups = [["Full benchmarks (every suite)", "Full benchmark", "All the suites of the method. Download the whole run, or open it and download each suite as a CSV."],
    ["Single-suite runs · chat (S10 satellite pass + S11 several users)", "Chat parts", "Only the chat suites, e.g. with thinking on."],
    ["Single-suite runs · RAG (S12)", "RAG", "Questions on the mission documents, with and without retrieved context."],
    ["Partial and test runs", "Partial / test", "Smoke tests and incomplete runs."]]
    .map(([title, kind, help]) => [title, m.runs.filter(r => r.kind === kind), help]).filter(g => g[1].length);
  const copyable = m.runs.filter(r => r.copyable);
  $("#hBody").innerHTML = `<h1 class="mono" style="font-size:26px">${esc(model)}</h1><p class="sub">${m.n_runs} runs. Green = best value of this model for that column. Tick two to compare them.</p>
   <div class="row" style="margin-bottom:6px"><button class="primary" id="hCmpT">⚖️ Compare ticked</button><button id="hRepT">⬇ Report of ticked (PDF + Excel)</button>
     ${copyable.length ? `<button id="hCopyM">⬇ Copy ${copyable.length} finished run${copyable.length > 1 ? "s" : ""} from the board</button>` : ""}<span id="hRepOut" class="small"></span></div>
   ${groups.map(([g, rs, help]) => `<h2>${g}</h2><p class="help" style="margin-top:-4px">${help}</p><div style="overflow:auto"><table><tr><th></th><th>Date</th><th>Stage</th><th>Thinking</th><th>Room</th>${cols.map(c => `<th title="${esc(c.title)}">${SHORT[c.key] || esc(c.title)}</th>`).join("")}<th>Status</th><th>Where</th><th></th></tr>
     ${rs.map(r => `<tr><td>${r.where === "board" ? "" : `<input type="checkbox" data-ht="${esc(r.name)}">`}</td><td class="small" style="white-space:nowrap">${fmtDate(r.started)}<div class="muted">${r.duration_h != null ? r.duration_h + " h" : ""}</div></td><td class="small" title="${esc(r.note || "")}" style="max-width:190px">${esc(r.stage || "")}<div class="muted" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(r.note || "")}</div></td><td>${r.think || "—"}</td><td>${r.ambient_c ?? "—"} °C</td>
       ${cols.map(c => `<td class="${r.metrics[c.key] != null && r.metrics[c.key] === m.best[c.key] && rs.length > 1 ? "best" : ""}">${nf(r.metrics[c.key])}</td>`).join("")}<td>${statusBadge(r.status)}</td>
       <td>${r.where === "board" ? '<span class="badge warn">board</span>' : '<span class="badge good">Mac</span>'}</td>
       <td style="white-space:nowrap">${r.where === "board"
         ? (r.copyable ? `<button data-copy="${esc(r.name)}">⬇ Copy to Mac</button>` : '<span class="muted small">still running</span>')
         : `<button data-open="${esc(r.name)}">Open</button> <a class="btn" href="/api/download?name=${encodeURIComponent(r.name)}" title="All files of this run (.zip)">⬇ zip</a>`}</td></tr>`).join("")}</table></div>`).join("")}
   ${copyable.length ? '<p class="help">Runs marked "board" are still only on the CM5: copy them to the Mac to see their results and download them.</p>' : ""}`;
  $("#hBody").querySelectorAll("[data-open]").forEach(b => b.onclick = () => hRun(b.dataset.open, model));
  const reload = async () => { HIST = await api("/api/history"); hModel(model); };
  $("#hBody").querySelectorAll("[data-copy]").forEach(b => b.onclick = () => copyRuns([{ name: b.dataset.copy }], "#hRepOut", reload));
  if ($("#hCopyM")) $("#hCopyM").onclick = () => copyRuns(copyable, "#hRepOut", reload);
  const t = () => [...$("#hBody").querySelectorAll("[data-ht]:checked")].map(x => x.dataset.ht);
  $("#hCmpT").onclick = () => { const x = t(); if (x.length !== 2) return alert("Tick exactly two benchmarks."); hCompare(x[0], x[1], model); };
  $("#hRepT").onclick = async () => { const x = t(); if (!x.length) return alert("Tick one or more benchmarks."); $("#hRepOut").textContent = "Building (~20 s)…";
    try { const r = await post("/api/export", { runs: x }); $("#hRepOut").innerHTML = `✓ ${r.pdf ? `<a href="${r.pdf}" target="_blank">PDF</a>` : ""} ${r.xlsx ? `· <a href="${r.xlsx}" download>Excel</a>` : ""}`; } catch (e) { $("#hRepOut").textContent = "⛔ " + e.message; } };
}
async function hRun(name, model) {
  let d; try { d = await api("/api/history/run?name=" + encodeURIComponent(name)); } catch (e) { return alert(e.message); }
  crumbs([["History", hHome], [model, () => hModel(model)], [fmtDate(d.started) + " · " + d.kind, () => hRun(name, model)]]);
  const cards = d.cards.filter(c => !P.hideCards.includes(c.key.startsWith("pass_") ? "pass" : c.key));
  const dl = (s, l) => `<a class="btn" href="/api/download?name=${encodeURIComponent(name)}${s ? "&suite=" + encodeURIComponent(s) : ""}">${l}</a>`;
  $("#hBody").innerHTML = `<h1>${esc(d.label)}</h1><p class="sub">${esc(d.kind)} · ${fmtDate(d.started)} → ${d.finished ? hm(new Date(d.finished)) : "—"} · room ${d.ambient_c ?? "—"} °C${d.note ? " · " + esc(d.note) : ""} · ${statusBadge(d.status)}</p>
   <div class="row" style="margin-bottom:14px">${dl("", "⬇ Download the whole benchmark (.zip)")}<button id="hRep1">⬇ Report (PDF + Excel)</button><button id="hCmp1">⚖️ Compare with…</button><span id="hRepOut" class="small"></span></div>
   <h2>Totals</h2><div class="grid">${cards.map(c => card(c.title, c.value, c.unit, esc(c.meaning), c.verdict, c.level)).join("")}</div>
   ${d.verdicts.length ? `<h2>Diagnosis</h2><div class="card small">${d.verdicts.map(v => `• <b>${esc(v.signal)}</b>: ${esc(v.then)}`).join("<br>")}</div>` : ""}
   ${d.warnings.length ? `<h2>Warnings</h2><div class="card small">${d.warnings.map(w => "• " + esc(w)).join("<br>")}</div>` : ""}
   <h2>Each part (suite)</h2><p class="help">Click a part to open it. Each one can be downloaded as a CSV with every single measurement.</p>
   ${d.suites.map(s => `<details class="suite"><summary><span class="tag">${esc(s.suite.split("_")[0])}</span><b>${esc(s.title)}</b><span class="muted small">${esc(s.what)}</span><span class="spacer"></span><span class="small muted">${s.requests ? s.requests + " measurements" : ""}</span></summary>
     <div class="inner">${s.tables.map(t => `<div class="sub2">${esc(t.title)}</div><div style="overflow:auto"><table><tr>${t.cols.map(c => `<th>${esc(c)}</th>`).join("")}</tr>${t.rows.map(r => `<tr>${r.map(v => `<td>${nf(v)}</td>`).join("")}</tr>`).join("")}</table></div>`).join("") || '<p class="muted">No summary table for this part.</p>'}
     ${s.requests ? dl(s.suite, "⬇ CSV of this part") : ""}</div></details>`).join("")}
   <p class="help" style="margin-top:14px">Files in the run: ${d.files.map(esc).join(" · ")}</p>`;
  $("#hCmp1").onclick = () => hCompare(name, null, model);
  $("#hRep1").onclick = async () => { $("#hRepOut").textContent = "Building (~20 s)…"; try { const r = await post("/api/export", { runs: [name] }); $("#hRepOut").innerHTML = `✓ ${r.pdf ? `<a href="${r.pdf}" target="_blank">PDF</a>` : ""} ${r.xlsx ? `· <a href="${r.xlsx}" download>Excel</a>` : ""}`; } catch (e) { $("#hRepOut").textContent = "⛔ " + e.message; } };
}
async function hCompare(a, b, model) {
  if (!HIST) HIST = await api("/api/history");
  const all = HIST.models.flatMap(m => m.runs);
  crumbs([["History", hHome], ...(model ? [[model, () => hModel(model)]] : []), ["Compare", () => hCompare(a, b, model)]]);
  const opts = sel => `<option value="">— choose —</option>` + HIST.models.map(m => `<optgroup label="${esc(m.model)}">${m.runs.filter(r => r.where !== "board").map(r => `<option value="${esc(r.name)}" ${r.name === sel ? "selected" : ""}>${esc(m.model)} · ${esc(fmtDate(r.started))} · ${esc(r.kind)} · ${esc(r.stage || "")}${r.think ? " · think " + r.think : ""}</option>`).join("")}</optgroup>`).join("");
  $("#hBody").innerHTML = `<h1>Compare two benchmarks</h1><p class="sub">Choose any two, of the same model or of different models.</p>
   <div class="card vs"><label><span class="pill a">A</span><br><select id="cA" style="width:100%">${opts(a)}</select></label><div class="mid">vs</div><label><span class="pill b">B</span><br><select id="cB" style="width:100%">${opts(b)}</select></label></div>
   <div id="cOut"></div>`;
  const go = async () => {
    const A = $("#cA").value, B = $("#cB").value; if (!A || !B) { $("#cOut").innerHTML = ""; return; }
    if (A === B) { $("#cOut").innerHTML = `<p class="muted">Choose two different benchmarks.</p>`; return; }
    let c; try { c = await api(`/api/history/compare?a=${encodeURIComponent(A)}&b=${encodeURIComponent(B)}`); } catch (e) { $("#cOut").textContent = e.message; return; }
    const ch = (v, good) => v == null ? '<span class="same">—</span>' : `<span class="${good == null ? "same" : good ? "up" : "down"}">${v > 0 ? "+" : ""}${v}%</span>`;
    const lead = c.wins.A === c.wins.B ? "It is a tie on the key metrics." : `<b>${c.wins.A > c.wins.B ? "A" : "B"}</b> is better on ${Math.max(c.wins.A, c.wins.B)} of ${c.wins.A + c.wins.B} key metrics.`;
    $("#cOut").innerHTML = `<div class="card" style="margin-top:14px"><span class="pill a">A</span> ${esc(c.a.label)} <span class="muted small">· ${fmtDate(c.a.started)} · ${esc(c.a.note || "")}</span><br><span class="pill b">B</span> ${esc(c.b.label)} <span class="muted small">· ${fmtDate(c.b.started)} · ${esc(c.b.note || "")}</span>
       <p style="margin:10px 0 0">${lead} ${c.same_method ? "" : '<span class="badge warn">Different method versions: compare with care</span>'}</p></div>
     <div class="row" style="margin:12px 0"><button id="cRep">⬇ Report of A vs B (PDF + Excel)</button><button id="cSwap">⇄ Swap A and B</button><span id="cRepOut" class="small"></span></div>
     <h2>Key metrics</h2><table><tr><th>Metric</th><th><span class="pill a">A</span></th><th><span class="pill b">B</span></th><th>Change B vs A</th><th>Better</th></tr>
     ${c.rows.filter(r => !P.hideCompare.includes(r.key)).map(r => `<tr><td>${esc(r.metric)} <span class="muted small">(${r.better === "max" ? "higher" : "lower"} is better)</span></td><td class="${r.winner === "A" ? "best" : ""}">${nf(r.a)}</td><td class="${r.winner === "B" ? "best" : ""}">${nf(r.b)}</td><td>${ch(r.change_pct, r.winner == null ? null : r.winner === "B")}</td><td>${r.winner ? `<span class="pill ${r.winner.toLowerCase()}">${r.winner}</span>` : "="}</td></tr>`).join("")}</table>
     <h2>Part by part</h2><p class="help">Same measurement in both benchmarks. Green: B is better by more than 3 %; red: B is worse.</p>
     ${c.suites.map(s => `<details class="suite"><summary><span class="tag">${esc(s.suite.split("_")[0])}</span><b>${esc(s.title)}</b><span class="spacer"></span><span class="small muted">${s.lines.length} cases</span></summary><div class="inner" style="overflow:auto">
       <table><tr><th>Case</th><th>Metric</th><th>A</th><th>B</th><th>Change</th></tr>${s.lines.flatMap(l => l.values.map((v, i) => `<tr><td>${i ? "" : esc(l.case)}</td><td>${esc(v.metric)}</td><td>${nf(v.a)}</td><td>${nf(v.b)}</td><td>${ch(v.change_pct, v.b_better)}</td></tr>`)).join("")}</table></div></details>`).join("") || '<p class="muted">No measurements in common.</p>'}`;
    $("#cSwap").onclick = () => { $("#cA").value = B; $("#cB").value = A; go(); };
    $("#cRep").onclick = async () => { $("#cRepOut").textContent = "Building (~20 s)…"; try { const r = await post("/api/export", { runs: [A, B] }); $("#cRepOut").innerHTML = `✓ ${r.pdf ? `<a href="${r.pdf}" target="_blank">PDF</a>` : ""} ${r.xlsx ? `· <a href="${r.xlsx}" download>Excel</a>` : ""}`; } catch (e) { $("#cRepOut").textContent = "⛔ " + e.message; } };
  };
  $("#cA").onchange = go; $("#cB").onchange = go; go();
}

// ---------------- start ----------------
["#qAmb", "#qNote", "#qThink"].forEach(s => $(s).addEventListener("input", e => e.target.dataset.touched = 1));
applyPrefs();
refreshStatus().then(() => show(P.startTab || "board"));
