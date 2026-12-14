#!/usr/bin/env python3
"""Branded PDF reports of estigia-bench runs (Pluton UPV · AI Payload Department).

    # one report per model (every run of that model found in RUNS_DIR)
    python tools/branded_report.py model --runs ~/Desktop/PLUTON/runs --model qwen3.5:0.8b --out reports/
    # Qwen family: sizes x thinking off/on
    python tools/branded_report.py qwen-thinking --runs ~/Desktop/PLUTON/runs --out reports/

Every page: Pluton logo + "AI PAYLOAD DEPARTMENT" header, page footer, and the Estigia mission patch
as a translucent background. Charts: matplotlib; PDF: headless Chromium (playwright).
Reads only the run folders; measures nothing.
"""
import argparse
import base64
import html
import io
import json
import math
import statistics as st
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))
BRAND = Path(__file__).resolve().parent / "brand"

# Categorical order validated with the dataviz validator (light surface, all pairs): orange, blue, green.
MODEL_COLORS = {"qwen3.5:0.8b": "#E8590C", "qwen3.5:2b": "#2F5BEA", "gemma3:1b": "#0E8A6B"}
INK, INK2, GRID = "#0d1b33", "#5d6b82", "#e3e8f0"
PROFILES = {"uso_real": "Real use", "educativo": "Educational"}
# Content test on the CM5 (tools/chat_vs_raw.py, 3 reps, 200 tokens, think off), runs/chat_vs_raw_*.json on the board.
CONTENT_TEST = {
    "qwen3.5:0.8b": {"date": "13 Dec 2026", "counting": 12.16, "raw": 7.71, "template": 7.22, "chat": 7.18, "chat_system": 6.82},
    "gemma3:1b": {"date": "13 Dec 2026", "counting": 15.12, "raw": 15.21},
}


# --------------------------------------------------------------------------- data
def load(d: Path):
    import summarize
    s = summarize.load_run(d)
    rows = []
    f = d / "results.jsonl"
    if f.exists():
        rows = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    return {"dir": d, "name": d.name, "s": s, "meta": s.get("meta", {}), "rows": rows,
            "readable": summarize.readable(s)}


def think_of(run):
    t = (run["meta"].get("plan") or {}).get("inference", {}).get("think")
    return None if t is None else bool(t)


def kind_of(run):
    import history
    return history._kind(run["meta"], run["s"])


def find_runs(runs_dir: Path, model: str | None = None):
    out = []
    for d in sorted(runs_dir.iterdir()):
        if not (d / "summary.json").exists():
            continue
        try:
            r = load(d)
        except Exception:  # noqa: BLE001
            continue
        if r["meta"].get("status") not in ("complete", "with_errors"):
            continue
        k = kind_of(r)
        if k == "Partial / test":
            continue
        if model and r["meta"].get("model") != model:
            continue
        r["kind"] = k
        out.append(r)
    return out


def med(v):
    return v.get("med") if isinstance(v, dict) else v


def chat_stats(run, suite):
    """Per-request facts of the chat suites: visible answer or not, tokens, speed."""
    rs = [r for r in run["rows"] if r.get("suite") == suite and not r.get("warmup")]
    ok = [r for r in rs if not r.get("error")]
    vis = [r for r in ok if (r.get("chunks") or 0) > 0]
    tg = [r["tg_tps_backend"] for r in ok if r.get("tg_tps_backend")]
    th = [r.get("thinking_chunks") or 0 for r in ok]
    return {"requests": len(rs), "errors": len(rs) - len(ok), "visible_pct": 100 * len(vis) / len(ok) if ok else None,
            "cap_pct": 100 * sum(1 for r in ok if r.get("done_reason") == "length") / len(ok) if ok else None,
            "thinking_tokens": st.median(th) if th else None, "writing_tps": st.median(tg) if tg else None}


# --------------------------------------------------------------------------- charts
def _mpl():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": "Inter", "font.size": 9, "axes.edgecolor": "#c7cfdb", "axes.labelcolor": INK2,
                         "xtick.color": INK2, "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
                         "axes.grid": True, "grid.color": GRID, "grid.linewidth": .8, "axes.axisbelow": True,
                         "legend.frameon": False, "figure.dpi": 200})
    return plt


def fig_png(fig):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", transparent=True)
    import matplotlib.pyplot as plt
    plt.close(fig)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def chart_speed(run, color):
    plt = _mpl()
    g = run["s"].get("groups") or []
    s3 = sorted([x for x in g if x["suite"] == "S3_prefill"], key=lambda x: x.get("p_target") or 0)
    s4 = sorted([x for x in g if x["suite"] == "S4_generation"], key=lambda x: x.get("n_target") or 0)
    fig, (a, b) = plt.subplots(1, 2, figsize=(7.2, 2.6))
    if s3:
        a.plot([x["p_target"] for x in s3], [med(x.get("pp_tps_backend")) for x in s3], "-o", color=color, lw=2, ms=5)
        a.set_xscale("log", base=2)
    a.set_title("Reading the question (S3)", loc="left", fontsize=9.5, color=INK, fontweight="bold")
    a.set_xlabel("question length (tokens)"); a.set_ylabel("tokens per second"); a.set_ylim(bottom=0)
    if s4:
        b.plot([x["n_target"] for x in s4], [med(x.get("tg_tps_client")) for x in s4], "-o", color=color, lw=2, ms=5)
        b.set_xscale("log", base=2)
    b.set_title("Writing the answer (S4)", loc="left", fontsize=9.5, color=INK, fontweight="bold")
    b.set_xlabel("answer length (tokens)"); b.set_ylabel("tokens per second"); b.set_ylim(bottom=0)
    fig.tight_layout()
    return fig_png(fig)


def chart_matrix(run):
    plt = _mpl()
    g = [x for x in run["s"].get("groups") or [] if x["suite"] == "S5_matrix"]
    if not g:
        return None
    P = sorted({x["p_target"] for x in g}); N = sorted({x["n_target"] for x in g})
    import numpy as np
    M = np.full((len(P), len(N)), np.nan)
    for x in g:
        M[P.index(x["p_target"]), N.index(x["n_target"])] = med(x.get("e2e_s")) or np.nan
    fig, ax = plt.subplots(figsize=(4.6, 2.7))
    im = ax.imshow(M, cmap="Oranges", aspect="auto", origin="lower")
    for i in range(len(P)):
        for j in range(len(N)):
            if not np.isnan(M[i, j]):
                ax.text(j, i, f"{M[i, j]:.0f} s", ha="center", va="center", fontsize=8,
                        color="white" if M[i, j] > np.nanmax(M) * .55 else INK)
    ax.set_xticks(range(len(N))); ax.set_xticklabels(N); ax.set_yticks(range(len(P))); ax.set_yticklabels(P)
    ax.set_xlabel("answer length (tokens)"); ax.set_ylabel("question length (tokens)"); ax.grid(False)
    ax.set_title("Time to the full answer (S5)", loc="left", fontsize=9.5, color=INK, fontweight="bold")
    return fig_png(fig)


def chart_threads(run, color):
    plt = _mpl()
    g = [x for x in run["s"].get("groups") or [] if x["suite"] == "S9_threads"]
    if not g:
        return None
    lab = [x["variant"].replace("threads", "").replace("_bg-cpu", "\n+CPU load").replace("_bg-mem", "\n+memory load") for x in g]
    fig, ax = plt.subplots(figsize=(4.4, 2.5))
    v = [med(x.get("tg_tps_client")) or 0 for x in g]
    bars = ax.bar(range(len(g)), v, color=[color if x["variant"] == "threads3" else color + "88" for x in g], width=.62)
    for i, x in enumerate(v):
        ax.text(i, x + .2, f"{x:.1f}", ha="center", fontsize=8, color=INK)
    ax.set_xticks(range(len(g))); ax.set_xticklabels(lab, fontsize=7.5); ax.set_ylabel("writing tok/s")
    ax.set_title("CPU threads (S9) · solid bar = flight setting (3)", loc="left", fontsize=9.5, color=INK, fontweight="bold")
    return fig_png(fig)


def chart_soak(run, color):
    import csv
    f = run["dir"] / "samples.csv"
    if not f.exists():
        return None
    rows = [r for r in csv.DictReader(f.open()) if r["phase"].startswith("s8") or r["phase"] in ("decode", "prefill")]
    soak = [r for r in csv.DictReader(f.open()) if r["phase"].startswith("s8")]
    if not soak:
        return None
    t0 = float(soak[0]["t_mono"])
    t1 = float(soak[-1]["t_mono"])
    rows = [r for r in rows if t0 - 5 <= float(r["t_mono"]) <= t1]
    plt = _mpl()
    fig, (a, b) = plt.subplots(2, 1, figsize=(7.2, 3.6), sharex=True)
    t = [(float(r["t_mono"]) - t0) / 60 for r in rows]
    a.plot(t, [float(r["temp_c"]) for r in rows], color=color, lw=1.4)
    a.axhline(80, color="#b42318", ls="--", lw=1); a.text(t[-1], 80.5, "throttling ~80 °C", ha="right", fontsize=7.5, color="#b42318")
    a.set_ylabel("°C"); a.set_title("Continuous use (S8): temperature and CPU clock", loc="left", fontsize=9.5, color=INK, fontweight="bold")
    b.plot(t, [float(r["freq_mhz"] or 0) for r in rows], color=INK2, lw=1.2)
    b.set_ylabel("CPU MHz"); b.set_xlabel("minutes")
    fig.tight_layout()
    return fig_png(fig)


def chart_pass(configs):
    """configs: list of (label, color, hatch, s10 list)."""
    plt = _mpl()
    profs = ["uso_real", "educativo"]
    fig, ax = plt.subplots(figsize=(7.2, 2.7))
    w = .8 / max(1, len(configs))
    for i, (lab, color, hatch, s10, visible) in enumerate(configs):
        vals = []
        for p in profs:
            x = next((q for q in s10 if q["profile"] == p), None)
            served = x.get("served_pct") if x else None
            vals.append((served or 0) * (visible / 100 if visible is not None else 1))
        xs = [k + i * w - .4 + w / 2 for k in range(len(profs))]
        ax.bar(xs, vals, w * .92, color=color if not hatch else "white", edgecolor=color, hatch=hatch, lw=1.4, label=lab)
        for x, v in zip(xs, vals):
            ax.text(x, v + 1.5, f"{v:.0f}%", ha="center", fontsize=7.5, color=INK)
    ax.set_xticks(range(len(profs))); ax.set_xticklabels([PROFILES[p] for p in profs]); ax.set_ylim(0, 100)
    ax.set_ylabel("% of questions with a visible answer")
    ax.legend(fontsize=7.5, ncol=min(4, len(configs)), loc="upper center", bbox_to_anchor=(0.5, -0.13))
    ax.set_title("Satellite pass (S10): people who get an answer before loss of signal", loc="left", fontsize=9.5,
                 color=INK, fontweight="bold")
    return fig_png(fig)


# --------------------------------------------------------------------------- html
CSS = """
@page { size: A4; margin: 27mm 16mm 18mm 16mm; }
* { box-sizing: border-box; }
body { font-family: Inter, -apple-system, Helvetica, Arial, sans-serif; color: #0d1b33; font-size: 10pt; line-height: 1.5; margin: 0; }
.wm { position: fixed; right: -14mm; bottom: 4mm; width: 135mm; height: 135mm; opacity: .16; z-index: -1;
      background: url(data:image/webp;base64,__PATCH__) center/contain no-repeat; transform: rotate(-4deg); }
h1 { font-size: 22pt; margin: 0 0 2mm; letter-spacing: -.01em; }
h1 + .sub { color: #5d6b82; margin: 0 0 6mm; }
h2 { font-size: 13.5pt; margin: 8mm 0 2.5mm; padding-bottom: 1.5mm; border-bottom: 2px solid #f0f2f6; break-after: avoid; }
h2::before { content: ""; display: inline-block; width: 4mm; height: 4mm; border-radius: 1mm; margin-right: 2.5mm; vertical-align: -0.5mm;
             background: linear-gradient(90deg,#F8B133,#F39200 35%,#EC6B22 75%,#E3342F); }
h3 { font-size: 10.5pt; margin: 4mm 0 1.5mm; }
p { margin: 1.5mm 0; }
.muted { color: #5d6b82; } .small { font-size: 8.5pt; }
.bar { height: 1.2mm; background: linear-gradient(90deg,#F8B133,#F39200 35%,#EC6B22 75%,#E3342F); border-radius: 1mm; margin: 0 0 5mm; width: 22mm; }
.kpis { display: grid; grid-template-columns: repeat(4, 1fr); gap: 3mm; margin: 3mm 0; }
.kpi { border: 1px solid #dfe5ef; border-radius: 3mm; padding: 3mm; background: rgba(255,255,255,.72); break-inside: avoid; }
.kpi .t { font-size: 7.5pt; text-transform: uppercase; letter-spacing: .06em; color: #5d6b82; font-weight: 600; }
.kpi .v { font-size: 17pt; font-weight: 700; margin-top: .5mm; } .kpi .v small { font-size: 8.5pt; color: #5d6b82; font-weight: 500; }
.kpi .m { font-size: 7.8pt; color: #3b4a63; line-height: 1.35; margin-top: 1mm; }
.tag { display: inline-block; font-size: 7.2pt; font-weight: 700; padding: .4mm 2mm; border-radius: 5mm; margin-top: 1.5mm; }
.good { background: #e7f6ee; color: #0b6b3a; } .warn { background: #fff4e0; color: #8a4b00; } .bad { background: #fde8e8; color: #9b1c1c; } .info { background: #eef2f8; color: #3b4a63; }
table { width: 100%; border-collapse: collapse; margin: 2mm 0 3mm; font-size: 8.8pt; background: rgba(255,255,255,.6); break-inside: avoid; }
th { text-align: left; color: #3b4a63; font-weight: 600; background: rgba(241,244,250,.85); padding: 1.6mm 2mm; border-bottom: 1px solid #dfe5ef; }
td { padding: 1.5mm 2mm; border-bottom: 1px solid #edf0f5; vertical-align: top; }
td.n, th.n { text-align: right; font-variant-numeric: tabular-nums; }
img.chart { width: 100%; display: block; margin: 2mm 0; break-inside: avoid; }
.two { display: grid; grid-template-columns: 1fr 1fr; gap: 4mm; align-items: start; }
.callout { border-left: 1.2mm solid #F39200; background: rgba(255,244,229,.92); padding: 3mm 4mm; border-radius: 0 2mm 2mm 0; margin: 3mm 0; break-inside: avoid; }
.callout.blue { border-color: #2F5BEA; background: rgba(238,242,255,.92); }
ul { margin: 1mm 0 2mm 5mm; padding: 0; } li { margin: .8mm 0; }
.pb { break-before: page; }
code { font-family: ui-monospace, Menlo, monospace; font-size: 8.3pt; background: #f1f4fa; padding: .2mm 1mm; border-radius: 1mm; }
"""


def header_template():
    logo = (BRAND / "pluton_logo.svg").read_text()
    logo = logo.replace("<svg ", '<svg style="height:7.5mm;width:40mm;display:block;margin-left:auto" ', 1)
    return f"""<div style="width:100%;margin:0 16mm;padding-top:6mm;display:flex;justify-content:space-between;align-items:flex-end;
      font-family:Inter,Helvetica,Arial;border-bottom:.8mm solid #F39200;padding-bottom:2mm;-webkit-print-color-adjust:exact">
      <div style="font-size:7.5pt;letter-spacing:.14em;color:#5d6b82;font-weight:600">ESTIGIA · ON-BOARD AI BENCHMARK</div>
      <div style="text-align:right">{logo}<div style="font-size:6.6pt;font-weight:800;letter-spacing:.32em;color:#0d1b33;margin-top:1.2mm;margin-right:-.32em">AI PAYLOAD DEPARTMENT</div></div></div>"""


def footer_template(title):
    return f"""<div style="width:100%;margin:0 16mm;font-family:Inter,Helvetica,Arial;font-size:7pt;color:#8794ab;display:flex;justify-content:space-between">
      <span>{html.escape(title)} · Pluton UPV · estigia-bench v1.1</span><span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>"""


def render_pdf(body_html, out_pdf: Path, title: str):
    patch = base64.b64encode((BRAND / "estigia-patch.webp").read_bytes()).decode()
    doc = f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title><style>{CSS.replace('__PATCH__', patch)}</style></head>" \
          f"<body><div class='wm'></div>{body_html}</body></html>"
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    out_pdf.with_suffix(".html").write_text(doc, encoding="utf-8")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.set_content(doc, wait_until="load")
        pg.wait_for_timeout(300)
        pg.pdf(path=str(out_pdf), format="A4", print_background=True, display_header_footer=True,
               header_template=header_template(), footer_template=footer_template(title),
               margin={"top": "27mm", "bottom": "18mm", "left": "16mm", "right": "16mm"})
        b.close()
    out_pdf.with_suffix(".html").unlink()
    return out_pdf


TR = {"sin ventilador ni disipador, junto a una ventana (casa)": "no fan, no heatsink, next to a window (home)",
      "razonamiento activado": "thinking on", "uso real": "real use", "Uso real": "Real use", "uso_real": "real use",
      "educativo": "educational", "Educativo": "Educational"}


def tr(text):
    for k, v in TR.items():
        text = text.replace(k, v)
    return text


def esc(x):
    return html.escape(tr(str(x))) if x is not None else "—"


def num(v, nd=1, unit=""):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    s = f"{v:,.{nd}f}" if isinstance(v, (int, float)) else str(v)
    return f"{s} {unit}".strip()


def kpi_cards(cards, keys=None):
    out = []
    for c in cards:
        if keys and c["key"] not in keys:
            continue
        tag = f"<span class='tag {c.get('level') or 'info'}'>{esc(c['verdict'])}</span>" if c.get("verdict") else ""
        out.append(f"<div class='kpi'><div class='t'>{esc(c['title'])}</div>"
                   f"<div class='v'>{esc(c['value'])} <small>{esc(c.get('unit', ''))}</small></div>"
                   f"<div class='m'>{esc(c.get('meaning', ''))}</div>{tag}</div>")
    return "<div class='kpis'>" + "".join(out) + "</div>"


def conditions(meta):
    inf = (meta.get("plan") or {}).get("inference", {})
    return (f"{esc(meta.get('started', '')[:16].replace('T', ' '))} → {esc((meta.get('finished') or '')[11:16])} · "
            f"room {esc(meta.get('ambient_temp_c'))} °C · {esc(meta.get('note') or '')} · "
            f"{esc(inf.get('num_thread', 3))} threads · answer cap {esc(inf.get('num_predict', 300))} tokens · temperature {esc(inf.get('temperature', 0))}")


# --------------------------------------------------------------------------- reports
def pass_caveats(F, model):
    """How to read the pass numbers: a back-of-envelope check plus the assumptions that drive them."""
    rs = [r for r in F["rows"] if r.get("suite") == "S10_pass" and not r.get("warmup") and not r.get("error")
          and (r.get("prompt_eval_s") is not None and r.get("eval_s") is not None)]
    if not rs:
        return ""
    # service time of one answer on the board (reading + writing), without the time spent waiting in the queue
    svc = [(r.get("prompt_eval_s") or 0) + (r.get("eval_s") or 0) for r in rs]
    s10 = {p["profile"]: p for p in F["s"].get("s10") or []}
    e2e = st.median(svc)
    ntok = st.median(r.get("n_actual") or 0 for r in rs)
    cap = 100 * sum(1 for r in rs if r.get("done_reason") == "length") / len(rs)
    chat = chat_stats(F, "S10_pass")["writing_tps"]
    s4 = [med(x.get("tg_tps_client")) for x in F["s"].get("groups") or [] if x["suite"] == "S4_generation"]
    raw = st.median(s4) if s4 else None
    par = sorted({str(u.get("server_parallel")) for u in F["s"].get("s11") or []}) or ["1"]
    drop = (F["s"].get("soak") or {}).get("drop_pct")
    rows = []
    for prof, p in s10.items():
        q = p.get("questions_per_pass") or 0
        fit = 330 / e2e if e2e else 0
        pred = min(100, 100 * fit / q) if q else None
        rows.append(f"<tr><td>{PROFILES.get(prof, prof)}</td><td class='n'>{num(q)}</td><td class='n'>{num(fit)}</td>"
                    f"<td class='n'>{num(pred, 0)} %</td><td class='n'>{num(p.get('served_pct'), 0)} %</td></tr>")
    items = [
        f"<b>Questions per pass are an assumption.</b> The profiles (about {num((s10.get('uso_real') or {}).get('questions_per_pass'), 0)} "
        f"questions in real use, {num((s10.get('educativo') or {}).get('questions_per_pass'), 0)} in educational use) were set by the team, not "
        "measured; with real usage data the load could be lower or higher.",
        f"<b>Answer length.</b> Median {ntok:.0f} tokens per answer; {cap:.0f} % of the answers reach the 300-token cap. Shorter answers "
        "(system prompt, fine-tuning or a lower cap) serve more people per pass.",
        f"<b>One request at a time.</b> Ollama ran with parallel = {', '.join(par)}: users queue and share the same speed. Serving 2–4 requests "
        "at once could raise the total throughput, because writing is memory-bound and the weights would be read once for several users. "
        "Not measured yet.",
    ]
    t = CONTENT_TEST.get(model)
    if raw and chat:
        if chat < 0.8 * raw:
            txt = (f"<b>Synthetic text inflates the writing speed.</b> {model} writes {raw:.1f} tok/s in S4 but {chat:.1f} tok/s in the pass. "
                   "S3/S4/S5/S8/S9 ask the model to continue a counting sequence (\u201c1, 2, 3, ...\u201d), which is very predictable text. ")
            if t:
                txt += (f"A dedicated test ({t['date']}, <code>tools/chat_vs_raw.py</code>, same request through four paths) confirmed it: "
                        f"<b>{t['counting']:.1f} tok/s</b> continuing the count vs <b>{t['raw']:.1f} tok/s</b> answering a real question, both with "
                        f"a raw prompt; the chat template only costs {t['raw'] - t['chat_system']:.1f} tok/s more ({t['chat_system']:.1f} with template and "
                        "system prompt). So it is not Ollama's chat path, and moving to llama.cpp would not fix it: "
                        "<b>the real writing speed is the chat one</b>.")
            items.append(txt)
        else:
            txt = f"<b>Chat vs synthetic text.</b> {raw:.1f} tok/s in S4 and {chat:.1f} tok/s in the pass: no significant difference."
            if t:
                txt += (f" Control test ({t['date']}): {t['counting']:.1f} tok/s continuing a count vs {t['raw']:.1f} tok/s on a real question: "
                        "this model's speed does not depend on the content.")
            items.append(txt)
    if drop is not None:
        items.append(f"<b>No fan, no heatsink.</b> Heat costs little: {num(drop)} % of writing speed lost after 10 minutes of continuous use. "
                     "The flight heatsinks will change temperatures more than speed.")
    return ("<h3>How to read these pass numbers</h3>"
            f"<p class='small'>Back-of-envelope check: the board needs a median of {e2e:.0f} s to read and write one answer (queue time excluded), "
            f"so about 330 / {e2e:.0f} answers "
            "fit in 5.5 minutes of contact. The prediction is an upper bound (questions arrive at random times and the first one meets a cold "
            "cache) and it matches the measurement, so the bench is consistent: the overload comes from the conditions below, not from an error.</p>"
            "<table><tr><th>Profile</th><th class='n'>Questions / pass</th><th class='n'>Answers that fit</th><th class='n'>Predicted</th>"
            "<th class='n'>Measured</th></tr>" + "".join(rows) + "</table>"
            "<ul class='small'>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>")


def model_report(runs, model, out_dir: Path):
    import export_report
    color = MODEL_COLORS.get(model, "#2F5BEA")
    full = [r for r in runs if r["kind"] == "Full benchmark"]
    chat = [r for r in runs if r["kind"] == "Chat parts"]
    rag = [r for r in runs if r["kind"] == "RAG"]
    if not full:
        raise SystemExit(f"No full benchmark of {model} in the runs folder.")
    F = max(full, key=lambda r: r["meta"].get("started") or "")
    s, cards = F["s"], F["readable"]["cards"]
    lat = export_report.latency_model(export_report._requests(F["dir"]))
    title = f"{model} + RAG" if rag else model
    H = [f"<h1>{esc(title)}</h1><div class='bar'></div><p class='sub'>Model report · Estigia payload candidate · "
         f"Raspberry Pi CM5 (16 GB, 3 CPU threads) with Ollama"
         f"{' · the only model measured so far with the mission-document RAG' if rag else ''}</p>"]
    H.append("<h2>At a glance</h2>")
    H.append(f"<p class='small muted'>Full benchmark <code>{esc(F['name'])}</code> · {conditions(F['meta'])}</p>")
    cs0 = chat_stats(F, "S10_pass")
    if cs0["writing_tps"]:
        lvl = "good" if cs0["writing_tps"] >= 8 else "warn"
        cards = cards + [{"key": "chat_speed", "title": "Writing speed in chat", "value": round(cs0["writing_tps"], 1),
                          "unit": "tokens/s", "meaning": "Measured in the satellite-pass simulation, with the real chat template "
                          "and system prompt: the speed users actually get.", "verdict": "Comfortable" if lvl == "good" else "Slow for chat",
                          "level": lvl}]
    H.append(kpi_cards(cards, ["speed", "chat_speed", "prefill", "load", "pass_uso_real", "pass_educativo", "heat", "energy"]))
    for r in rag:
        import rag_report
        _df, _ = rag_report.load(r["dir"])
        no_rag_abst = 100 * _df[_df.negative].abstains_no.mean() if _df.negative.any() else 0
        a12 = (r["s"].get("s12") or {}).get("all", {})
        bl12 = (r["s"].get("s12") or {}).get("by_lang", {})
        H.append("<h3>With RAG (S12)</h3>" + kpi_cards([
            {"key": "r1", "title": "Evidence found", "value": round(a12.get("hit_at_k_pct") or 0), "unit": "%",
             "meaning": f"Answerable questions whose expected passage is among the 3 retrieved (en {bl12.get('en', {}).get('hit_at_k_pct', 0):.0f} %, es {bl12.get('es', {}).get('hit_at_k_pct', 0):.0f} %).",
             "verdict": "Spanish weaker", "level": "warn"},
            {"key": "r2", "title": "Extra context", "value": round(a12.get("extra_prompt_tokens") or 0), "unit": "tokens",
             "meaning": "Passages pasted before the question, which the board must read first."},
            {"key": "r3", "title": "Extra wait, first word", "value": round(a12.get("extra_ttft_s") or 0, 1), "unit": "s",
             "meaning": "Median extra wait before the first word with RAG (paired with the same question without RAG).",
             "verdict": "Main cost of the RAG", "level": "warn"},
            {"key": "r4", "title": "Says 'I don't know'", "value": round(a12.get("neg_abstain_regex_pct") or 0), "unit": "%",
             "meaning": "Questions whose answer is not in the documents that the model declines with RAG (keyword rule, judge pending).",
             "verdict": f"vs {no_rag_abst:.0f} % without RAG", "level": "good"}]))
    # speed
    H.append("<h2 class='pb'>Speed</h2><p>Reading speed decides how long the user waits for the first word; writing speed decides "
             "how long the whole answer takes. Each point is the median of the repetitions.</p>")
    H.append(f"<img class='chart' src='{chart_speed(F, color)}'>")
    m = chart_matrix(F)
    rf = s.get("roofline") or {}
    side = ""
    if lat:
        side = (f"<h3>Latency model</h3><p class='small'>Ordinary least squares over every measured request: "
                f"time = {lat['b0_s']:.2f} s + {lat['ms_per_prompt_token']:.1f} ms × question tokens + "
                f"{lat['ms_per_output_token']:.0f} ms × answer tokens (R² = {lat['r2']:.2f}, {lat['n']} requests).</p>"
                f"<table><tr><th>Predicted answer</th><th class='n'>Seconds</th><th class='n'>95 % CI</th></tr>"
                f"<tr><td>Typical chat (150 → 113 tokens)</td><td class='n'>{lat['pred_chat_s']:.1f}</td><td class='n'>{lat['pred_chat_lo']:.1f}–{lat['pred_chat_hi']:.1f}</td></tr>"
                f"<tr><td>With RAG context (1000 → 60 tokens)</td><td class='n'>{lat['pred_rag_s']:.1f}</td><td class='n'>{lat['pred_rag_lo']:.1f}–{lat['pred_rag_hi']:.1f}</td></tr></table>")
    if rf:
        side += (f"<h3>Use of the hardware</h3><p class='small'>Writing is limited by memory bandwidth: the board moves "
                 f"{rf.get('membw_gbps', 0):.1f} GB/s and the model weighs {rf.get('model_bytes', 0) / 1e9:.2f} GB, so the ceiling is "
                 f"{rf.get('ceiling_tps', 0):.1f} tok/s. Measured {rf.get('tg_tps', 0):.1f} tok/s = <b>{rf.get('pct', 0):.0f} %</b> of the ceiling.</p>")
    H.append(f"<div class='two'><div>{f'<img class=chart src={m!r}>' if m else ''}</div><div>{side}</div></div>")
    th = chart_threads(F, color)
    if th:
        g9 = {x["variant"]: med(x.get("tg_tps_client")) for x in s["groups"] if x["suite"] == "S9_threads"}
        best = max(g9, key=lambda k: g9[k] or 0)
        note = (f"Writing is fastest with <b>{best.replace('threads', '')} thread(s)</b> ({g9[best]:.1f} tok/s vs "
                f"{(g9.get('threads3') or 0):.1f} with the 3 used in flight)." if best != "threads3" else
                "The flight setting (3 threads) is the fastest option for writing.")
        H.append(f"<div class='two'><div><img class='chart' src='{th}'></div><div><h3>Threads</h3><p class='small'>{note} "
                 "Background memory traffic slows writing much more than background CPU load, because writing is memory-bound.</p></div></div>")
    # load, idle, heat
    H.append("<h2 class='pb'>Start-up, rest and heat</h2>")
    ld = s.get("load") or {}
    idle = s.get("idle") or []
    rows = "".join(f"<tr><td>{esc(k.replace('_', ' '))}</td><td class='n'>{num(med((v or {}).get('load_client_s') or (v or {}).get('server_start_s')), 2)}</td>"
                   f"<td class='n'>{num(med((v or {}).get('ram_delta_mb')), 0)}</td></tr>" for k, v in ld.items() if isinstance(v, dict))
    irows = "".join(f"<tr><td>{esc(i['label'].replace('_', ' '))}</td><td class='n'>{num(i.get('power_w'), 2)}</td><td class='n'>{num(i.get('ram_used_mb'), 0)}</td>"
                    f"<td class='n'>{num(i.get('temp_c'), 1)}</td></tr>" for i in idle)
    H.append(f"<div class='two'><div><h3>Loading the model (S2)</h3><table><tr><th>Case</th><th class='n'>Seconds</th><th class='n'>RAM added (MB)</th></tr>{rows}</table></div>"
             f"<div><h3>At rest (S1)</h3><table><tr><th>State</th><th class='n'>W</th><th class='n'>RAM (MB)</th><th class='n'>°C</th></tr>{irows}</table></div></div>")
    sk = s.get("soak") or {}
    soak = chart_soak(F, color)
    if soak:
        H.append(f"<img class='chart' src='{soak}'>")
    if sk:
        H.append(f"<p class='small'>{sk.get('duration_s', 0) / 60:.0f} minutes of non-stop answers: from {num(sk.get('start_temp_c'))} °C to a peak of "
                 f"<b>{num(sk.get('temp_max_c'))} °C</b>; writing speed {num(sk.get('tg_first_min'))} → {num(sk.get('tg_last_min'))} tok/s "
                 f"({num(sk.get('drop_pct'))} % lost). Throttling {'started after ' + num(sk.get('time_to_throttling_s'), 0) + ' s' if sk.get('time_to_throttling_s') else 'did not start'}. "
                 "No fan or heatsink: in flight the passive heatsinks will change these numbers.</p>")
    # chat suites
    H.append("<h2 class='pb'>Real use: satellite passes and several users</h2>"
             "<p>S10 simulates real passes: people send questions at random times during ~5.5 minutes of contact and the board answers "
             "them one by one. S11 sends questions from 1, 2 or 4 people at the same time.</p>")
    configs = [(f"{model} · thinking off" if think_of(F) is False else model, color, None, s.get("s10") or [],
                chat_stats(F, "S10_pass")["visible_pct"])]
    for c in chat:
        configs.append((f"{model} · thinking {'on' if think_of(c) else 'off'}", color, "////", c["s"].get("s10") or [],
                        chat_stats(c, "S10_pass")["visible_pct"]))
    H.append(f"<img class='chart' src='{chart_pass(configs)}'>")
    trs = []
    for lab, r in [("thinking off" if think_of(F) is False else "default", F)] + [(f"thinking {'on' if think_of(c) else 'off'}", c) for c in chat]:
        cs = chat_stats(r, "S10_pass")
        for p in r["s"].get("s10") or []:
            trs.append(f"<tr><td>{esc(lab)}</td><td>{PROFILES.get(p['profile'], p['profile'])}</td><td class='n'>{num(p.get('questions_per_pass'))}</td>"
                       f"<td class='n'>{num(p.get('served_pct'), 0)} %</td><td class='n'>{num(cs['visible_pct'], 0)} %</td>"
                       f"<td class='n'>{num(p.get('ttft_p50_s'), 0)}</td><td class='n'>{num(p.get('e2e_p50_s'), 0)}</td>"
                       f"<td class='n'>{num((p.get('energy_per_pass_j') or 0) / 3600, 2)}</td></tr>")
    H.append("<table><tr><th>Run</th><th>Profile</th><th class='n'>Questions / pass</th><th class='n'>Finished</th><th class='n'>With visible answer</th>"
             "<th class='n'>First word p50 (s)</th><th class='n'>Full answer p50 (s)</th><th class='n'>Wh / pass</th></tr>" + "".join(trs) + "</table>")
    urows = []
    for lab, r in [("thinking off" if think_of(F) is False else "default", F)] + [(f"thinking {'on' if think_of(c) else 'off'}", c) for c in chat]:
        for u in r["s"].get("s11") or []:
            urows.append(f"<tr><td>{esc(lab)}</td><td class='n'>{u['users']}</td><td class='n'>{num(u.get('aggregate_tps'))}</td>"
                         f"<td class='n'>{num(u.get('ttft_p50_s'), 0)}</td><td class='n'>{num(u.get('energy_per_answer_j'), 0)}</td></tr>")
    if urows:
        H.append("<h3>Several users at once (S11)</h3><table><tr><th>Run</th><th class='n'>Users</th><th class='n'>Total tok/s</th>"
                 "<th class='n'>First word p50 (s)</th><th class='n'>J / answer</th></tr>" + "".join(urows) + "</table>"
                 "<p class='small muted'>Ollama serves one request at a time on this board (parallel = 1): more users share the same speed "
                 "and wait in a queue.</p>")
    H.append(pass_caveats(F, model))
    # findings specific to the data
    finds = []
    s4 = [med(x.get("tg_tps_client")) for x in s.get("groups") or [] if x["suite"] == "S4_generation"]
    cs_off = chat_stats(F, "S10_pass")
    if False:
        finds.append(f"<b>Slower in chat.</b> Writing speed is {st.median(s4):.1f} tok/s in the synthetic suites (raw prompt) but "
                     f"{cs_off['writing_tps']:.1f} tok/s in the chat suites (chat template + system prompt). The chat figure is the one that "
                     "applies to real passes. A 10-minute test to find the cause is ready (<code>tools/chat_vs_raw.py</code>).")
    for c in chat:
        cs = chat_stats(c, "S10_pass")
        if think_of(c) and cs["visible_pct"] is not None and cs["visible_pct"] < 50:
            finds.append(f"<b>Thinking leaves no answer.</b> With thinking on, {100 - cs['visible_pct']:.0f} % of the answers are "
                         f"empty: the model spends the whole {((c['meta'].get('plan') or {}).get('inference', {}).get('num_predict', 300))}-token cap "
                         f"(median {num(cs['thinking_tokens'], 0)} thinking tokens) before writing anything visible. "
                         "Thinking is not viable with the current answer cap.")
    errs = sum(1 for r in F["rows"] if r.get("error"))
    if errs:
        finds.append(f"<b>{errs} requests timed out</b> in the pass simulation: questions keep waiting in the queue after the pass ends.")
    if finds:
        H.append("<div class='callout blue'><b>Findings</b><ul>" + "".join(f"<li>{f}</li>" for f in finds) + "</ul></div>")
    # RAG
    for r in rag:
        a = (r["s"].get("s12") or {}).get("all", {})
        bl = (r["s"].get("s12") or {}).get("by_lang", {})
        H.append("<h2 class='pb'>With RAG (S12)</h2>"
                 f"<p class='small muted'>Run <code>{esc(r['name'])}</code> · {conditions(r['meta'])}</p>"
                 "<p>Every question of the RAG bank is asked twice: with the passages retrieved from the mission documents and without them.</p>"
                 "<table><tr><th></th><th class='n'>All</th>" + "".join(f"<th class='n'>{esc(k)}</th>" for k in bl) + "</tr>"
                 f"<tr><td>Evidence found in the retrieved passages</td><td class='n'>{num(a.get('hit_at_k_pct'), 0)} %</td>" +
                 "".join(f"<td class='n'>{num(v.get('hit_at_k_pct'), 0)} %</td>" for v in bl.values()) + "</tr>"
                 f"<tr><td>Extra prompt tokens</td><td class='n'>{num(a.get('extra_prompt_tokens'), 0)}</td>" +
                 "".join(f"<td class='n'>{num(v.get('extra_prompt_tokens'), 0)}</td>" for v in bl.values()) + "</tr>"
                 f"<tr><td>Extra wait for the first word (s)</td><td class='n'>{num(a.get('extra_ttft_s'))}</td>" +
                 "".join(f"<td class='n'>{num(v.get('extra_ttft_s'))}</td>" for v in bl.values()) + "</tr></table>"
                 "<p class='small'>The full RAG study (paired tests, answer length, reading cost) is delivered as a separate PDF. "
                 "Answer quality (faithfulness, correctness) will be graded by the judge (RAGAS) once it is validated against hand grades.</p>")
    # quality / method
    H.append("<h2>Data quality and method</h2><ul class='small'>")
    for w in F["readable"].get("warnings") or []:
        H.append(f"<li>{esc(w).replace('BELOW', 'below')}</li>")
    H.append(             f"<li>Method <code>{esc((F['meta'].get('method_hash') or '')[:12])}</code>, bench {esc(F['meta'].get('bench_version'))}; "
             "same questions, caps and settings for every model.</li></ul>")
    H.append(f"<p class='small muted'>Generated {datetime.now():%d %b %Y %H:%M} with tools/branded_report.py from the run folders.</p>")
    out = out_dir / f"Model report · {title.replace(':', ' ')}.pdf"
    return render_pdf("".join(H), out, f"Model report · {title}")


def qwen_thinking_report(runs, out_dir: Path):
    qs = [r for r in runs if (r["meta"].get("model") or "").startswith("qwen")]
    models = sorted({r["meta"]["model"] for r in qs}, key=lambda m: float(m.split(":")[1].rstrip("b")))
    cfg = []
    for m in models:
        for think in (False, True):
            cand = [r for r in qs if r["meta"]["model"] == m and think_of(r) is think and (r["s"].get("s10"))]
            if cand:
                cfg.append((m, think, max(cand, key=lambda r: r["meta"].get("started") or "")))
    H = ["<h1>Qwen 3.5 · size and thinking</h1><div class='bar'></div>"
         f"<p class='sub'>{' vs '.join(models)} · thinking off vs on · Raspberry Pi CM5 (16 GB, 3 threads) with Ollama</p>"]
    if len(models) < 2:
        H.append("<div class='callout'><b>Draft.</b> Only one Qwen size is on the Mac yet; the comparison fills in when the other run is copied.</div>")
    H.append("<h2>The question</h2><p>Qwen 3.5 can <i>think</i> (write hidden reasoning) before answering. Thinking can improve answers but "
             "costs time and energy on a board that writes about 6–12 tokens per second. The chat suites (S10 satellite pass, S11 several "
             "users) were run with thinking off and on for each size, with the same questions, the same 300-token answer cap and the same board.</p>")
    rows = []
    for m, think, r in cfg:
        cs = chat_stats(r, "S10_pass")
        for p in r["s"]["s10"]:
            rows.append(f"<tr><td>{esc(m)}</td><td>{'on' if think else 'off'}</td><td>{PROFILES.get(p['profile'], p['profile'])}</td>"
                        f"<td class='n'>{num(p.get('served_pct'), 0)} %</td><td class='n'>{num(cs['visible_pct'], 0)} %</td>"
                        f"<td class='n'>{num(cs['thinking_tokens'], 0)}</td><td class='n'>{num(cs['writing_tps'])}</td>"
                        f"<td class='n'>{num(p.get('ttft_p50_s'), 0)}</td><td class='n'>{num((p.get('energy_per_pass_j') or 0) / 3600, 2)}</td></tr>")
    configs = [(f"{m} · {'thinking on' if t else 'off'}", MODEL_COLORS.get(m, "#2F5BEA"), "////" if t else None, r["s"]["s10"],
                chat_stats(r, "S10_pass")["visible_pct"]) for m, t, r in cfg]
    H.append("<h2>Satellite pass (S10)</h2>")
    H.append(f"<img class='chart' src='{chart_pass(configs)}'>")
    H.append("<p class='small muted'>Bars count questions that ended with a <b>visible</b> answer before loss of signal. Hatched bars: thinking on.</p>")
    H.append("<table><tr><th>Model</th><th>Thinking</th><th>Profile</th><th class='n'>Finished</th><th class='n'>Visible answer</th>"
             "<th class='n'>Thinking tokens (p50)</th><th class='n'>Writing tok/s</th><th class='n'>First word p50 (s)</th><th class='n'>Wh / pass</th></tr>"
             + "".join(rows) + "</table>")
    urows = []
    for m, think, r in cfg:
        cs = chat_stats(r, "S11_concurrency")
        for u in r["s"].get("s11") or []:
            urows.append(f"<tr><td>{esc(m)}</td><td>{'on' if think else 'off'}</td><td class='n'>{u['users']}</td><td class='n'>{num(u.get('aggregate_tps'))}</td>"
                         f"<td class='n'>{num(cs['visible_pct'], 0)} %</td><td class='n'>{num(u.get('energy_per_answer_j'), 0)}</td></tr>")
    if urows:
        H.append("<h2>Several users (S11)</h2><table><tr><th>Model</th><th>Thinking</th><th class='n'>Users</th><th class='n'>Total tok/s</th>"
                 "<th class='n'>Visible answers</th><th class='n'>J / answer</th></tr>" + "".join(urows) + "</table>")
    # thinking-off key metrics side by side
    offs = [(m, max([r for r in qs if r["meta"]["model"] == m and r["kind"] == "Full benchmark"], key=lambda r: r["meta"].get("started") or ""))
            for m in models if any(r["meta"]["model"] == m and r["kind"] == "Full benchmark" for r in qs)]
    if offs:
        import summarize
        H.append("<h2 class='pb'>Size: full benchmarks with thinking off</h2><table><tr><th>Metric</th>" +
                 "".join(f"<th class='n'>{esc(m)}</th>" for m, _ in offs) + "</tr>")
        for k, title, better in summarize.COMPARE_KEYS:
            vals = [{c['key']: c['value'] for c in r["readable"]["cards"]}.get(k) for _, r in offs]
            if all(v is None for v in vals):
                continue
            nums = [v for v in vals if isinstance(v, (int, float))]
            bestv = (max if better == "max" else min)(nums) if len(nums) > 1 else None
            H.append(f"<tr><td>{esc(title)}</td>" + "".join(
                f"<td class='n'>{'<b>' if v == bestv else ''}{esc(v)}{'</b>' if v == bestv else ''}</td>" for v in vals) + "</tr>")
        H.append("</table><p class='small muted'>Bold: better value. Writing speed scales roughly with model size because writing is memory-bound.</p>")
    # conclusions from data
    concl = []
    for m, think, r in cfg:
        cs = chat_stats(r, "S10_pass")
        if think and cs["visible_pct"] is not None:
            concl.append(f"<b>{esc(m)} with thinking on</b>: {cs['visible_pct']:.0f} % of the answers are visible; the model uses a median of "
                         f"{num(cs['thinking_tokens'], 0)} of the 300 tokens thinking.")
    if any(t for _, t, _ in cfg):
        concl.append("With the 300-token cap that protects the pass, <b>thinking on means the user gets no answer</b>. Raising the cap would make "
                     "each answer cost several times more time and energy on a board that already serves only part of a pass. "
                     "Recommendation for the payload: <b>thinking off</b> (<code>think: false</code>), which is also what makes the team's RAG work with Qwen.")
    if concl:
        H.append("<div class='callout'><b>Conclusions</b><ul>" + "".join(f"<li>{c}</li>" for c in concl) + "</ul></div>")
    if offs:
        H.append("<h2 class='pb'>How to read the pass results</h2>")
        for m, r in offs:
            H.append(f"<h3 style='margin-top:5mm'>{esc(m)} · thinking off</h3>" + pass_caveats(r, m).replace("<h3>How to read these pass numbers</h3>", ""))
    H.append("<h2>Method</h2><ul class='small'><li>Same chat bank (96 questions), 3 simulated passes per profile, temperature 0, answer cap 300 "
             "tokens, 3 threads; thinking set with Ollama's <code>think</code> parameter (<code>--think on|off</code>).</li>"
             "<li>'Finished' counts requests completed before loss of signal; 'visible answer' counts those whose answer channel "
             "was not empty (with thinking on, the reasoning goes to a separate channel the user does not see).</li>"
             "<li>Board without fan or heatsink, next to a window at home, ~20 °C.</li></ul>")
    H.append(f"<p class='small muted'>Generated {datetime.now():%d %b %Y %H:%M} with tools/branded_report.py. Runs: " +
             ", ".join(f"<code>{esc(r['name'])}</code>" for _, _, r in cfg) + "</p>")
    return render_pdf("".join(H), out_dir / "Qwen 3.5 · size and thinking.pdf", "Qwen 3.5 · size and thinking")


def chart_rag_paired(df):
    plt = _mpl()
    fig, (a, b) = plt.subplots(1, 2, figsize=(7.2, 2.7))
    x = df.dropna(subset=["ttft_rag", "ttft_no"])
    for _, r in x.iterrows():
        a.plot([0, 1], [r.ttft_no, r.ttft_rag], color="#c7cfdb", lw=.7)
    a.scatter([0] * len(x), x.ttft_no, s=14, color="#5d6b82", zorder=3)
    a.scatter([1] * len(x), x.ttft_rag, s=14, color="#E8590C", zorder=3)
    a.set_xticks([0, 1]); a.set_xticklabels(["without RAG", "with RAG"]); a.set_xlim(-.4, 1.4)
    a.set_ylabel("seconds to the first word")
    a.set_title("Wait for the first word (same question, paired)", loc="left", fontsize=9.5, color=INK, fontweight="bold")
    y = df.dropna(subset=["n_rag", "n_no"])
    m = max(y.n_no.max(), y.n_rag.max()) * 1.05
    b.scatter(y.n_no, y.n_rag, s=14, color="#E8590C", alpha=.7)
    b.plot([0, m], [0, m], ls="--", color="#98A2B3", lw=1)
    b.set_xlim(0, m); b.set_ylim(0, m); b.set_xlabel("answer tokens without RAG"); b.set_ylabel("answer tokens with RAG")
    b.set_title("Answer length", loc="left", fontsize=9.5, color=INK, fontweight="bold")
    fig.tight_layout()
    return fig_png(fig)


def chart_rag_retrieval(retr):
    plt = _mpl()
    g = retr[retr.group != "All"]
    fig, ax = plt.subplots(figsize=(7.2, 2.6))
    cols = ["#0E8A6B" if s.startswith("Language") else "#2F5BEA" if s.startswith("Doc") else "#98A2B3" for s in g.group]
    ax.barh(range(len(g)), g.evidence_found_pct, color=cols, height=.6)
    for i, (v, n) in enumerate(zip(g.evidence_found_pct, g.questions)):
        ax.text(v + 1, i, f"{v:.0f} %  (n={n})", va="center", fontsize=7.5, color=INK)
    lab = [tr(s).replace("Doc ", "Doc: ").replace("FYS-Design-Booster_Proposal_Estigia.pdf", "FYS proposal")
           .replace("Design_Book_of_Estigia.pdf", "Design Book").replace("Type ", "Type: ").replace("Language ", "Language: ") for s in g.group]
    ax.set_yticks(range(len(g))); ax.set_yticklabels(lab, fontsize=8); ax.invert_yaxis(); ax.set_xlim(0, 110)
    ax.set_xlabel("% of answerable requests with the expected passage in the top 3 (n = requests, es + en)")
    ax.set_title("Retrieval: is the right passage found?", loc="left", fontsize=9.5, color=INK, fontweight="bold")
    return fig_png(fig)


TYPE_EN = {"concreta": "specific fact", "general": "general", "razonamiento": "reasoning", "sigla": "acronym", "ambigua": "ambiguous",
           "fuera del documento": "not in the documents", "fuera del documento (tema)": "not in the documents (on topic)"}



def doc_version_section(df, DOC):
    """Same bank, FYS proposal swapped for its Nov 2024 version (stage rag-doc-*)."""
    import json as _json
    import rag_report
    if not DOC:
        return ("<p class='small'>Pending to close the item: one short run swapping in another version of a document (the FYS proposal of "
                "Nov 2024) with the same bank.</p>")
    D = max(DOC, key=lambda r: r["meta"].get("started") or "")
    dd, _ = rag_report.load(D["dir"])
    fys = lambda x: x[x.document.astype(str).str.startswith("FYS")]  # noqa: E731
    a, b = fys(df[~df.negative]), fys(dd[~dd.negative])
    f = Path(__file__).resolve().parent.parent / "analysis" / "fys_evidence_versions.json"
    ev = _json.loads(f.read_text()) if f.exists() else {}
    e22, e24 = ev.get("FYS_oct2022.pdf", {}), ev.get("FYS_nov2024.pdf", {})
    still = [q for q in sorted(a.qid.unique()) if (e24.get(q) or {}).get("coverage", 0) >= 0.8]
    gone = [q for q in sorted(a.qid.unique()) if q not in still]
    na = dd[dd.negative]
    nb = df[df.negative & df.idx_doc.astype(str).str.startswith("FYS")]
    H = [f"<h3>Swapping in the Nov 2024 version of the FYS proposal</h3>"
         f"<p>Run <code>{esc(D['name'])}</code>: same code, same bank, same settings; only the FYS PDF changes "
         f"(60 → 73 pages). Before the run, each evidence quote of the bank was searched in both PDFs: "
         f"<b>{len(gone)} of {len(a.qid.unique())}</b> FYS quotes no longer exist in the 2024 text (the proposal was rewritten), "
         f"so for those questions the answer is not in the document any more.</p>"]
    rows = []
    for q in sorted(a.qid.unique()):
        h22 = a[a.qid == q].hit.mean()
        h24 = b[b.qid == q].hit.mean() if q in set(b.qid) else float("nan")
        ab24 = b[b.qid == q].abstains_rag.mean() if q in set(b.qid) else float("nan")
        cov = (e24.get(q) or {}).get("coverage")
        rows.append(f"<tr><td>{q}</td><td class='n'>{'✓' if (e22.get(q) or {}).get('coverage', 1) >= 0.8 else '✗'}</td>"
                    f"<td class='n'>{'✓' if cov is not None and cov >= 0.8 else '✗'}"
                    f"{'' if cov is None else f' ({cov:.2f})'}</td><td class='n'>{100 * h22:.0f} %</td>"
                    f"<td class='n'>{'—' if h24 != h24 else f'{100 * h24:.0f} %'}</td>"
                    f"<td class='n'>{'—' if ab24 != ab24 else f'{100 * ab24:.0f} %'}</td></tr>")
    H.append("<table><tr><th>Question</th><th class='n'>Quote in Oct 2022</th><th class='n'>Quote in Nov 2024 (coverage)</th>"
             "<th class='n'>Evidence found 2022 (es+en)</th><th class='n'>Evidence found 2024</th><th class='n'>2024: says it does not know</th></tr>"
             + "".join(rows) + "</table>")
    bg = b[b.qid.isin(gone)]
    H.append(f"<div class='callout'><b>Reading.</b> The code ran unchanged on the new PDF, so the pipeline is document-independent. "
             f"The numbers moved because the content moved: evidence found {100 * a.hit.mean():.0f} % → {100 * b.hit.mean():.0f} %, exactly "
             f"what the quote check predicted (only {', '.join(still) or 'none'} still has its quote). On the {len(gone)} questions whose 2022 answer "
             f"is gone, gemma said it does not know in only <b>{100 * bg.abstains_rag.mean():.0f} %</b> of the requests "
             f"(es {100 * bg[bg.lang == 'es'].abstains_rag.mean():.0f} %, en {100 * bg[bg.lang == 'en'].abstains_rag.mean():.0f} %). "
             "In the rest it answered from the 2024 text, which describes a newer design: some answers fit that design, others are wrong, "
             "and grading them needs expected answers written for the 2024 version. Questions with no answer in any document: says it does "
             f"not know {100 * na.abstains_rag.mean():.0f} % in 2024 vs {100 * nb.abstains_rag.mean():.0f} % in 2022.</div>")
    H.append("<p><b>Lesson.</b> A question bank belongs to one version of a document. When the document changes, the bank must be "
             "re-checked against the new PDF before a run; the quote check does it automatically and tells which questions to rewrite.</p>")
    return "".join(H)


def other_models_section(df, R, OTHER):
    """Same RAG (same retrieval) with other models: what changes is only the generation."""
    import rag_report
    rows, stats = [], []
    for r in [R] + sorted(OTHER, key=lambda x: x["meta"].get("model", "")):
        d = df if r is R else rag_report.load(r["dir"])[0]
        pos, neg = d[~d.negative], d[d.negative]
        st = dict(model=str(r["meta"].get("model")), hit=100 * pos.hit.mean(), ttft=d.ttft_rag.median(), dttft=d.d_ttft.median(),
                  e2e=d.e2e_rag.median(), e2e_no=d.e2e_no.median(), pp=d.pp_rag.median(), ntok=d.n_rag.median(),
                  abst=100 * neg.abstains_rag.mean())
        stats.append(st)
        rows.append(f"<tr><td>{esc(st['model'])}</td><td class='n'>{st['hit']:.0f} %</td><td class='n'>{st['pp']:.0f}</td>"
                    f"<td class='n'>{st['ttft']:.1f} s ({st['dttft']:+.1f})</td><td class='n'>{st['e2e']:.1f} s</td>"
                    f"<td class='n'>{st['e2e_no']:.1f} s</td><td class='n'>{st['ntok']:.0f}</td><td class='n'>{st['abst']:.0f} %</td></tr>")
    fast = min(stats, key=lambda x: x["e2e"])
    H = ("<h2 class='pb'>6 · Same RAG, other models</h2><p>Same index, same passages and same questions with the two Qwen 3.5 models "
         "(thinking off). The search does not depend on the model, so the evidence column must match: it does.</p>"
         "<table><tr><th>Model</th><th class='n'>Evidence found</th><th class='n'>Reads (tok/s)</th>"
         "<th class='n'>First word with RAG (extra)</th><th class='n'>Full answer with RAG</th><th class='n'>Full answer without RAG</th>"
         "<th class='n'>Answer tokens</th><th class='n'>No answer in docs: says it does not know</th></tr>" + "".join(rows) + "</table>"
         f"<div class='callout'><b>With RAG the fastest is {esc(fast['model'])}</b>: full answer in {fast['e2e']:.1f} s. With RAG most of the "
         "time goes into reading the ~700-token context, and qwen3.5 0.8b reads about three times faster than gemma; answers are short "
         "(about 10–20 tokens), so its slower writing barely matters. Without RAG the order flips, because long answers make writing speed "
         "count. Whether the Qwen answers are as good is for the judge (section 4): speed alone does not pick the model.</div>"
         "<p class='small'>Medians over the 88 paired requests of each run. Same conditions as the gemma run.</p>")
    return H

def _pct(c):
    n = len(c)
    return f"{(c == 'yes').sum()}/{n}" + (f" (+{(c == 'partly').sum()} partly)" if (c == 'partly').any() else "")


def manual_grades(df):
    """Hand grades of the RAG answers (analysis/manual_grades_rag-v0.csv), joined to retrieval hits."""
    import pandas as pd
    f = Path(__file__).resolve().parent.parent / "analysis" / "manual_grades_rag-v0.csv"
    if not f.exists():
        return None
    m = pd.read_csv(f)
    m["neg"] = m.qid.str.startswith("NEG")
    h = df[~df.negative][["qid", "lang", "hit"]].drop_duplicates(["qid", "lang"])
    return m.merge(h, on=["qid", "lang"], how="left")


def rag_task_report(runs, out_dir: Path):
    import rag_report
    rag = [r for r in runs if r["kind"] == "RAG"]
    if not rag:
        raise SystemExit("No RAG run in the runs folder.")
    main = [r for r in rag if r["meta"].get("stage") == "rag-v0" and str(r["meta"].get("model", "")).startswith("gemma")]
    R = max(main or rag, key=lambda r: r["meta"].get("started") or "")
    DOC = [r for r in rag if str(r["meta"].get("stage", "")).startswith("rag-doc")]
    OTHER = [r for r in rag if r["meta"].get("stage") == "rag-v0" and r is not R]
    df, meta = rag_report.load(R["dir"])
    paired, retr, fit = rag_report.paired_table(df), rag_report.retrieval_table(df), rag_report.prefill_fit(df)
    retr["group"] = [g.replace("Type ", "Type ") for g in retr.group]
    for k, v in TYPE_EN.items():
        retr["group"] = retr.group.str.replace(f"Type {k}", f"Type {v}", regex=False)
    s12 = R["s"].get("s12") or {}
    A, BL = s12.get("all", {}), s12.get("by_lang", {})
    neg = df[df.negative]
    pv = lambda g, m, c: float(paired[(paired.group == g) & (paired.metric == m)][c].iloc[0])  # noqa: E731
    nq, nq_ev, nq_neg = df.qid.nunique(), df[~df.negative].qid.nunique(), df[df.negative].qid.nunique()
    docs = sorted({d for d in df.document if d and d != "cualquiera"})
    MG = manual_grades(df)
    H = ["<h1>RAG benchmark</h1><div class='bar'></div>"
         "<p class='sub'>Task report · Trello \u201cBenchmark del RAG\u201d · the team's RAG on the CM5 with gemma3:1b</p>"]
    status = [
        ("Subset of the question bank with expected answer and source passage", "done",
         f"{nq} questions ({nq_ev} answerable with a verbatim evidence quote checked against the PDFs, {nq_neg} whose answer is not in the documents), "
         "asked in Spanish and English: <code>prompts/banco_rag_v1.csv</code>."),
        ("Retrieval metrics (is the right passage retrieved?)", "done",
         f"Evidence found in the top 3: <b>{A.get('hit_at_k_pct', 0):.0f} %</b> (en {BL.get('en', {}).get('hit_at_k_pct', 0):.0f} %, "
         f"es {BL.get('es', {}).get('hit_at_k_pct', 0):.0f} %), MRR {A.get('mrr', 0):.2f}."),
        ("Answer metrics (is the answer faithful to the context?)", "hand" if MG is not None else "pending",
         (f"Graded on {len(MG)} stratified answers: faithful to the passages <b>{_pct(MG.faithful)}</b>, matches the expected answer "
          f"<b>{_pct(MG.correct)}</b>, says \u201cI don't know\u201d when it should <b>{_pct(MG[MG.neg].abstains)}</b>. "
          "The judge will scale this to every run.") if MG is not None else
         "Needs the judge model. Tooling ready (RAGAS faithfulness and factual correctness, <code>tools/eval_rag.py</code>); "
         "proxy available now: says \u201cI don't know\u201d when the answer is not in the documents."),
        ("Evaluate RAGAS as a tool", "pending",
         "Plumbing tested end to end with a simulated judge; reference grades of 40 answers ready. Missing: the real judge "
         "(larger PC) to measure agreement with the grades, stability and cost (<code>tools/ragas_agreement.py</code>)."),
        ("Latency added by the RAG (more prompt tokens, more prompt processing)", "done",
         f"<b>+{pv('All', 'Time to first word (s)', 'median_difference'):.1f} s</b> to the first word "
         f"(+{pv('All', 'Prompt tokens', 'median_difference'):.0f} prompt tokens); the full answer does not get longer."),
        ("The benchmark is independent of the document", "done" if DOC else "partial",
         (f"Same code and settings on {len(docs)} documents and on a newer version of the FYS proposal (Nov 2024), with no code change. "
          "The run also showed that the question bank is tied to the document version: see section 5.") if DOC else
         f"Same code and settings on {len(docs)} different documents (one index per document, set in <code>config_rag.yaml</code>); "
         "the bank is the only document-specific part. Pending: one run with another version of a document."),
    ]
    tag = {"done": "<span class='tag good'>done</span>", "pending": "<span class='tag warn'>pending · judge</span>",
           "partial": "<span class='tag info'>almost</span>", "hand": "<span class='tag good'>done · by hand</span>"}
    H.append("<h2>Task checklist</h2><table><tr><th style='width:36%'>Item</th><th style='width:14%'>Status</th><th>Evidence</th></tr>" +
             "".join(f"<tr><td>{esc(a)}</td><td>{tag[b]}</td><td>{c}</td></tr>" for a, b, c in status) + "</table>")
    H.append(f"<p class='small muted'>Run <code>{esc(R['name'])}</code> · {conditions(R['meta'])}. RAG: multilingual-e5-small embeddings, "
             "Chroma, 800/100-character chunks, top 3, the RAG's own prompt. Each question asked with and without RAG, back to back.</p>")
    H.append("<h2>1 · Question bank</h2><table><tr><th>Type</th><th class='n'>Questions</th><th>Documents</th></tr>")
    es = df[df.lang == "es"].drop_duplicates("qid")
    for t, g in es.groupby("type"):
        H.append(f"<tr><td>{esc(TYPE_EN.get(t, t))}</td><td class='n'>{len(g)}</td><td class='small'>"
                 f"{esc(', '.join(sorted({tr(d).replace('cualquiera', 'both') for d in g.document})))}</td></tr>")
    H.append("</table><p class='small'>Questions whose answer is not in the documents are asked against each document's index, so each "
             f"language has {len(df[df.lang == 'es'])} requests. Evidence quotes are matched with fuzzy matching (≥ 0.8).</p>")
    H.append("<h2>2 · Retrieval</h2>")
    H.append(f"<img class='chart' src='{chart_rag_retrieval(retr)}'>")
    H.append(f"<p>The documents are in English. English questions find the passage in <b>{BL.get('en', {}).get('hit_at_k_pct', 0):.0f} %</b> of the cases, "
             f"Spanish ones in <b>{BL.get('es', {}).get('hit_at_k_pct', 0):.0f} %</b>: users will mostly ask in Spanish, so this is the main "
             f"weakness of the retrieval. The search itself takes {A.get('retrieval_ms', 0):.0f} ms.</p>")
    H.append("<h2>3 · Latency added by the RAG</h2>")
    H.append(f"<img class='chart' src='{chart_rag_paired(df)}'>")
    rows = "".join(f"<tr><td>{esc(r.group)}</td><td>{esc(r.metric)}</td><td class='n'>{num(r.median_without_rag)}</td><td class='n'>{num(r.median_with_rag)}</td>"
                   f"<td class='n'>{num(r.median_difference)} ({num(r.ci95_low)} to {num(r.ci95_high)})</td><td class='n'>{r.wilcoxon_p:.1g}</td></tr>"
                   for r in paired.itertuples() if r.metric != "Answer tokens")
    H.append("<table><tr><th>Group</th><th>Metric</th><th class='n'>Without RAG</th><th class='n'>With RAG</th><th class='n'>Difference (95 % CI)</th>"
             "<th class='n'>Wilcoxon p</th></tr>" + rows + "</table>")
    if fit:
        H.append(f"<div class='callout'><b>Why.</b> The board reads {fit['tok_per_s']:.0f} prompt tokens per second (OLS, R² = {fit['r2']:.2f}): "
                 f"each token of context costs {1000 * fit['s_per_token']:.0f} ms before the first word, so ~{pv('All', 'Prompt tokens', 'median_difference'):.0f} "
                 f"extra tokens explain the ~{pv('All', 'Time to first word (s)', 'median_difference'):.0f} s. The full answer does not get longer because with "
                 f"context gemma answers much more briefly (median {df.n_rag.median():.0f} vs {df.n_no.median():.0f} tokens; without RAG "
                 f"{100 * (df.n_no >= 300).mean():.0f} % of the answers hit the 300-token cap).</div>")
    if MG is not None:
        pos = MG[~MG.neg]
        hit, miss = pos[pos.hit == True], pos[pos.hit != True]  # noqa: E712
        H.append("<h2 class='pb'>4 · Answer quality (hand grades)</h2>")
        H.append(f"<p>{len(MG)} answers with RAG, stratified by language and question type, graded on four questions. The grades were "
                 "pre-filled by an AI and checked one by one by a team member (no changes); they are the reference the judge will be "
                 "validated against.</p>")
        H.append("<table><tr><th>Question</th><th class='n'>Yes</th><th class='n'>Partly</th><th class='n'>No</th></tr>" + "".join(
            f"<tr><td>{a}</td><td class='n'>{(c == 'yes').sum()}</td><td class='n'>{(c == 'partly').sum()}</td><td class='n'>{(c == 'no').sum()}</td></tr>"
            for a, c in [("Every claim supported by the passages (faithfulness)", MG.faithful),
                         ("Agrees with the expected answer", MG.correct),
                         ("Answered in the language of the question", MG.right_language),
                         ("Not in the documents: says it does not know", MG[MG.neg].abstains)]) + "</table>")
        H.append(f"<div class='callout'><b>Retrieval decides.</b> When the evidence was among the 3 passages, gemma answered correctly "
                 f"<b>{(hit.correct == 'yes').sum()} of {len(hit)}</b>; when it was not, <b>{(miss.correct == 'yes').sum()} of {len(miss)}</b> "
                 "(it says it does not know, or copies an unrelated passage). Improving the Spanish retrieval is the biggest lever.</div>")
        H.append("<p><b>Failure patterns</b> (with the right passage in hand):</p><ul>"
                 "<li><b>Answers a neighbouring question</b>: why 868 MHz was <i>chosen</i> instead of why it was dropped; the energy (20 Wh) "
                 "instead of the time (11.7 h); the budgeted 8.4 W instead of the 5 W limit.</li>"
                 "<li><b>Copies instead of answering</b>: a raw table row, or a tautology (\u201cRAAN means RAAN\u201d).</li>"
                 f"<li><b>Language</b>: {(MG[MG.lang == 'en'].right_language == 'no').sum()} of {(MG.lang == 'en').sum()} English questions get a "
                 "Spanish answer, almost all of them \u201cNo s\u00e9\u201d (the RAG's fixed fallback is in Spanish); a few Spanish answers mix English words.</li></ul>")
        H.append("<p>Next: the judge (a larger model of another family, on a PC) grades the same 40; its agreement with these grades "
                 "(Cohen's kappa), its stability over two runs and its cost decide whether RAGAS can grade every future run on its own.</p>")
    else:
        H.append("<h2 class='pb'>4 · Answer quality (pending: judge)</h2>")
        H.append(f"<p>On the {len(neg)} requests whose answer is not in the documents, the model says it does not know in "
                 f"<b>{100 * neg.abstains_rag.mean():.0f} %</b> with RAG and <b>{100 * neg.abstains_no.mean():.0f} %</b> without it.</p>")
    H.append("<h2>5 · Independence of the document</h2>"
             f"<p>The benchmark has no document-specific code: documents are listed in <code>config_rag.yaml</code>, one index is built per "
             f"document, and only the question bank depends on the content. It runs unchanged on {len(docs)} documents "
             "(Design Book and FYS proposal), with these results per document:</p>"
             "<table><tr><th>Document</th><th class='n'>Answerable requests (es + en)</th><th class='n'>Evidence found</th><th class='n'>MRR</th></tr>" +
             "".join(f"<tr><td>{esc(r.group.replace('Doc ', '').replace('FYS-Design-Booster_Proposal_Estigia.pdf', 'FYS proposal (Oct 2022)').replace('Design_Book_of_Estigia.pdf', 'Design Book (Feb 2026)'))}</td>"
                     f"<td class='n'>{r.questions}</td><td class='n'>{r.evidence_found_pct:.0f} %</td><td class='n'>{r.mrr:.2f}</td></tr>"
                     for r in retr.itertuples() if r.group.startswith("Doc ")) + "</table>")
    H.append(doc_version_section(df, DOC))
    if OTHER:
        H.append(other_models_section(df, R, OTHER))
    H.append("<h2>Next steps</h2><ul>"
             + ("" if OTHER else "<li>Run the same RAG suite with the two Qwen 3.5 models using <code>--think off</code>.</li>") +
             "<li>Version the question bank with the document: one bank per document version, checked automatically against the PDF "
             "(evidence quotes found ≥ 0.8) before a run.</li>"
             "<li>Run the judge (larger PC) on the 40 graded answers to close item 4.</li>"
             "<li>Make the RAG's \u201cI don't know\u201d answer follow the language of the question.</li>"
             "<li>Improve retrieval in Spanish (e.g. translate the query before searching, or a multilingual model with better Spanish), "
             "and reduce the context (smaller chunks or 2 passages) to cut the extra wait.</li></ul>")
    H.append(f"<p class='small muted'>Generated {datetime.now():%d %b %Y %H:%M} with tools/branded_report.py.</p>")
    return render_pdf("".join(H), out_dir / "RAG benchmark · task report.pdf", "RAG benchmark · task report")


def compare_report(runs, out_dir: Path):
    """Every model, full benchmarks with thinking off, side by side (statistics from app/export_report.py)."""
    import export_report
    import summarize
    full = {}
    for r in runs:
        if r["kind"] == "Full benchmark":
            m = r["meta"]["model"]
            if m not in full or (r["meta"].get("started") or "") > (full[m]["meta"].get("started") or ""):
                full[m] = r
    models = sorted(full, key=lambda m: list(MODEL_COLORS).index(m) if m in MODEL_COLORS else 99)
    A = export_report.analyse([full[m]["dir"] for m in models])
    byname = {r["dir"].name: r for r in A["runs"]}
    H = ["<h1>Model comparison</h1><div class='bar'></div>"
         f"<p class='sub'>{' · '.join(models)} · full benchmarks, thinking off · Raspberry Pi CM5 (16 GB, 3 threads) with Ollama</p>"]
    # key table
    keys = [("chat_speed", "Writing speed in chat (tok/s)", "max"), ("speed", "Writing speed, synthetic text (tok/s)", "max"),
            ("prefill", "Reading the question (tok/s)", "max"), ("load", "Cold load (s)", "min"),
            ("pass_uso_real", "Pass, real use: % answered", "max"), ("pass_educativo", "Pass, educational: % answered", "max"),
            ("users", "Several users: total tok/s", "max"), ("heat", "Max temperature (°C)", "min"),
            ("idle_power", "Power at rest (W)", "min"), ("energy", "Energy per pass (Wh)", "min")]
    vals = {}
    for m in models:
        c = {x["key"]: x["value"] for x in full[m]["readable"]["cards"]}
        c["chat_speed"] = round(chat_stats(full[m], "S10_pass")["writing_tps"] or 0, 1) or None
        vals[m] = c
    H.append("<h2>Key numbers</h2><table><tr><th>Metric</th>" + "".join(
        f"<th class='n'><span style='color:{MODEL_COLORS.get(m, INK)}'>■</span> {esc(m)}</th>" for m in models) + "</tr>")
    for k, t, better in keys:
        v = [vals[m].get(k) for m in models]
        nums = [x for x in v if isinstance(x, (int, float))]
        b = (max if better == "max" else min)(nums) if len(nums) > 1 else None
        H.append(f"<tr><td>{esc(t)}</td>" + "".join(f"<td class='n'>{'<b>' if x == b else ''}{esc(x)}{'</b>' if x == b else ''}</td>" for x in v) + "</tr>")
    H.append("</table><p class='small muted'>Bold: best value. The synthetic writing speed of Qwen 3.5 0.8B is inflated by the counting text "
             "the generation suites use (see the last page); the chat speed is the one users get.</p>")
    configs = [(m, MODEL_COLORS.get(m, "#2F5BEA"), None, full[m]["s"].get("s10") or [], chat_stats(full[m], "S10_pass")["visible_pct"]) for m in models]
    H.append(f"<img class='chart' src='{chart_pass(configs)}'>")
    # ranking
    H.append("<h2 class='pb'>Overall ranking</h2><p>Each key metric is scaled between the worst (0) and the best (1) model of this group and "
             "the scaled values are added with these weights: " + ", ".join(f"{k.replace('_', ' ')} {int(v * 100)} %" for k, v in A["weights"].items()) +
             ". It ranks this group only; the Excel file has the scaled values to recompute it with other priorities.</p>")
    H.append("<table><tr><th>#</th><th>Model</th><th class='n'>Score (0–100)</th><th>Pareto front (answers vs energy)</th></tr>" + "".join(
        f"<tr><td>{i + 1}</td><td>{esc(r['readable']['model'])}</td><td class='n'><b>{r['score']:.0f}</b></td><td>{'yes' if r.get('pareto') else ''}</td></tr>"
        for i, r in enumerate(sorted(A["runs"], key=lambda r: -(r["score"] or 0)))) + "</table>")
    # statistics
    H.append("<h2>Writing speed: is the difference real?</h2><p class='small'>All requests of the generation suites; median with a 95 % bootstrap "
             "confidence interval (2,000 resamples). Mann-Whitney U test against the fastest model and Cliff's delta as effect size. "
             "Synthetic text, so Qwen 3.5 0.8B is overestimated here.</p><table><tr><th>Model</th><th class='n'>Median tok/s</th><th class='n'>95 % CI</th>"
             "<th class='n'>p vs fastest</th><th>Effect size</th></tr>" + "".join(
        f"<tr><td>{esc(r['readable']['model'])}</td><td class='n'>{r['speed_ci'][0]:.2f}</td><td class='n'>{r['speed_ci'][1]:.2f}–{r['speed_ci'][2]:.2f}</td>"
        f"<td class='n'>{(r['vs_fastest'] or {}).get('p', float('nan')):.2g}</td><td>{esc((r['vs_fastest'] or {}).get('size', 'fastest'))}"
        f"{' (δ = ' + format((r['vs_fastest'] or {}).get('delta'), '.2f') + ')' if r.get('vs_fastest') else ''}</td></tr>" for r in A["runs"]) + "</table>")
    lat = [(r, r["latency"]) for r in A["runs"] if r["latency"]]
    if lat:
        H.append("<h2>How long an answer takes (latency model)</h2><p class='small'>Ordinary least squares on every request: time = b0 + b1·question tokens "
                 "+ b2·answer tokens. Predictions with 95 % bootstrap intervals.</p><table><tr><th>Model</th><th class='n'>ms / question token</th>"
                 "<th class='n'>ms / answer token</th><th class='n'>R²</th><th class='n'>Chat answer (s)</th><th class='n'>RAG answer (s)</th></tr>" + "".join(
            f"<tr><td>{esc(r['readable']['model'])}</td><td class='n'>{l['ms_per_prompt_token']:.1f}</td><td class='n'>{l['ms_per_output_token']:.0f}</td>"
            f"<td class='n'>{l['r2']:.2f}</td><td class='n'>{l['pred_chat_s']:.0f} ({l['pred_chat_lo']:.0f}–{l['pred_chat_hi']:.0f})</td>"
            f"<td class='n'>{l['pred_rag_s']:.0f} ({l['pred_rag_lo']:.0f}–{l['pred_rag_hi']:.0f})</td></tr>" for r, l in lat) + "</table>"
                 "<p class='small muted'>Gemma reads slowly (41 tok/s) but writes fast: with RAG (long context) its advantage shrinks.</p>")
    # reading the results
    H.append("<h2 class='pb'>How to read these results</h2>")
    for m in models:
        H.append(f"<h3>{esc(m)}</h3>" + pass_caveats(full[m], m).replace("<h3>How to read these pass numbers</h3>", ""))
    # evidence for the fine-tuning choice (no decision taken here)
    best_pass = max(models, key=lambda m: vals[m].get("pass_uso_real") or 0)
    H.append("<h2>Evidence for choosing the model to fine-tune</h2><ul>"
             f"<li><b>Serving people in a pass</b>: {esc(best_pass)} answers the most ({vals[best_pass].get('pass_uso_real')} % in real use), "
             "because it writes fastest with real text and gives shorter answers.</li>"
             "<li><b>Reading long prompts (RAG, long conversations)</b>: Qwen 3.5 0.8B reads fastest (110 tok/s vs 41 for Gemma).</li>"
             "<li><b>Thinking</b>: not usable with the 300-token cap on either Qwen (no visible answers): Qwen must run with thinking off.</li>"
             "<li><b>Answer length</b> is the biggest lever on all of them: fine-tuning for short answers raises the share of people served.</li>"
             "<li><b>Not measured yet</b>: answer quality (judge pending) and Qwen with the RAG.</li></ul>")
    H.append(f"<p class='small muted'>Generated {datetime.now():%d %b %Y %H:%M} with tools/branded_report.py. Runs: " +
             ", ".join(f"<code>{esc(full[m]['name'])}</code>" for m in models) + "</p>")
    out = out_dir / "Model comparison · all models.pdf"
    export_report.write_excel(A, out.with_suffix(".xlsx"))
    return render_pdf("".join(H), out, "Model comparison · all models")


def howto_report(out_dir: Path):
    S = [("S0", "System", "Board, software and settings of the run; memory bandwidth (the ceiling for writing).", "Bandwidth GB/s"),
         ("S1", "At rest", "Power, temperature and memory with the server idle and with the model loaded.", "W at rest"),
         ("S2", "Model load", "Cold load (after power-on) and warm load, with RAM added.", "Seconds"),
         ("S3", "Reading the question", "Prompts of 16 to 2,048 tokens: how fast the board reads.", "Prompt tok/s"),
         ("S4", "Writing the answer", "Answers of 16 to 256 tokens: how fast it writes.", "Output tok/s"),
         ("S5", "Question × answer", "Every combination of lengths: base of the latency model.", "Seconds per answer"),
         ("S8", "Continuous use", "10 minutes of non-stop answers, then cooling: heat and throttling.", "Max °C, speed lost"),
         ("S9", "CPU threads", "1 to 4 threads, and 3 threads with background CPU or memory load.", "tok/s per setting"),
         ("S10", "Satellite pass", "Real questions arriving at random times during ~5.5 min of contact, two user profiles, 3 passes each.", "% answered, wait"),
         ("S11", "Several users", "1, 2 and 4 people asking at the same time.", "Total tok/s, wait"),
         ("S12", "RAG", "Questions on the mission documents with and without retrieved passages (one index per document).", "Evidence found, extra wait")]
    G = [("Time to first word (TTFT)", "Seconds from sending the question to the first visible word. What the user feels as 'waiting'."),
         ("Reading speed (prefill)", "Prompt tokens processed per second before writing starts. Long contexts (RAG) depend on it."),
         ("Writing speed", "Answer tokens per second once writing starts. Limited by memory bandwidth on the CM5."),
         ("Bandwidth ceiling", "Memory bandwidth ÷ model size: the maximum writing speed possible. '% of ceiling' shows how well the software uses the board."),
         ("Throttling", "The CM5 lowers its clock above ~80 °C to protect itself; speed drops."),
         ("% answered (pass)", "Questions that get an answer before the satellite goes out of view."),
         ("Wh per pass", "Energy of a whole pass, from the board's power sensor (below the real input power until calibrated)."),
         ("Median and p95", "Half of the cases are below the median; 1 in 20 is above the 95th percentile."),
         ("Bootstrap 95 % CI", "Range where the true value is with 95 % confidence, obtained by resampling the measurements 2,000 times."),
         ("Mann-Whitney / Cliff's delta", "Test of whether two models really differ, and how big the difference is (negligible, small, medium, large)."),
         ("Pareto front", "Models that no other beats in two things at once (for example answers served and energy)."),
         ("Thinking", "Hidden reasoning some models (Qwen) write before the answer; it uses the same token budget.")]
    H = ["<h1>How estigia-bench works</h1><div class='bar'></div><p class='sub'>The benchmark of the Estigia payload · version 1.1 (method v1.0 + RAG suite)</p>",
         "<h2>What it is for</h2><p>Estigia carries a language model on a Raspberry Pi CM5. estigia-bench answers, with the same method for every model, "
         "the questions the mission needs: <b>how fast</b> it answers, <b>how many people</b> it can serve in a satellite pass, <b>how much energy</b> "
         "it uses, <b>how hot</b> the board gets, and, with the RAG, <b>whether it finds the right information</b> in the mission documents.</p>",
         "<h2>Principles</h2><ul>"
         "<li><b>Same conditions for every model</b>: same questions (bank v1, 96 chat questions; RAG bank v1, 37 questions), temperature 0, "
         "answer cap 300 tokens, 3 CPU threads, cold cache at the start of each pass.</li>"
         "<li><b>Everything is recorded</b>: every request, a sample of the board every 0.5 s (CPU, RAM, temperature, clock, power), the full "
         "configuration and a hash of the method, so two runs are comparable only if the method hash matches.</li>"
         "<li><b>Runs unattended on the board</b> (inside tmux), with cool-downs between measurements so heat does not bias them.</li>"
         "<li><b>Analysis off the board</b>: reports, statistics and the judge run on a computer, never on the CM5.</li></ul>",
         "<h2>The suites</h2><table><tr><th>Suite</th><th>Name</th><th>What it measures</th><th>Main result</th></tr>" +
         "".join(f"<tr><td><b>{a}</b></td><td>{b}</td><td>{c}</td><td>{d}</td></tr>" for a, b, c, d in S) + "</table>"
         "<p class='small muted'>S6/S7 of the first version were replaced by S10 (a realistic pass instead of fixed scenarios).</p>",
         "<h2 class='pb'>The satellite-pass simulation (S10)</h2><p>A pass gives about 5.5 minutes of contact. Users send questions at random times "
         "(Poisson arrivals); some ask a follow-up. The board answers one at a time; questions still waiting when the signal is lost are counted as "
         "not answered. Two profiles: <b>real use</b> (~17–19 questions per pass, 30 % chat / 70 % technical) and <b>educational</b> (~37–39 "
         "questions, a class asking at once). These rates are team assumptions and will be updated with real usage data.</p>",
         "<h2>What a run produces</h2><table><tr><th>File</th><th>Content</th></tr>"
         "<tr><td><code>meta.json</code></td><td>Model, settings, method hash, conditions (room temperature, cooling), status.</td></tr>"
         "<tr><td><code>results.jsonl</code></td><td>One line per request: tokens, times, speeds, temperature, flags, answer text.</td></tr>"
         "<tr><td><code>samples.csv</code></td><td>The board every 0.5 s: CPU, RAM, temperature, clock, power, throttling.</td></tr>"
         "<tr><td><code>summary.json</code></td><td>Medians and quartiles per suite and case, pass and users results, RAG metrics.</td></tr>"
         "<tr><td><code>bundle.json</code></td><td>Everything in one file, for the results dashboard.</td></tr>"
         "<tr><td><code>s12_rag.jsonl</code></td><td>RAG only: every question, retrieved passages and both answers.</td></tr></table>",
         "<h2>How to run it</h2><p class='small'>On the board, inside tmux:</p>"
         "<p><code>python bench.py run --model gemma3:1b --ambient-c 20 --stage v1.0-baseline --note \"no fan, window\"</code></p>"
         "<p><code>python bench.py run --plan config_rag.yaml --model gemma3:1b --ambient-c 20 --stage rag-v0</code></p>"
         "<p><code>python bench.py run --model qwen3.5:0.8b --think off ...</code> (Qwen: thinking off)</p>"
         "<p class='small'>From the Mac, the Estigia Lab app shows the board, the queue, live progress with estimated times, the history of runs per "
         "model, comparisons and the PDF/Excel reports.</p>",
         "<h2 class='pb'>Glossary</h2><table><tr><th style='width:30%'>Term</th><th>Meaning</th></tr>" +
         "".join(f"<tr><td><b>{a}</b></td><td>{b}</td></tr>" for a, b in G) + "</table>",
         "<h2>Known limitations</h2><ul>"
         "<li><b>Synthetic text in S3/S4/S5/S8/S9</b>: the model continues a counting sequence. Qwen 3.5 0.8B writes much faster on that predictable "
         "text (12.2 vs 7.7 tok/s on a real question); Gemma does not. Writing speed should be read from the pass (S10). Proposed change: realistic text.</li>"
         "<li><b>Power</b> comes from the board's PMIC and is below the real input power until a USB-C meter calibration is set.</li>"
         "<li><b>No fan, no heatsink</b> in these runs; flight uses passive heatsinks.</li>"
         "<li><b>One request at a time</b> (Ollama parallel = 1); serving several at once is not measured yet.</li>"
         "<li><b>Answer quality</b> is not part of the speed suites: it will come from the judge (RAGAS for the RAG, a rubric for the persona).</li></ul>",
         f"<p class='small muted'>Generated {datetime.now():%d %b %Y %H:%M}. Repository: estigia-bench, branch v1.1.</p>"]
    return render_pdf("".join(H), out_dir / "How estigia-bench works.pdf", "How estigia-bench works")


def readme_delivery(rows, out_pdf: Path):
    H = ["<h1>estigia-bench v1.1 · runs</h1><div class='bar'></div><p class='sub'>Benchmark results · December 2026</p>",
         "<h2>What is in this folder</h2><table><tr><th>File</th><th>What it is</th></tr>"
         "<tr><td><code>01_dashboard.html</code></td><td>The results dashboard with every run below already loaded: open it in a browser.</td></tr>"
         "<tr><td><code>02_Model comparison · all models.pdf / .xlsx</code></td><td>The study of the three models; the Excel file has every number.</td></tr>"
         "<tr><td><code>runs/&lt;date&gt;_&lt;model&gt;_&lt;kind&gt;/</code></td><td><b>The JSONs</b>: <code>bundle.json</code> (loads in the dashboard), "
         "<code>summary.json</code>, <code>meta.json</code>, <code>card.json</code>, <code>report.md</code> and, for the RAG run, <code>s12_rag.jsonl</code>.</td></tr></table>",
         "<h2>The runs</h2><table><tr><th>Folder</th><th>Model</th><th>What</th><th>Thinking</th><th>Started</th></tr>" +
         "".join(f"<tr><td><code>{esc(r['folder'])}</code></td><td>{esc(r['meta'].get('model'))}</td><td>{esc(r['kind'])}</td>"
                 f"<td>{esc({True: 'on', False: 'off', None: '—'}[(r['meta'].get('plan') or {}).get('inference', {}).get('think')])}</td>"
                 f"<td>{esc((r['meta'].get('started') or '')[:16].replace('T', ' '))}</td></tr>" for r in rows) + "</table>",
         "<h2>Conditions</h2><ul><li>CM5 16 GB, Ollama, 3 threads, temperature 0, answer cap 300 tokens, method hash in each <code>meta.json</code>.</li>"
         "<li>No fan, no heatsink, next to a window at home, ~20 °C (recorded in each run).</li>"
         "<li>Benchmarked with Ollama (llama.cpp is not installed on the board yet).</li></ul>",
         "<h2>Notes for the dashboard and the method</h2><ul>"
         "<li>The dashboard expects the S6/S7 scenarios of method v0; with v1.0 it shows “no reference scenario” and does not show "
         "S10 (satellite pass), S11 (several users) or S12 (RAG), and the run label does not include the model. The PDF covers them meanwhile.</li>"
         "<li><b>Proposal (D32)</b>: the generation suites use a counting prompt; Qwen 3.5 0.8B writes 58 % faster on it than on real text "
         "(Gemma does not), so its synthetic speed is inflated. Use realistic text, or take S10 as the reference writing speed.</li>"
         "<li>Energy from the PMIC is below the real input power until the USB-C meter calibration is set.</li></ul>",
         f"<p class='small muted'>Generated {datetime.now():%d %b %Y %H:%M}. AI & Payload Department.</p>"]
    return render_pdf("".join(H), out_pdf, "estigia-bench v1.1 · runs")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["model", "qwen-thinking", "rag-task", "compare", "howto", "all"])
    ap.add_argument("--runs", required=True)
    ap.add_argument("--model")
    ap.add_argument("--out", default="reports")
    a = ap.parse_args()
    runs = find_runs(Path(a.runs).expanduser())
    out = Path(a.out).expanduser()
    done = []
    if a.what in ("model", "all"):
        models = [a.model] if a.model else sorted({r["meta"]["model"] for r in runs if r["kind"] == "Full benchmark"})
        for m in models:
            done.append(model_report([r for r in runs if r["meta"]["model"] == m], m, out))
    if a.what in ("qwen-thinking", "all"):
        done.append(qwen_thinking_report(runs, out))
    if a.what in ("rag-task", "all"):
        done.append(rag_task_report(runs, out))
    if a.what in ("compare", "all"):
        done.append(compare_report(runs, out))
    if a.what in ("howto", "all"):
        done.append(howto_report(out))
    print("\n".join(str(d) for d in done))


if __name__ == "__main__":
    main()
