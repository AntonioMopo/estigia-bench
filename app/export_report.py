"""Comparative study of several runs -> PDF report + Excel workbook.

Statistics used (each one explained in the report in plain words):
  * Composite ranking: min-max normalisation of the key metrics + weighted sum (weights stated).
  * Generation speed: per-request distribution, median with a bootstrap 95 % confidence
    interval (2,000 resamples), Mann-Whitney U test against the fastest model and
    Cliff's delta as effect size.
  * Latency model: ordinary least squares  e2e = b0 + b1*P + b2*N  on every measured request
    (P = prompt tokens, N = output tokens), R^2, and predictions with bootstrap intervals for a
    typical chat answer and for a RAG answer.
  * Heat: linear regression of speed on temperature (tok/s lost per +10 °C, 95 % CI) and the
    share of requests measured while the board was throttling.
  * Pareto front: models that no other beats at the same time in answers served and energy.

    python3 app/export_report.py RUN_DIR [RUN_DIR ...] --out app/out/report
"""
import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import summarize  # noqa: E402

RNG = np.random.default_rng(42)
COLORS = ["#2f5bea", "#e07a1f", "#12805c", "#b42318", "#7a3fd1", "#0e7490"]
WEIGHTS = {"speed": 0.25, "pass_uso_real": 0.25, "pass_educativo": 0.15, "prefill": 0.15,
           "energy": 0.10, "heat": 0.10}
TYPICAL = {"chat": (150, 113), "rag": (1000, 60)}      # (prompt tokens, output tokens)


def _requests(run_dir: Path):
    import pandas as pd
    rows = []
    f = run_dir / "results.jsonl"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                r.pop("text", None)
                rows.append(r)
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    if "warmup" in df:
        df = df[~df["warmup"].fillna(False).astype(bool)]
    if "concurrent" in df:
        df = df[~df["concurrent"].fillna(False).astype(bool)]
    return df


def boot_ci(x, stat=np.median, n=2000):
    x = np.asarray([v for v in x if v is not None and not (isinstance(v, float) and math.isnan(v))], float)
    if len(x) < 3:
        return (stat(x) if len(x) else np.nan, np.nan, np.nan)
    bs = [stat(RNG.choice(x, len(x))) for _ in range(n)]
    return stat(x), np.percentile(bs, 2.5), np.percentile(bs, 97.5)


def cliffs_delta(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    if not len(a) or not len(b):
        return np.nan
    gt = sum((x > b).sum() for x in a)
    lt = sum((x < b).sum() for x in a)
    return (gt - lt) / (len(a) * len(b))


def delta_words(d):
    a = abs(d)
    return "negligible" if a < 0.147 else "small" if a < 0.33 else "medium" if a < 0.474 else "large"


def latency_model(df):
    """OLS e2e = b0 + b1*P + b2*N on requests with both counts. Returns coefficients, R^2, predictor."""
    d = df.dropna(subset=["p_actual", "n_actual", "e2e_s"]) if not df.empty else df
    d = d[d["suite"].isin(["S3_prefill", "S4_generation", "S5_matrix"])] if not d.empty else d
    if len(d) < 6:
        return None
    X = np.column_stack([np.ones(len(d)), d["p_actual"].astype(float), d["n_actual"].astype(float)])
    y = d["e2e_s"].astype(float).to_numpy()
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    pred = X @ beta
    r2 = 1 - ((y - pred) ** 2).sum() / max(((y - y.mean()) ** 2).sum(), 1e-12)
    out = {"b0_s": beta[0], "ms_per_prompt_token": beta[1] * 1000, "ms_per_output_token": beta[2] * 1000,
           "r2": r2, "n": len(d)}
    for name, (p, n) in TYPICAL.items():
        preds = []
        for _ in range(500):
            idx = RNG.integers(0, len(d), len(d))
            b, *_ = np.linalg.lstsq(X[idx], y[idx], rcond=None)
            preds.append(b[0] + b[1] * p + b[2] * n)
        out[f"pred_{name}_s"] = beta[0] + beta[1] * p + beta[2] * n
        out[f"pred_{name}_lo"], out[f"pred_{name}_hi"] = np.percentile(preds, [2.5, 97.5])
    return out


def thermal(df):
    from scipy import stats
    col = "tg_tps_client" if "tg_tps_client" in df else "tg_tps_backend"
    if df.empty or col not in df or "temp_start_c" not in df:
        return None
    d = df.dropna(subset=[col, "temp_start_c"])
    if "n_actual" in d and (d["n_actual"] >= 32).sum() >= 8:
        d = d[d["n_actual"] >= 32]
    if len(d) < 8 or d["temp_start_c"].nunique() < 3:
        return None
    lr = stats.linregress(d["temp_start_c"].astype(float), d[col].astype(float))
    thr = d["throttled_start"].astype(str) if "throttled_start" in d else None
    throttled = None
    if thr is not None:
        vals = [int(v, 16) & 0xF for v in thr if v.startswith("0x")]
        throttled = 100 * sum(1 for v in vals if v) / len(vals) if vals else None
    return {"slope_per_10c": lr.slope * 10, "slope_ci": 1.96 * lr.stderr * 10, "r": lr.rvalue,
            "p_value": lr.pvalue, "temp_min": d["temp_start_c"].min(), "temp_max": d["temp_start_c"].max(),
            "throttled_pct": throttled, "x": d["temp_start_c"].to_numpy(float), "y": d[col].to_numpy(float),
            "intercept": lr.intercept, "slope": lr.slope}


def gen_speeds(df):
    col = "tg_tps_client" if "tg_tps_client" in df else "tg_tps_backend"
    if df.empty or col not in df:
        return np.array([])
    d = df[df["suite"].isin(["S4_generation", "S5_matrix"])]
    if "n_actual" in d and (d["n_actual"] >= 32).sum() >= 8:
        d = d[d["n_actual"] >= 32]
    return d[col].dropna().to_numpy(float)


def analyse(run_dirs, weights=None):
    W = {k: float(v) for k, v in (weights or WEIGHTS).items() if float(v) > 0} or WEIGHTS
    runs = []
    for rd in run_dirs:
        rd = Path(rd)
        s = summarize.load_run(rd)
        r = summarize.readable(s)
        df = _requests(rd)
        runs.append({"dir": rd, "summary": s, "readable": r, "label": r["label"], "df": df,
                     "cards": {c["key"]: c for c in r["cards"]}, "speeds": gen_speeds(df),
                     "latency": latency_model(df), "thermal": thermal(df)})
    # ranking
    keys = [k for k in W if sum(1 for r in runs if isinstance(r["cards"].get(k, {}).get("value"), (int, float))) >= 1]
    better = {k: b for k, _, b in [(k, t, b) for k, t, b in summarize.COMPARE_KEYS]}
    for k in keys:
        vals = [r["cards"].get(k, {}).get("value") for r in runs]
        nums = [v for v in vals if isinstance(v, (int, float))]
        lo, hi = min(nums), max(nums)
        for r, v in zip(runs, vals):
            if not isinstance(v, (int, float)):
                r.setdefault("norm", {})[k] = None
                continue
            z = 0.5 if hi == lo else (v - lo) / (hi - lo)
            r.setdefault("norm", {})[k] = z if better.get(k, "max") == "max" else 1 - z
    for r in runs:
        w = {k: W[k] for k in keys if (r.get("norm") or {}).get(k) is not None}
        tot = sum(w.values())
        r["score"] = 100 * sum(W[k] * r["norm"][k] for k in w) / tot if tot else None
    # speeds: bootstrap CI and tests against the fastest
    from scipy import stats
    for r in runs:
        r["speed_ci"] = boot_ci(r["speeds"]) if len(r["speeds"]) else (np.nan, np.nan, np.nan)
    fastest = max(runs, key=lambda r: r["speed_ci"][0] if not math.isnan(r["speed_ci"][0]) else -1)
    for r in runs:
        if r is fastest or len(r["speeds"]) < 3 or len(fastest["speeds"]) < 3:
            r["vs_fastest"] = None
            continue
        u = stats.mannwhitneyu(fastest["speeds"], r["speeds"], alternative="two-sided")
        d = cliffs_delta(fastest["speeds"], r["speeds"])
        r["vs_fastest"] = {"p": u.pvalue, "delta": d, "size": delta_words(d)}
    # Pareto: maximise answered (real use), minimise energy per pass
    pts = [(r, r["cards"].get("pass_uso_real", {}).get("value"), r["cards"].get("energy", {}).get("value")) for r in runs]
    pts = [(r, a, e) for r, a, e in pts if isinstance(a, (int, float)) and isinstance(e, (int, float))]
    for r, a, e in pts:
        r["pareto"] = not any((a2 >= a and e2 <= e) and (a2 > a or e2 < e) for _, a2, e2 in pts)
    return {"runs": runs, "fastest": fastest["label"], "weights": {k: W[k] for k in keys}}


# --------------------------------------------------------------------------- #
# Outputs
# --------------------------------------------------------------------------- #
def write_excel(A, path):
    import pandas as pd
    runs = A["runs"]
    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        rows = []
        for r in sorted(runs, key=lambda r: -(r["score"] or 0)):
            row = {"run": r["label"], "score_0_100": round(r["score"], 1) if r["score"] is not None else None,
                   "pareto_front": r.get("pareto")}
            for k, title, _ in summarize.COMPARE_KEYS:
                row[title] = r["cards"].get(k, {}).get("value")
            for k, v in (r.get("norm") or {}).items():
                row[f"normalised {k} (0-1)"] = None if v is None else round(v, 3)
            rows.append(row)
        pd.DataFrame(rows).to_excel(xw, "Ranking", index=False)
        pd.DataFrame([{"metric": k, "weight": w} for k, w in A["weights"].items()]).to_excel(xw, "Ranking weights", index=False)
        pd.DataFrame([{"run": r["label"], "median_tok_s": r["speed_ci"][0], "ci95_low": r["speed_ci"][1],
                       "ci95_high": r["speed_ci"][2], "requests": len(r["speeds"]),
                       "mann_whitney_p_vs_fastest": (r["vs_fastest"] or {}).get("p"),
                       "cliffs_delta_vs_fastest": (r["vs_fastest"] or {}).get("delta"),
                       "effect_size": (r["vs_fastest"] or {}).get("size")} for r in runs]).to_excel(xw, "Generation speed", index=False)
        pd.DataFrame([{"run": r["label"], **{k: v for k, v in (r["latency"] or {}).items()}} for r in runs]).to_excel(xw, "Latency model (OLS)", index=False)
        pd.DataFrame([{"run": r["label"], **{k: v for k, v in (r["thermal"] or {}).items() if not isinstance(v, np.ndarray)}}
                      for r in runs]).to_excel(xw, "Heat", index=False)
        p10 = [{"run": r["label"], **{k: v for k, v in p.items() if not isinstance(v, (list, dict))}}
               for r in runs for p in r["summary"].get("s10") or []]
        if p10:
            pd.DataFrame(p10).to_excel(xw, "Satellite pass", index=False)
        p11 = [{"run": r["label"], **u} for r in runs for u in r["summary"].get("s11") or []]
        if p11:
            pd.DataFrame(p11).to_excel(xw, "Several users", index=False)
        rag = [{"run": r["label"], "group": g, **v} for r in runs if r["summary"].get("s12")
               for g, v in [("all", r["summary"]["s12"]["all"])] + [(f"lang {k}", v) for k, v in r["summary"]["s12"]["by_lang"].items()]]
        if rag:
            pd.DataFrame(rag).to_excel(xw, "RAG", index=False)
        allreq = []
        for r in runs:
            if not r["df"].empty:
                d = r["df"].copy()
                d.insert(0, "run", r["label"])
                allreq.append(d)
        if allreq:
            cols = ["run", "id", "suite", "variant", "rep", "p_actual", "n_actual", "ttft_s", "e2e_s", "pp_tps_backend",
                    "tg_tps_client", "tg_tps_backend", "temp_start_c", "temp_end_c", "throttled_start", "flags"]
            big = pd.concat(allreq, ignore_index=True)
            big[[c for c in cols if c in big]].astype(str).replace("nan", "").to_excel(xw, "All requests", index=False)
        for ws in xw.book.worksheets:
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = min(48, max(10, max(len(str(c.value or "")) for c in col[:50]) + 2))
    return path


SECTIONS = {"radar": "Strengths at a glance (radar)", "speed": "Writing speed (bootstrap, tests)",
            "latency": "Latency model (regression)", "heat": "Heat costs speed", "pass": "Satellite pass",
            "users": "Several users", "pareto": "Pareto front", "rag": "RAG", "method": "Method notes"}


def write_pdf(A, path, sections=None):
    want = lambda k: sections is None or k in sections  # noqa: E731
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
                         "axes.titleweight": "bold", "axes.titlesize": 12})
    runs = A["runs"]
    lab = [r["label"].replace(" · ", "\n", 1) for r in runs]
    col = [COLORS[i % len(COLORS)] for i in range(len(runs))]

    def text_page(pdf, title, paras, table=None):
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.text(0.08, 0.94, title, fontsize=18, weight="bold")
        y = 0.90
        for p in paras:
            import textwrap
            lines = textwrap.wrap(p, 95)
            fig.text(0.08, y, "\n".join(lines), fontsize=10, va="top", linespacing=1.5)
            y -= 0.022 * (len(lines) + 1)
        if table:
            ax = fig.add_axes([0.04, max(0.05, y - 0.04 - 0.035 * len(table[1])), 0.92, 0.035 * (len(table[1]) + 1)])
            ax.axis("off")
            t = ax.table(cellText=table[1], colLabels=table[0], loc="upper center", cellLoc="center")
            t.auto_set_font_size(False)
            t.set_fontsize(8)
            t.scale(1, 1.6)
            t.auto_set_column_width(list(range(len(table[0]))))
            for (i, j), c in t.get_celld().items():
                if i == 0:
                    c.set_facecolor("#eef1f6")
                    c.set_text_props(weight="bold")
        pdf.savefig(fig)
        plt.close(fig)

    def chart_page(pdf, title, explain, draw, notes=None):
        import textwrap
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.text(0.08, 0.95, title, fontsize=15, weight="bold")
        lines = textwrap.wrap(explain, 100)
        fig.text(0.08, 0.92, "\n".join(lines), fontsize=9.5, va="top", linespacing=1.5, color="#344054")
        top = 0.92 - 0.0165 * len(lines) - 0.05
        ax = fig.add_axes([0.13, top - 0.40, 0.8, 0.40])
        draw(fig, ax)
        y = top - 0.40 - 0.09
        for n in notes or []:
            nl = textwrap.wrap("• " + n, 105)
            fig.text(0.08, y, "\n".join(nl), fontsize=8.8, va="top", linespacing=1.45)
            y -= 0.0155 * len(nl) + 0.006
        pdf.savefig(fig)
        plt.close(fig)

    ranked = sorted(runs, key=lambda r: -(r["score"] or 0))
    with PdfPages(path) as pdf:
        best = ranked[0]
        intro = [f"Generated {datetime.now():%d %b %Y %H:%M} by Estigia Lab from {len(runs)} runs of estigia-bench on the CM5.",
                 "Each model was measured with the same method (questions, answer limits, 3 CPU threads, cache state). "
                 "Conditions of each run (room temperature, cooling, thinking mode) are in the run names and notes.",
                 f"Overall best balance: {best['label']} (score {best['score']:.0f}/100). The score normalises each key metric "
                 "between the worst (0) and the best (1) model of this group and adds them with these weights: "
                 + ", ".join(f"{k.replace('_', ' ')} {int(v * 100)} %" for k, v in A["weights"].items())
                 + ". It ranks this group only; the normalised values and the weights are in the Excel file, so the ranking can be "
                 "recomputed with other priorities.",
                 f"Fastest writer: {A['fastest']}."]
        hdr = ["Run", "Score", "Writes\n(tok/s)", "Reads\n(tok/s)", "Pass real use\n(% answered)", "Pass educ.\n(% answered)",
               "Max °C", "Energy/pass\n(Wh)", "Pareto"]
        short = lambda r: (r["readable"]["model"] or "?") + ("" if "thinking" not in r["label"] else (" (think " + r["label"].split("thinking ")[-1] + ")"))
        rows = [[short(r), f"{r['score']:.0f}" if r["score"] is not None else "—"] +
                [str(r["cards"].get(k, {}).get("value", "—")) for k in ("speed", "prefill", "pass_uso_real", "pass_educativo", "heat", "energy")]
                + ["yes" if r.get("pareto") else ""] for r in ranked]
        text_page(pdf, "Model comparison · estigia-bench", intro, (hdr, rows))

        # radar of normalised metrics
        keys = list(A["weights"])
        if want("radar") and len(keys) >= 3:
            def radar(fig, ax):
                ax.remove()
                ax = fig.add_axes([0.15, 0.25, 0.7, 0.5], polar=True)
                ang = np.linspace(0, 2 * np.pi, len(keys), endpoint=False).tolist()
                for r, c in zip(runs, col):
                    v = [(r.get("norm") or {}).get(k) or 0 for k in keys]
                    ax.plot(ang + ang[:1], v + v[:1], color=c, lw=2, label=r["label"])
                    ax.fill(ang + ang[:1], v + v[:1], color=c, alpha=.08)
                ax.set_xticks(ang)
                ax.set_xticklabels([k.replace("pass_", "pass ").replace("_", " ") for k in keys])
                ax.set_yticks([0.25, 0.5, 0.75, 1])
                ax.set_yticklabels([])
                ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.08), fontsize=8)
            chart_page(pdf, "Strengths at a glance", "Each axis is one key metric, scaled so that the best model of the group "
                       "reaches the edge (1) and the worst the centre (0); lower-is-better metrics (heat, energy) are flipped. "
                       "A bigger, rounder shape means a better all-round model.", radar)

        if want("speed") and any(len(r["speeds"]) for r in runs):
            def speeds(fig, ax):
                data = [r["speeds"] for r in runs]
                bp = ax.boxplot([d if len(d) else [np.nan] for d in data], patch_artist=True, widths=.5)
                for p, c in zip(bp["boxes"], col):
                    p.set_facecolor(c)
                    p.set_alpha(.35)
                for i, r in enumerate(runs):
                    m, lo, hi = r["speed_ci"]
                    if not math.isnan(m):
                        ax.errorbar(i + 1, m, yerr=[[m - lo], [hi - m]] if not math.isnan(lo) else None, fmt="o", color="k", capsize=6)
                        ax.annotate(f"{m:.1f}", (i + 1.08, m), fontsize=9)
                ax.set_xticks(range(1, len(runs) + 1))
                ax.set_xticklabels(lab, fontsize=8)
                ax.set_ylabel("tokens per second while writing")
            lines = [f"{r['label']}: median {r['speed_ci'][0]:.1f} tok/s (95 % CI {r['speed_ci'][1]:.1f}–{r['speed_ci'][2]:.1f})"
                     + (f"; vs fastest p = {r['vs_fastest']['p']:.3g}, effect {r['vs_fastest']['size']} (Cliff's δ = {r['vs_fastest']['delta']:.2f})"
                        if r.get("vs_fastest") else "") for r in runs if len(r["speeds"])]
            chart_page(pdf, "Writing speed", "Every measured answer of the generation suites (S4, S5) is one point. Boxes show the middle "
                       "half of the answers; black dots the median with its 95 % bootstrap confidence interval (2,000 resamples). "
                       "The Mann-Whitney test says whether the difference with the fastest model is real (p < 0.05) and Cliff's delta "
                       "how big it is.", speeds, lines)

        lat = [(r, r["latency"]) for r in runs if r["latency"]]
        if want("latency") and lat:
            def latplot(fig, ax):
                x = np.arange(len(lat))
                for j, (name, off) in enumerate([("chat", -0.18), ("rag", 0.18)]):
                    v = [l[f"pred_{name}_s"] for _, l in lat]
                    e = [[l[f"pred_{name}_s"] - l[f"pred_{name}_lo"] for _, l in lat], [l[f"pred_{name}_hi"] - l[f"pred_{name}_s"] for _, l in lat]]
                    ax.bar(x + off, v, 0.34, yerr=e, capsize=4, color=["#2f5bea", "#e07a1f"][j], alpha=.8,
                           label={"chat": f"typical chat answer (P={TYPICAL['chat'][0]}, N={TYPICAL['chat'][1]})",
                                  "rag": f"RAG answer (P={TYPICAL['rag'][0]}, N={TYPICAL['rag'][1]})"}[name])
                    for xi, vi in zip(x + off, v):
                        ax.annotate(f"{vi:.0f} s", (xi, vi), ha="center", va="bottom", fontsize=8)
                ax.set_xticks(x)
                ax.set_xticklabels([r["label"].replace(" · ", "\n", 1) for r, _ in lat], fontsize=8)
                ax.set_ylabel("predicted seconds to the complete answer")
                ax.legend(fontsize=8)
            expl = ("A linear model fitted to every measured request (ordinary least squares): time = b0 + b1·(prompt tokens) + "
                    "b2·(output tokens). b1 is the cost of reading, b2 the cost of writing. It predicts the time of any answer, here a "
                    "typical chat answer and a RAG answer, with 95 % bootstrap intervals.")
            chart_page(pdf, "How long an answer takes (latency model)", expl, latplot, [
                f"{r['label']}: {l['ms_per_prompt_token']:.1f} ms per prompt token, {l['ms_per_output_token']:.0f} ms per output token, "
                f"R² = {l['r2']:.2f} ({l['n']} requests); chat answer {l['pred_chat_s']:.0f} s, RAG answer {l['pred_rag_s']:.0f} s" for r, l in lat])

        th = [(r, r["thermal"]) for r in runs if r["thermal"]]
        if want("heat") and th:
            def thplot(fig, ax):
                for (r, t), c in zip(th, col):
                    ax.scatter(t["x"], t["y"], s=10, alpha=.35, color=c)
                    xs = np.linspace(t["temp_min"], t["temp_max"], 20)
                    ax.plot(xs, t["intercept"] + t["slope"] * xs, color=c, lw=2, label=r["label"])
                ax.axvline(80, color="#b42318", ls="--", lw=1)
                ax.text(80.3, ax.get_ylim()[1] * 0.98, "throttling\nstarts ~80 °C", color="#b42318", fontsize=8, va="top")
                ax.set_xlabel("board temperature when the answer started (°C)")
                ax.set_ylabel("writing speed (tok/s)")
                ax.legend(fontsize=8)
            chart_page(pdf, "Heat costs speed", "Writing speed against board temperature, with a linear regression per model: "
                       "how much speed the heat costs.", thplot,
                       [f"{r['label']}: {t['slope_per_10c']:+.2f} tok/s per +10 °C (95 % CI ±{t['slope_ci']:.2f}, r = {t['r']:.2f}, p = {t['p_value']:.2g})"
                        + (f"; {t['throttled_pct']:.0f} % of answers measured while throttling" if t.get("throttled_pct") is not None else "")
                        for r, t in th])

        p10 = [(r, p) for r in runs for p in r["summary"].get("s10") or []]
        if want("pass") and p10:
            def passplot(fig, ax):
                profs = sorted({p["profile"] for _, p in p10})
                x = np.arange(len(profs))
                w = 0.8 / len(runs)
                for i, (r, c) in enumerate(zip(runs, col)):
                    v = [next((p.get("served_pct") for rr, p in p10 if rr is r and p["profile"] == pr), np.nan) for pr in profs]
                    ax.bar(x + i * w - 0.4 + w / 2, v, w, color=c, label=r["label"])
                    for xi, vi in zip(x + i * w - 0.4 + w / 2, v):
                        if not math.isnan(vi):
                            ax.annotate(f"{vi:.0f}%", (xi, vi), ha="center", va="bottom", fontsize=8)
                ax.set_xticks(x)
                ax.set_xticklabels([p.replace("_", " ") for p in profs])
                ax.set_ylim(0, 110)
                ax.set_ylabel("% of questions answered before loss of signal")
                ax.legend(fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.08), ncol=2)
            chart_page(pdf, "Satellite pass: how many people get an answer", "Simulation of real satellite passes (S10): people send "
                       "questions at random times during the ~5.5 min of chat; the board answers them in order. Bars show how many get an "
                       "answer before the satellite is gone.", passplot,
                       [f"{r['label']}, {p['profile'].replace('_', ' ')}: {p.get('served_pct') or 0:.0f} % answered; wait to the first word "
                        f"median {p.get('ttft_p50_s') or float('nan'):.0f} s, 95th percentile {p.get('ttft_p95_s') or float('nan'):.0f} s" for r, p in p10])

        p11 = [(r, r["summary"].get("s11")) for r in runs if r["summary"].get("s11")]
        if want("users") and p11:
            def usersplot(fig, ax):
                for (r, s), c in zip(p11, col):
                    ax.plot([u["users"] for u in s], [u.get("aggregate_tps") for u in s], "o-", color=c, lw=2, label=r["label"])
                ax.set_ylim(bottom=0)
                ax.set_xlabel("people asking at the same time")
                ax.set_ylabel("total tokens per second")
                ax.legend(fontsize=8)
            chart_page(pdf, "Several users at once", "Total output when 1, 2 or 4 people ask at the same time (S11). A flat line means "
                       "the board shares the same speed between them (queue); a rising line means it can serve them in parallel.", usersplot)

        par = [r for r in runs if r.get("pareto") is not None]
        if want("pareto") and len(par) >= 2:
            def parplot(fig, ax):
                for r, c in zip(runs, col):
                    a, e = r["cards"].get("pass_uso_real", {}).get("value"), r["cards"].get("energy", {}).get("value")
                    if isinstance(a, (int, float)) and isinstance(e, (int, float)):
                        ax.scatter(e, a, s=160 if r.get("pareto") else 70, color=c, edgecolor="k" if r.get("pareto") else "none", zorder=3)
                        ax.annotate(r["label"], (e, a), xytext=(6, 6), textcoords="offset points", fontsize=8)
                ax.set_xlabel("energy per pass (Wh)  ← better")
                ax.set_ylabel("% answered, real use  ↑ better")
            chart_page(pdf, "Trade-off: answers vs energy (Pareto front)", "Circled models are on the Pareto front: no other model answers "
                       "more people with less energy at the same time. Models off the front are beaten on both counts by someone.", parplot)

        rag = [(r, r["summary"]["s12"]) for r in runs if r["summary"].get("s12")]
        if want("rag") and rag:
            def ragplot(fig, ax):
                langs = sorted({l for _, s in rag for l in s["by_lang"]})
                x = np.arange(len(langs))
                w = 0.8 / len(rag)
                for i, ((r, s), c) in enumerate(zip(rag, col)):
                    v = [s["by_lang"].get(l, {}).get("hit_at_k_pct") or 0 for l in langs]
                    ax.bar(x + i * w - 0.4 + w / 2, v, w, color=c, label=r["label"])
                ax.set_xticks(x)
                ax.set_xticklabels(langs)
                ax.set_ylim(0, 100)
                ax.set_ylabel("% questions with the evidence in the context")
                ax.legend(fontsize=8)
            chart_page(pdf, "RAG: does the search find the evidence?", "Share of questions whose retrieved passages contain the expected "
                       "evidence, by language of the question. The documents are in English; users will mostly ask in Spanish.", ragplot,
                       [f"{r['label']}: found {s['all'].get('hit_at_k_pct') or 0:.0f} %, +{s['all'].get('extra_prompt_tokens') or 0:.0f} prompt tokens, "
                        f"+{s['all'].get('extra_ttft_s') or 0:.1f} s to the first word" for r, s in rag])

        if want("method"):
          text_page(pdf, "Method notes", [
            "Requests marked as warm-up or measured with other requests at the same time are excluded from per-request statistics.",
            "Bootstrap: the requests of a run are resampled with replacement 2,000 times (500 for the latency model) and the 2.5th and "
            "97.5th percentiles of the statistic give the 95 % interval. Mann-Whitney U is a rank test that does not assume normal data; "
            "Cliff's delta goes from -1 to 1 (|δ| < 0.15 negligible, < 0.33 small, < 0.47 medium, otherwise large).",
            "The latency model is linear in prompt and output tokens; R² says how much of the variation in time it explains. "
            "Heat effects are associations measured during the runs, not controlled experiments.",
            "Energy figures come from the board's PMIC unless a USB-C meter calibration is set: they are below the real input power.",
            "All raw numbers, every request and the ranking weights are in the Excel file next to this PDF."])
    return path


def export(run_dirs, out_base, weights=None, sections=None, formats=("pdf", "xlsx")):
    A = analyse(run_dirs, weights)
    out_base = Path(out_base)
    out_base.parent.mkdir(parents=True, exist_ok=True)
    res = {"best": max(A["runs"], key=lambda r: r["score"] or 0)["label"] if A["runs"] else None}
    if "pdf" in formats:
        res["pdf"] = str(write_pdf(A, out_base.with_suffix(".pdf"), sections))
    if "xlsx" in formats:
        res["xlsx"] = str(write_excel(A, out_base.with_suffix(".xlsx")))
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "out" / f"report_{datetime.now():%Y%m%d-%H%M}"))
    a = ap.parse_args()
    print(export(a.runs, a.out))
