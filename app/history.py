"""History: runs grouped by model, the detail of one benchmark per suite, and A-vs-B comparison.

Reads only the run folders copied to the Mac (never the board).
"""
import csv
import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

import summarize

SUITES = {
    "S0_system": ("System", "Hardware, software and settings of the run."),
    "S1_idle": ("At rest", "Power, temperature and memory with nothing to do."),
    "S2_load": ("Model load", "Time to load the model: cold (after power-on) and warm."),
    "S3_prefill": ("Reading the question", "Reading speed for questions of different lengths."),
    "S4_generation": ("Writing the answer", "Writing speed for answers of different lengths."),
    "S5_matrix": ("Question × answer sizes", "Every combination of question and answer length: the base of the latency model."),
    "S8_soak": ("Continuous use (heat)", "Minutes of non-stop answers: how hot it gets and how much speed it loses."),
    "S9_threads": ("CPU threads", "Same work with 1 to 4 cores, to check the 3-thread choice."),
    "S10_pass": ("Satellite pass", "Real passes simulated: people ask at random times during ~5.5 min of contact."),
    "S11_concurrency": ("Several users", "1, 2 or 4 people asking at the same time."),
    "S12_rag": ("RAG", "Questions on the mission documents, with and without retrieved context."),
}
# Columns shown for the measurement groups, in order, with a readable name.
GROUP_COLS = [("variant", "Case"), ("p_target", "Question tok"), ("n_target", "Answer tok"), ("n", "Repeats"),
              ("ttft_s", "First word (s)"), ("e2e_s", "Full answer (s)"), ("pp_tps_backend", "Reading tok/s"),
              ("tg_tps_client", "Writing tok/s"), ("energy_j", "Energy (J)"), ("power_decode_w", "Power writing (W)"),
              ("temp_end_c", "Temp end (°C)"), ("flags", "Flags")]
KEY_METRICS = ["speed", "prefill", "load", "pass_uso_real", "pass_educativo", "users", "heat", "idle_power", "energy", "rag"]


def _med(v):
    return v.get("med") if isinstance(v, dict) else v


def _round(v, nd=2):
    if isinstance(v, float):
        return round(v, nd if abs(v) < 100 else 0 if abs(v) >= 1000 else 1)
    return v


def _kind(meta, s):
    suites = set(meta.get("suites") or [])
    if any(w in (meta.get("stage") or "").lower() for w in ("smoke", "test", "debug")):
        return "Partial / test"
    if s.get("s12") or suites == {"S12_rag"} or "S12_rag" in suites:
        return "RAG"
    if len(suites) >= 6:
        return "Full benchmark"
    if suites and suites <= {"S10_pass", "S11_concurrency"}:
        return "Chat parts"
    return "Partial / test"


def _run_row(d: Path) -> dict | None:
    try:
        s = summarize.load_run(d)
    except Exception:  # noqa: BLE001
        return None
    m = s.get("meta", {})
    r = summarize.readable(s)
    cards = {c["key"]: c["value"] for c in r["cards"]}
    think = (m.get("plan") or {}).get("inference", {}).get("think")
    dur = None
    try:
        dur = (datetime.fromisoformat(m["finished"]) - datetime.fromisoformat(m["started"])).total_seconds() / 3600
    except Exception:  # noqa: BLE001
        pass
    return {"name": d.name, "label": r["label"], "model": m.get("model") or "?", "stage": m.get("stage"),
            "think": None if think is None else ("on" if think else "off"), "kind": _kind(m, s),
            "started": m.get("started"), "duration_h": _round(dur, 1), "ambient_c": m.get("ambient_temp_c"),
            "note": m.get("note"), "status": m.get("status"), "suites": m.get("suites") or [],
            "method": (m.get("method_hash") or "")[:8], "metrics": {k: cards.get(k) for k in KEY_METRICS},
            "warnings": len(s.get("warnings") or [])}


def _remote_row(name: str, meta: dict) -> dict:
    think = (meta.get("plan") or {}).get("inference", {}).get("think")
    status = meta.get("status") or "running"
    return {"name": name, "label": name, "model": meta.get("model") or "?", "stage": meta.get("stage"),
            "think": None if think is None else ("on" if think else "off"), "kind": _kind(meta, {}),
            "started": meta.get("started"), "duration_h": None, "ambient_c": meta.get("ambient_temp_c"),
            "note": meta.get("note"), "status": status, "suites": meta.get("suites") or [],
            "method": (meta.get("method_hash") or "")[:8], "metrics": {}, "warnings": 0, "where": "board",
            "copyable": status in ("complete", "with_errors", "interrupted")}


def history(runs_dir: Path, remote: list | None = None) -> dict:
    runs = [r for d in sorted(runs_dir.iterdir()) if (d / "summary.json").exists() for r in [_run_row(d)] if r] \
        if runs_dir.exists() else []
    for r in runs:
        r["where"] = "mac"
    local = {r["name"] for r in runs}
    for x in remote or []:
        if x["name"] not in local and x.get("meta"):
            runs.append(_remote_row(x["name"], x["meta"]))
    models = {}
    for r in runs:
        models.setdefault(r["model"], []).append(r)
    out = []
    for model, rs in models.items():
        rs.sort(key=lambda r: r["started"] or "", reverse=True)
        full = [r for r in rs if r["kind"] == "Full benchmark" and r["status"] == "complete"]
        on_board = [r for r in rs if r["where"] == "board"]
        best = {}
        for k, _, better in summarize.COMPARE_KEYS:
            vals = [r["metrics"].get(k) for r in rs if isinstance(r["metrics"].get(k), (int, float))]
            if vals:
                best[k] = (max if better == "max" else min)(vals)
        out.append({"model": model, "runs": rs, "n_runs": len(rs), "n_full": len(full),
                    "n_board": len(on_board), "n_copyable": sum(1 for r in on_board if r.get("copyable")),
                    "last": rs[0]["started"], "best": best,
                    "thinking": sorted({r["think"] for r in rs if r["think"]})})
    out.sort(key=lambda m: m["last"] or "", reverse=True)
    return {"models": out, "compare_keys": [{"key": k, "title": t, "better": b} for k, t, b in summarize.COMPARE_KEYS]}


def _requests(d: Path):
    f = d / "results.jsonl"
    if not f.exists():
        return []
    rows = []
    for line in f.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            r.pop("text", None)
            rows.append(r)
    return rows


def run_detail(d: Path) -> dict:
    s = summarize.load_run(d)
    m = s.get("meta", {})
    r = summarize.readable(s)
    reqs = _requests(d)
    present = list(m.get("suites") or [])
    for x in {q.get("suite") for q in reqs}:
        if x and x not in present:
            present.append(x)
    suites = []
    for su in present:
        title, what = SUITES.get(su, (su, ""))
        block = {"suite": su, "title": title, "what": what, "tables": [],
                 "requests": sum(1 for q in reqs if q.get("suite") == su and not q.get("warmup"))}
        groups = [g for g in s.get("groups") or [] if g.get("suite") == su]
        if groups:
            cols = [(k, t) for k, t in GROUP_COLS if any(g.get(k) not in (None, [], "") for g in groups)]
            block["tables"].append({"title": "Measurements (median of the repeats)", "cols": [t for _, t in cols],
                                    "rows": [[_round(_med(g.get(k))) if k != "flags" else ", ".join(g.get("flags") or [])
                                              for k, _ in cols] for g in groups]})
        if su == "S0_system":
            sysinfo = {k: m.get(k) for k in ("board", "backend", "model", "bench_version", "method_version",
                                             "ambient_temp_c", "temp_start_c", "swap_max_mb", "throttled_end")}
            block["tables"].append({"title": "Run", "cols": ["Item", "Value"], "rows": [[k, v] for k, v in sysinfo.items()]})
        if su == "S1_idle" and s.get("idle"):
            block["tables"].append({"title": "At rest", "cols": ["State", "Power (W)", "CPU %", "RAM used (MB)", "Temp (°C)"],
                                    "rows": [[i.get("label"), i.get("power_w"), i.get("cpu_pct"), i.get("ram_used_mb"),
                                              i.get("temp_c")] for i in s["idle"]]})
        if su == "S2_load" and s.get("load"):
            block["tables"].append({"title": "Load", "cols": ["Mode", "Load (s)", "RAM added (MB)", "Energy (J)"],
                                    "rows": [[k, _round(_med(v.get("load_client_s"))), _round(_med(v.get("ram_delta_mb"))),
                                              _round(_med(v.get("energy_j")))] for k, v in s["load"].items() if isinstance(v, dict)]})
        if su == "S8_soak" and s.get("soak"):
            sk = s["soak"]
            rows = [["Duration (min)", _round((sk.get("duration_s") or 0) / 60, 1)], ["Answers", sk.get("requests")],
                    ["Speed first minute (tok/s)", _round(sk.get("tg_first_min"))], ["Speed last minute (tok/s)", _round(sk.get("tg_last_min"))],
                    ["Speed lost (%)", _round(sk.get("drop_pct"), 1)], ["Start temp (°C)", _round(sk.get("start_temp_c"), 1)],
                    ["Max temp (°C)", _round(sk.get("temp_max_c"), 1)], ["Time to throttling (s)", sk.get("time_to_throttling_s")],
                    ["Lowest CPU clock (MHz)", sk.get("freq_min_mhz")]]
            block["tables"].append({"title": "Continuous use", "cols": ["Item", "Value"], "rows": rows})
        if su == "S10_pass" and s.get("s10"):
            block["tables"].append({"title": "Per profile", "cols": ["Profile", "Answered %", "Questions / pass", "Lost / pass",
                                                                     "Wait p50 (s)", "Wait p95 (s)", "Energy / pass (Wh)", "Max °C"],
                                    "rows": [[p.get("profile"), p.get("served_pct"), _round(p.get("questions_per_pass")),
                                              _round(p.get("lost_per_pass")), _round(p.get("ttft_p50_s")), _round(p.get("ttft_p95_s")),
                                              _round((p.get("energy_per_pass_j") or 0) / 3600), _round(p.get("temp_max_c"), 1)]
                                             for p in s["s10"]]})
        if su == "S11_concurrency" and s.get("s11"):
            block["tables"].append({"title": "Per number of users", "cols": ["Users", "Answers", "Total tok/s", "Per user tok/s",
                                                                             "Wait p50 (s)", "Wait p95 (s)", "Energy / answer (J)"],
                                    "rows": [[u.get("users"), u.get("answers"), _round(u.get("aggregate_tps")), _round(u.get("user_tps")),
                                              _round(u.get("ttft_p50_s")), _round(u.get("ttft_p95_s")), _round(u.get("energy_per_answer_j"))]
                                             for u in s["s11"]]})
        if su == "S12_rag" and s.get("s12"):
            s12 = s["s12"]
            groups12 = [("All", s12.get("all", {}))] + [(f"Language {k}", v) for k, v in (s12.get("by_lang") or {}).items()] \
                + [(f"Type {k}", v) for k, v in (s12.get("by_type") or {}).items()] + [(f"Doc {k}", v) for k, v in (s12.get("by_doc") or {}).items()]
            block["tables"].append({"title": "Retrieval and cost", "cols": ["Group", "Questions", "Evidence found %", "MRR",
                                                                            "Extra prompt tok", "Extra wait (s)"],
                                    "rows": [[n, v.get("n"), _round(v.get("hit_at_k_pct"), 0), _round(v.get("mrr")),
                                              _round(v.get("extra_prompt_tokens"), 0), _round(v.get("extra_ttft_s"))] for n, v in groups12]})
        suites.append(block)
    return {"name": d.name, "label": r["label"], "kind": _kind(m, s), "started": m.get("started"), "finished": m.get("finished"),
            "note": m.get("note"), "ambient_c": m.get("ambient_temp_c"), "status": m.get("status"),
            "cards": r["cards"], "warnings": r["warnings"], "verdicts": r["verdicts"], "suites": suites,
            "files": sorted(p.name for p in d.iterdir() if p.is_file())}


def compare_two(da: Path, db: Path) -> dict:
    """Benchmark A vs B: key metrics with change, and the measurement groups matched by suite + case."""
    A, B = summarize.load_run(da), summarize.load_run(db)
    ra, rb = summarize.readable(A), summarize.readable(B)
    ca, cb = {c["key"]: c["value"] for c in ra["cards"]}, {c["key"]: c["value"] for c in rb["cards"]}
    rows = []
    for k, title, better in summarize.COMPARE_KEYS:
        a, b = ca.get(k), cb.get(k)
        if not isinstance(a, (int, float)) and not isinstance(b, (int, float)):
            continue
        ch = (100 * (b - a) / abs(a)) if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a else None
        winner = None
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a != b:
            winner = "B" if (b > a) == (better == "max") else "A"
        rows.append({"key": k, "metric": title, "better": better, "a": a, "b": b, "change_pct": _round(ch, 1), "winner": winner})
    ga = {(g["suite"], g.get("variant"), g.get("kv")): g for g in A.get("groups") or []}
    gb = {(g["suite"], g.get("variant"), g.get("kv")): g for g in B.get("groups") or []}
    suites = {}
    for key in [k for k in ga if k in gb]:
        a, b = ga[key], gb[key]
        line = {"case": key[1], "values": []}
        for m, t, better in [("ttft_s", "First word (s)", "min"), ("e2e_s", "Full answer (s)", "min"),
                             ("pp_tps_backend", "Reading tok/s", "max"), ("tg_tps_client", "Writing tok/s", "max"),
                             ("energy_j", "Energy (J)", "min")]:
            va, vb = _med(a.get(m)), _med(b.get(m))
            if va is None and vb is None:
                continue
            ch = 100 * (vb - va) / abs(va) if isinstance(va, (int, float)) and isinstance(vb, (int, float)) and va else None
            good = None if ch is None or abs(ch) < 3 else ((ch > 0) == (better == "max"))
            line["values"].append({"metric": t, "a": _round(va), "b": _round(vb), "change_pct": _round(ch, 1), "b_better": good})
        suites.setdefault(key[0], []).append(line)
    wins = {"A": sum(1 for r in rows if r["winner"] == "A"), "B": sum(1 for r in rows if r["winner"] == "B")}
    return {"a": {"name": da.name, "label": ra["label"], "started": A["meta"].get("started"), "note": A["meta"].get("note")},
            "b": {"name": db.name, "label": rb["label"], "started": B["meta"].get("started"), "note": B["meta"].get("note")},
            "same_method": A["meta"].get("method_hash") == B["meta"].get("method_hash"),
            "rows": rows, "wins": wins,
            "suites": [{"suite": k, "title": SUITES.get(k, (k,))[0], "lines": v} for k, v in suites.items()]}


def zip_run(d: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in d.rglob("*"):
            if f.is_file():
                z.write(f, f"{d.name}/{f.relative_to(d)}")
    return buf.getvalue()


def suite_csv(d: Path, suite: str) -> bytes:
    rows = [q for q in _requests(d) if q.get("suite") == suite]
    if suite == "S12_rag" and (d / "s12_rag.jsonl").exists():
        rows = [json.loads(l) for l in (d / "s12_rag.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    cols = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    for r in rows:
        w.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v for k, v in r.items()})
    return ("﻿" + buf.getvalue()).encode("utf-8")
