"""Turn benchmark files into things a person can read: summaries, comparisons, live progress.

Every number that goes to the screen comes with one sentence saying what it means.
Nothing here touches the board: it reads run folders already copied to the Mac, and log
lines the server passes in.
"""
import csv
import json
import re
import statistics as st
from datetime import datetime
from pathlib import Path

import yaml

def _find_bench():
    """The estigia-bench repo: env ESTIGIA_BENCH, the parent folder if the app lives inside the repo,
    or the default location on Antonio's Mac."""
    import os
    for p in [os.environ.get("ESTIGIA_BENCH"), Path(__file__).resolve().parents[1],
              Path.home() / "Desktop/PLUTON/codigo/estigia-bench"]:
        if p and (Path(p).expanduser() / "bench.py").exists():
            return Path(p).expanduser()
    return Path(__file__).resolve().parents[1]


BENCH = _find_bench()
HISTORY = Path(__file__).resolve().parent / "data" / "suite_durations.json"

# Expected minutes per suite (full v1.0 plan, small model). Replaced by what the app
# observes on real runs (HISTORY) as soon as it has seen a suite finish.
DEFAULT_MIN = {"S0_system": 1, "S1_idle": 6, "S2_load": 6, "S3_prefill": 20, "S4_generation": 30,
               "S5_matrix": 45, "S8_soak": 35, "S9_threads": 20, "S10_pass": 60, "S11_concurrency": 12,
               "S12_rag": 210}


def _v(x):
    """Group metrics are stored as {med, q1, q3, n}; plain numbers elsewhere."""
    return x.get("med") if isinstance(x, dict) else x


def _med(v):
    v = [_v(x) for x in v]
    v = [x for x in v if isinstance(x, (int, float))]
    return st.median(v) if v else None


def _r(x, nd=1):
    return None if x is None else round(x, nd)


# --------------------------------------------------------------------------- #
# One run -> readable summary
# --------------------------------------------------------------------------- #
def load_run(run_dir: Path) -> dict:
    s = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    s["_dir"] = str(run_dir)
    return s


def run_label(meta: dict) -> str:
    plan = meta.get("plan", {})
    think = plan.get("inference", {}).get("think")
    t = "" if think is None else (" · thinking on" if think else " · thinking off")
    return f"{meta.get('model')} · {meta.get('stage')}{t}"


def readable(s: dict) -> dict:
    """Cards for the Results tab: title, big number, unit, one-line meaning, verdict."""
    meta, groups = s.get("meta", {}), s.get("groups", [])
    cards = []

    def card(key, title, value, unit, meaning, verdict=None, level="info", detail=None):
        cards.append({"key": key, "title": title, "value": value, "unit": unit, "meaning": meaning,
                      "verdict": verdict, "level": level, "detail": detail})

    s4 = [g for g in groups if g["suite"] == "S4_generation"]
    nmax = max([g.get("n_target") or 0 for g in s4] or [0])
    s4 = [g for g in s4 if (g.get("n_target") or 0) >= min(64, nmax)]
    tg = _med([_v(g.get("tg_tps_client")) or _v(g.get("tg_tps_backend")) for g in s4])
    if tg:
        card("speed", "Writing speed", _r(tg), "tokens/s",
             f"Once it starts answering it writes about {_r(tg * 0.75, 0):.0f} words per second "
             f"(a 100-token answer takes ~{100 / tg:.0f} s).",
             "Comfortable for chat" if tg >= 10 else "Slow for chat", "good" if tg >= 10 else "warn")
    rf = s.get("roofline", {})
    if rf.get("pct"):
        card("ceiling", "Use of the hardware", _r(rf["pct"], 0), "% of the limit",
             f"The CM5 memory can feed at most ~{_r(rf.get('ceiling_tps'))} tokens/s to this model; "
             "above ~85 % there is little left to gain without a smaller model or quantization.",
             None, "info")
    s3 = [g for g in groups if g["suite"] == "S3_prefill"]
    pp = _med([g.get("pp_tps_backend") for g in s3])
    if pp:
        card("prefill", "Reading the question", _r(pp, 0), "tokens/s",
             f"Before the first word it reads the whole prompt: a 1,000-token prompt (e.g. with RAG) "
             f"waits ~{1000 / pp:.0f} s.", None, "good" if pp >= 60 else "warn")
    load = (s.get("load") or {}).get("cold") or {}
    lc = _v(load.get("load_client_s"))
    if lc:
        card("load", "Cold model load", _r(lc), "s",
             "Time to load the model from storage after power-on; LoRa opens 45 s after power-on.",
             "Fits before LoRa opens" if lc < 30 else "Too slow for the pass start", "good" if lc < 30 else "bad")
    for p in s.get("s10") or []:
        served = p.get("served_pct")
        lvl = "good" if served and served >= 90 else ("warn" if served and served >= 60 else "bad")
        card(f"pass_{p['profile']}", f"Satellite pass · {p['profile'].replace('_', ' ')}",
             _r(served, 0), "% answered",
             f"Of ~{_r(p.get('questions_per_pass'), 0)} questions per pass, {_r(p.get('lost_per_pass'), 1)} were "
             f"left without answer. Typical wait to the first word: {_r(p.get('ttft_p50_s'))} s "
             f"(1 in 20 waits more than {_r(p.get('ttft_p95_s'))} s).",
             {"good": "Keeps up with the users", "warn": "Partly overloaded",
              "bad": "Overloaded: most users get no answer"}[lvl], lvl, p)
    s11 = s.get("s11") or []
    if s11:
        best = max(s11, key=lambda x: x.get("aggregate_tps") or 0)
        card("users", "Several users at once", _r(best.get("aggregate_tps")), "tokens/s in total",
             "Total output when several people ask at the same time: "
             + ", ".join(f"{u['users']} user{'s' if u['users'] > 1 else ''} → {_r(u.get('aggregate_tps'))} tok/s, "
                         f"wait {_r(u.get('ttft_p50_s'))} s" for u in s11) + ".", None, "info", s11)
    soak = s.get("soak") or {}
    if soak.get("temp_max_c"):
        tt = soak.get("time_to_throttling_s")
        card("heat", "Heat under continuous use", _r(soak["temp_max_c"], 0), "°C max",
             f"Writing non-stop it reaches {_r(soak['temp_max_c'], 0)} °C"
             + (f" and starts throttling after {tt:.0f} s" if tt else " without throttling")
             + f"; speed changes {_r(soak.get('drop_pct'), 0)} % from the first 30 s to the last minute.",
             "Throttles" if tt else "No throttling", "warn" if tt else "good")
    idle = {i["label"]: i for i in s.get("idle") or []}
    if idle:
        pw = [(k, i.get("power_w")) for k, i in idle.items() if i.get("power_w")]
        if pw:
            card("idle_power", "Power at rest", _r(pw[-1][1], 2), "W",
                 "Board power with the model loaded and nobody asking. "
                 + "; ".join(f"{k}: {_r(v, 2)} W" for k, v in pw) + ".", None, "info")
    e10 = [p.get("energy_per_pass_j") for p in s.get("s10") or [] if p.get("energy_per_pass_j")]
    if e10:
        card("energy", "Energy per pass", _r(st.mean(e10) / 3600, 2), "Wh",
             "Energy of one whole satellite pass (power-on to loss of signal), useful for the power budget.",
             None, "info")
    if s.get("s12"):
        a = s["s12"]["all"]
        card("rag", "RAG: finds the evidence", _r(a.get("hit_at_k_pct"), 0), "% of questions",
             f"Extra prompt with the document: +{_r(a.get('extra_prompt_tokens'), 0)} tokens, "
             f"+{_r(a.get('extra_ttft_s'))} s to the first word. Search time {_r(a.get('retrieval_ms'), 0)} ms.",
             None, "good" if (a.get("hit_at_k_pct") or 0) >= 80 else "warn")
    return {"run": meta.get("run_id"), "label": run_label(meta), "model": meta.get("model"),
            "stage": meta.get("stage"), "note": meta.get("note"), "started": meta.get("started"),
            "finished": meta.get("finished"), "status": meta.get("status"),
            "ambient_c": meta.get("ambient_temp_c"), "method": meta.get("method_version"),
            "cards": cards, "warnings": s.get("warnings", []),
            "verdicts": [v for v in (s.get("diagnosis") or {}).get("verdicts", []) if v.get("hit")]}


COMPARE_KEYS = [("speed", "Writing speed (tok/s)", "max"), ("prefill", "Reading the question (tok/s)", "max"),
                ("load", "Cold load (s)", "min"), ("pass_uso_real", "Pass, real use: % answered", "max"),
                ("pass_educativo", "Pass, educational: % answered", "max"), ("users", "Several users: total tok/s", "max"),
                ("heat", "Max temperature (°C)", "min"), ("idle_power", "Power at rest (W)", "min"),
                ("energy", "Energy per pass (Wh)", "min"), ("rag", "RAG: evidence found (%)", "max")]


def compare(summaries: list[dict]) -> dict:
    rows = []
    for key, title, better in COMPARE_KEYS:
        vals = [next((c["value"] for c in s["cards"] if c["key"] == key), None) for s in summaries]
        nums = [v for v in vals if isinstance(v, (int, float))]
        if not nums:
            continue
        best = (max if better == "max" else min)(nums)
        rows.append({"key": key, "metric": title, "values": vals, "best": [v == best for v in vals], "better": better})
    return {"runs": [s["label"] for s in summaries], "dirs": [s["run"] for s in summaries], "rows": rows}


# --------------------------------------------------------------------------- #
# Live progress and ETA, from log lines
# --------------------------------------------------------------------------- #
_RUN = re.compile(r"^\[(\d\d:\d\d:\d\d)\] run (\S+)")
_SUITE = re.compile(r"^\[(\d\d:\d\d:\d\d)\] === (\S+) ===")
_DONE = re.compile(r"^\[(\d\d:\d\d:\d\d)\] done: (\S+)")


def plan_suites(plan_file: str | None, suites_arg: str | None) -> list[str]:
    if suites_arg:
        return suites_arg.split(",")
    p = BENCH / (plan_file or "config.yaml")
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")).get("suites", [])
    except Exception:  # noqa: BLE001
        return list(DEFAULT_MIN)


def _history() -> dict:
    try:
        return json.loads(HISTORY.read_text())
    except Exception:  # noqa: BLE001
        return {}


def expected_min(suite: str, model: str = "") -> float:
    model = (model or "").replace(":", "-")
    h = _history()
    own = h.get(f"{suite}|{model}")
    if own:
        return _med(own)
    base = _med(h.get(suite)) if h.get(suite) else DEFAULT_MIN.get(suite, 15)
    if re.search(r"(^|[^0-9.])(2|3|4)b", model):     # bigger model than the ones seen: slower
        base *= 1.7
    return base


def learn_durations(lines: list[str]) -> None:
    """Record how long each suite took in completed runs seen in a log (self-calibrating ETA)."""
    h = _history()
    model, cur, t_cur = "", None, None
    seen = set()
    for line in lines:
        m = _RUN.match(line)
        if m:
            model = m.group(2).split("_")[3] if len(m.group(2).split("_")) > 3 else ""
            cur = None
            continue
        m = _SUITE.match(line) or _DONE.match(line)
        if m:
            t = datetime.strptime(m.group(1), "%H:%M:%S")
            if cur and t_cur:
                mins = ((t - t_cur).total_seconds() % 86400) / 60
                key = (cur, model, line)
                if key not in seen and mins > 0.1:
                    seen.add(key)
                    for k in (f"{cur}|{model}", cur):
                        h.setdefault(k, [])
                        if round(mins, 1) not in h[k]:
                            h[k] = (h[k] + [round(mins, 1)])[-10:]
            cur = m.group(2) if line.find("===") > 0 else None
            t_cur = t
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(h, indent=1))


def live(running: dict | None, log_lines: list[str], queue: list[dict]) -> dict:
    """Current run: suites done / current / pending with times, ETA for the run and the queue."""
    now = datetime.now()
    out = {"running": running, "suites": [], "eta_run_min": None, "queue": [], "last_lines": log_lines[-25:]}
    if running:
        # last 'run' block in the log
        start_idx = max([i for i, l in enumerate(log_lines) if _RUN.match(l)] or [0])
        block = log_lines[start_idx:]
        started = {}
        for l in block:
            m = _SUITE.match(l)
            if m:
                started[m.group(2)] = m.group(1)
        model = running.get("model", "")
        suites = plan_suites(running.get("plan"), running.get("suites"))
        current = list(started)[-1] if started else None
        remaining = 0.0
        for su in suites:
            exp = expected_min(su, model)
            if su in started and su != current:
                state, left = "done", 0
            elif su == current:
                t0 = datetime.strptime(started[su], "%H:%M:%S").replace(year=now.year, month=now.month, day=now.day)
                el = ((now - t0).total_seconds() % 86400) / 60
                state, left = "running", max(exp - el, 1)
                out["current_elapsed_min"] = round(el, 1)
            else:
                state, left = "pending", exp
            remaining += left
            out["suites"].append({"suite": su, "state": state, "expected_min": round(exp, 1),
                                  "started": started.get(su), "left_min": round(left, 1)})
        out["eta_run_min"] = round(remaining)
        out["current"] = current
        req = [l for l in block if re.search(r"\] +S\d+-\d+ ", l)]
        out["last_request"] = req[-1].strip() if req else None
    t = out["eta_run_min"] or 0
    for q in queue:
        dur = sum(expected_min(su, q.get("model", "")) for su in plan_suites(q.get("plan"), q.get("suites")))
        t += dur if q["state"] == "pending" else 0
        out["queue"].append({**q, "expected_min": round(dur), "eta_end_min": round(t) if q["state"] == "pending" else None})
    out["eta_all_min"] = round(t)
    return out


def parse_queue(script: str, log_lines: list[str]) -> list[dict]:
    """bench.py run lines of a queue script, marked done/running/pending using its log."""
    from board import parse_bench_cmd
    items = []
    for line in script.splitlines():
        if "bench.py run" in line and not line.strip().startswith("#"):
            cmd = line.split("bench.py", 1)[1].replace("$N", "")
            items.append(parse_bench_cmd("0 bench.py" + cmd))
    started = len([l for l in log_lines if _RUN.match(l)])
    done = len([l for l in log_lines if _DONE.match(l)])
    for i, it in enumerate(items):
        it["state"] = "done" if i < done else ("running" if i < started else "pending")
        it.pop("pid", None)
        it.pop("cmd", None)
    return items


# --------------------------------------------------------------------------- #
# RAG
# --------------------------------------------------------------------------- #
def rag_overview(runs_dir: Path) -> dict:
    sweeps, s12 = [], []
    for d in sorted({p.parent for p in runs_dir.glob("**/summary.csv")}):
        f = d / "summary.csv"
        if f.exists():
            rows = list(csv.DictReader(open(f, encoding="utf-8")))
            meta = json.loads((d / "meta.json").read_text()) if (d / "meta.json").exists() else {}
            router = list(csv.DictReader(open(d / "router.csv", encoding="utf-8"))) if (d / "router.csv").exists() else []
            sweeps.append({"name": d.name, "rows": rows, "meta": meta, "router": router})
    for d in sorted(runs_dir.iterdir(), reverse=True) if runs_dir.exists() else []:
        if (d / "summary.json").exists():
            try:
                s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if s.get("s12"):
                misses = s["s12"].get("misses", [])
                s12.append({"name": d.name, "label": run_label(s.get("meta", {})), "s12": s["s12"],
                            "misses": misses})
    return {"sweeps": sweeps, "s12": s12}
