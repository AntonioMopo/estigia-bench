#!/usr/bin/env python3
"""S12 (RAG) study of one run: latency added by the RAG, retrieval quality and a manual-review sheet.

Runs on the Mac (never on the CM5). Reads only files of the run folder.

    python tools/rag_report.py runs/<id> [--out DIR] [--sample 40]

Outputs (English, for the Drive):
  rag_study_<run>.pdf        charts + plain-language reading
  rag_study_<run>.xlsx       every number behind the PDF (paired requests, tests, retrieval)
  manual_review_<run>.xlsx   sheet to grade answers by hand (validates RAGAS / the judge later)

Statistics
  * Paired design: every question is asked with and without RAG, so differences are computed per
    question (with - without) and summarised by the median with a bootstrap 95 % CI.
  * Wilcoxon signed-rank test on the paired differences (no normality assumption).
  * Reading cost of the extra context: OLS of TTFT on prompt tokens over all requests
    (slope = seconds per prompt token, i.e. 1 / prefill speed).
"""
import argparse
import json
import math
import re
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
RNG = np.random.default_rng(42)
ABSTAIN = re.compile(r"(no (lo )?s[eé]|no tengo (esa )?informaci|no (aparece|se menciona|est[aá] en)|"
                     r"not (mentioned|available|provided|in the (context|document))|i (do not|don't) know|"
                     r"no information|cannot (find|determine))", re.I)


def boot_median(x, n=2000):
    x = np.asarray([v for v in x if v is not None and not math.isnan(v)], float)
    if len(x) < 3:
        return (float(np.median(x)) if len(x) else math.nan, math.nan, math.nan)
    bs = np.median(RNG.choice(x, (n, len(x))), axis=1)
    return float(np.median(x)), float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))


def load(run: Path):
    import pandas as pd
    s12 = [json.loads(l) for l in (run / "s12_rag.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    req = {}
    for l in (run / "results.jsonl").read_text(encoding="utf-8").splitlines():
        if l.strip():
            r = json.loads(l)
            req[r.get("id")] = r
    rows = []
    for r in s12:
        a, b = req.get(r.get("rag_req"), {}), req.get(r.get("no_rag_req"), {})
        neg = str(r["qid"]).startswith("NEG") or r.get("tipo") in ("negativa", "negative")
        rows.append({
            "qid": r["qid"], "lang": r["lang"], "type": r.get("tipo"), "document": r.get("documento"), "negative": neg,
            "idx_doc": r.get("index") or r.get("documento"),
            "hit": r.get("hit"), "rank": r.get("rank"), "rr": r.get("rr"), "evidence_recall": r.get("evidence_recall"),
            "retrieval_ms": 1000 * (r.get("t_retrieval_s") or math.nan),
            "p_rag": a.get("p_actual", r.get("p_rag")), "p_no": b.get("p_actual", r.get("p_no_rag")),
            "n_rag": a.get("n_actual"), "n_no": b.get("n_actual"),
            "ttft_rag": r.get("ttft_rag_s"), "ttft_no": r.get("ttft_no_rag_s"),
            "e2e_rag": r.get("e2e_rag_s"), "e2e_no": r.get("e2e_no_rag_s"),
            "pp_rag": a.get("pp_tps_backend"), "tg_rag": a.get("tg_tps_backend") or a.get("tg_tps_client"),
            "tg_no": b.get("tg_tps_backend") or b.get("tg_tps_client"),
            "temp_rag": a.get("temp_start_c"), "temp_no": b.get("temp_start_c"),
            "abstains_rag": bool(ABSTAIN.search(r.get("answer_rag") or "")),
            "abstains_no": bool(ABSTAIN.search(r.get("answer_no_rag") or "")),
            "question": r.get("question"), "expected": r.get("expected"), "evidence": r.get("evidence"),
            "answer_rag": r.get("answer_rag"), "answer_no_rag": r.get("answer_no_rag"),
            "context": "\n\n---\n\n".join(f"[{c.get('source', '')}] {c.get('text', '')}" for c in r.get("chunks", [])),
        })
    df = pd.DataFrame(rows)
    for c in ("p_rag", "p_no", "n_rag", "n_no", "ttft_rag", "ttft_no", "e2e_rag", "e2e_no", "pp_rag", "tg_rag", "tg_no",
              "temp_rag", "temp_no"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["d_prompt"] = df.p_rag - df.p_no
    df["d_ttft"] = df.ttft_rag - df.ttft_no
    df["d_e2e"] = df.e2e_rag - df.e2e_no
    df["d_out"] = df.n_rag - df.n_no
    meta = json.loads((run / "meta.json").read_text()) if (run / "meta.json").exists() else {}
    return df, meta


def paired_table(df):
    from scipy import stats
    import pandas as pd
    out = []
    groups = [("All", df)] + [(f"Language {l}", g) for l, g in df.groupby("lang")]
    metrics = [("Prompt tokens", "p_rag", "p_no", "d_prompt"), ("Time to first word (s)", "ttft_rag", "ttft_no", "d_ttft"),
               ("Full answer (s)", "e2e_rag", "e2e_no", "d_e2e"), ("Answer tokens", "n_rag", "n_no", "d_out")]
    for gname, g in groups:
        for mname, a, b, d in metrics:
            x = g[[a, b, d]].dropna()
            if len(x) < 3:
                continue
            med, lo, hi = boot_median(x[d])
            try:
                p = stats.wilcoxon(x[a], x[b]).pvalue
            except ValueError:
                p = math.nan
            out.append({"group": gname, "metric": mname, "n_pairs": len(x), "median_with_rag": x[a].median(),
                        "median_without_rag": x[b].median(), "median_difference": med, "ci95_low": lo, "ci95_high": hi,
                        "wilcoxon_p": p})
    return pd.DataFrame(out)


def prefill_fit(df):
    x = np.r_[df.p_rag.to_numpy(float), df.p_no.to_numpy(float)]
    y = np.r_[df.ttft_rag.to_numpy(float), df.ttft_no.to_numpy(float)]
    ok = ~(np.isnan(x) | np.isnan(y))
    x, y = x[ok], y[ok]
    if len(x) < 6:
        return None
    A = np.c_[np.ones_like(x), x]
    beta, *_ = np.linalg.lstsq(A, y, rcond=None)
    pred = A @ beta
    r2 = 1 - ((y - pred) ** 2).sum() / ((y - y.mean()) ** 2).sum()
    bs = []
    for _ in range(1000):
        i = RNG.integers(0, len(x), len(x))
        bs.append(np.linalg.lstsq(A[i], y[i], rcond=None)[0][1])
    return {"intercept_s": beta[0], "s_per_token": beta[1], "tok_per_s": 1 / beta[1] if beta[1] > 0 else math.nan,
            "slope_ci": np.percentile(bs, [2.5, 97.5]), "r2": r2, "x": x, "y": y}


def retrieval_table(df):
    import pandas as pd
    pos = df[~df.negative]
    rows = []
    for name, g in [("All", pos)] + [(f"Language {l}", x) for l, x in pos.groupby("lang")] + \
                   [(f"Type {t}", x) for t, x in pos.groupby("type")] + [(f"Doc {d}", x) for d, x in pos.groupby("document")]:
        rows.append({"group": name, "questions": len(g), "evidence_found_pct": 100 * g.hit.fillna(False).astype(bool).mean(),
                     "mrr": g.rr.fillna(0).mean(), "evidence_recall": g.evidence_recall.fillna(0).mean(),
                     "search_ms_median": g.retrieval_ms.median()})
    return pd.DataFrame(rows)


def write_pdf(df, meta, paired, fit, retr, path, run_name):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import textwrap
    from matplotlib.backends.backend_pdf import PdfPages
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
    O, B = "#E07A1F", "#2F5BEA"

    def page(title, paras, draw=None, notes=None):
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.text(.08, .95, title, fontsize=16, weight="bold")
        y = .915
        for p in paras:
            ls = textwrap.wrap(p, 98)
            fig.text(.08, y, "\n".join(ls), fontsize=9.6, va="top", linespacing=1.5, color="#344054")
            y -= .0185 * len(ls) + .014
        if draw:
            ax = fig.add_axes([.12, y - .45, .8, .40])
            draw(fig, ax)
            y -= .52
        for n in notes or []:
            ls = textwrap.wrap("• " + n, 104)
            fig.text(.08, y, "\n".join(ls), fontsize=9, va="top", linespacing=1.45)
            y -= .0172 * len(ls) + .007
        return fig

    def val(group, metric, col):
        r = paired[(paired.group == group) & (paired.metric == metric)]
        return float(r[col].iloc[0]) if len(r) else math.nan

    with PdfPages(path) as pdf:
        dP, dT, dE = (val("All", m, "median_difference") for m in ("Prompt tokens", "Time to first word (s)", "Full answer (s)"))
        dTlo, dThi = val("All", "Time to first word (s)", "ci95_low"), val("All", "Time to first word (s)", "ci95_high")
        dElo, dEhi = val("All", "Full answer (s)", "ci95_low"), val("All", "Full answer (s)", "ci95_high")
        found = retr[retr.group == "All"].evidence_found_pct.iloc[0] if len(retr) else math.nan
        intro = [
            f"Run {run_name} · model {meta.get('model', '?')} · {meta.get('started', '')[:16].replace('T', ' ')} · room "
            f"{meta.get('ambient_temp_c', '?')} °C · {meta.get('note', '')}.",
            f"Every question of the RAG bank ({df.qid.nunique()} questions, {', '.join(sorted(df.lang.unique()))}) was asked twice "
            "to the same model: once with the passages found by the RAG pasted before the question, once without. Comparing the two "
            "answers of the same question (paired design) isolates the cost of the RAG from everything else.",
            f"Headline. The RAG adds a median of {dP:.0f} tokens to the prompt. The model has to read them before writing, so the first "
            f"word arrives {dT:+.1f} s later (95 % CI {dTlo:+.1f} to {dThi:+.1f} s). The full answer changes by {dE:+.1f} s "
            f"(95 % CI {dElo:+.1f} to {dEhi:+.1f} s): with context the model tends to write shorter answers, which partly pays "
            f"back the reading time. The search itself is negligible (median {df.retrieval_ms.median():.0f} ms). "
            f"The search found the expected evidence for {found:.0f} % of the answerable questions.",
        ]
        if fit:
            intro.append(f"Reading speed of the board in this run: {fit['tok_per_s']:.0f} prompt tokens per second "
                         f"(OLS of time-to-first-word on prompt tokens, R² = {fit['r2']:.2f}); each extra token of context costs "
                         f"{1000 * fit['s_per_token']:.0f} ms before the first word.")
        pdf.savefig(page("RAG study · latency and retrieval", intro))
        plt.close("all")

        def ttft(fig, ax):
            x = df.dropna(subset=["ttft_rag", "ttft_no"])
            for _, r in x.iterrows():
                ax.plot([0, 1], [r.ttft_no, r.ttft_rag], color="#98A2B3", lw=.8, alpha=.6)
            ax.scatter(np.zeros(len(x)), x.ttft_no, color=B, zorder=3, s=18, label="without RAG")
            ax.scatter(np.ones(len(x)), x.ttft_rag, color=O, zorder=3, s=18, label="with RAG")
            ax.set_xticks([0, 1]); ax.set_xticklabels(["without RAG", "with RAG"]); ax.set_xlim(-.4, 1.4)
            ax.set_ylabel("seconds to the first word"); ax.legend(loc="upper left")
        pdf.savefig(page("Waiting for the first word", [
            "Each grey line joins the two answers of the same question. Lines going up mean the RAG made the user wait longer "
            "before seeing anything. The extra wait comes from reading the pasted passages (prefill), not from the search."],
            ttft, [f"{g}: median {val(g, 'Time to first word (s)', 'median_without_rag'):.1f} s without RAG → "
                   f"{val(g, 'Time to first word (s)', 'median_with_rag'):.1f} s with RAG (Wilcoxon p = "
                   f"{val(g, 'Time to first word (s)', 'wilcoxon_p'):.2g})" for g in paired.group.unique()]))
        plt.close("all")

        if fit:
            def pf(fig, ax):
                ax.scatter(fit["x"], fit["y"], s=14, color=O, alpha=.6)
                xs = np.linspace(0, fit["x"].max() * 1.05, 50)
                ax.plot(xs, fit["intercept_s"] + fit["s_per_token"] * xs, color="k", lw=1.5)
                ax.set_xlabel("prompt tokens"); ax.set_ylabel("seconds to the first word")
            lo, hi = fit["slope_ci"]
            pdf.savefig(page("Why: reading cost of each token", [
                "All requests of the run (with and without RAG). The line is an ordinary least squares fit: its slope is the time "
                "the board needs to read one prompt token. Multiplying it by the extra tokens of the RAG predicts the extra wait."],
                pf, [f"{1000 * fit['s_per_token']:.1f} ms per prompt token (95 % CI {1000 * lo:.1f}–{1000 * hi:.1f}), "
                     f"{fit['tok_per_s']:.0f} tok/s, R² = {fit['r2']:.2f}",
                     f"Predicted extra wait for the median extra context ({dP:.0f} tokens): {dP * fit['s_per_token']:.1f} s; "
                     f"measured: {dT:.1f} s"]))
            plt.close("all")

        def out(fig, ax):
            x = df.dropna(subset=["n_rag", "n_no"])
            ax.scatter(x.n_no, x.n_rag, s=18, color=O, alpha=.7)
            m = max(x.n_no.max(), x.n_rag.max()) * 1.05
            ax.plot([0, m], [0, m], ls="--", color="#98A2B3"); ax.set_xlim(0, m); ax.set_ylim(0, m)
            ax.set_xlabel("answer tokens without RAG"); ax.set_ylabel("answer tokens with RAG")
        pdf.savefig(page("Answer length with and without context", [
            "Points under the dashed line are questions where the answer was shorter with RAG. Shorter answers save writing time "
            "and energy, which is why the total time grows less than the waiting time."], out,
            [f"Median change in answer length: {val('All', 'Answer tokens', 'median_difference'):+.0f} tokens"]))
        plt.close("all")

        def rt(fig, ax):
            g = retr[retr.group.str.startswith(("Language", "Type"))]
            ax.barh(g.group, g.evidence_found_pct, color=[B if s.startswith("Language") else O for s in g.group])
            for i, v in enumerate(g.evidence_found_pct):
                ax.text(v + 1, i, f"{v:.0f} %", va="center", fontsize=9)
            ax.set_xlim(0, 105); ax.set_xlabel("% answerable questions with the evidence in the retrieved passages")
        neg = df[df.negative]
        pdf.savefig(page("Does the search find the right passage?", [
            "A question counts as found when the expected evidence quote appears (fuzzy match ≥ 0.8) in the passages given to the "
            "model. The documents are in English, so English questions match better than Spanish ones."], rt,
            [f"{r.group}: {r.evidence_found_pct:.0f} % found, MRR {r.mrr:.2f}, {r.questions} questions" for r in retr.itertuples()]
            + ([f"Questions without an answer in the documents ({len(neg)}): the model says it does not know in "
                f"{100 * neg.abstains_rag.mean():.0f} % with RAG vs {100 * neg.abstains_no.mean():.0f} % without "
                "(keyword rule; the judge will confirm)."] if len(neg) else [])))
        plt.close("all")

        pdf.savefig(page("Method notes", [
            "Requests are sequential on the CM5 (3 threads), with the same model, answer limit and temperature as the main bench. "
            "With and without RAG run back to back for each question, so board temperature affects both answers of a pair almost "
            "equally.",
            "Medians with bootstrap 95 % confidence intervals (2,000 resamples of the questions); Wilcoxon signed-rank tests on the "
            "paired values. 'Found' uses the verbatim evidence quotes of the bank (prompts/banco_rag_v1.csv).",
            "Answer quality (faithfulness to the context, correctness) is NOT measured here: it needs the judge (RAGAS). The manual "
            "review sheet delivered with this study is the ground truth that will validate the judge."]))
        plt.close("all")


def write_review(df, path, n=40):
    """Stratified sample (language × type), graded by hand with drop-down menus."""
    import pandas as pd
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    parts = []
    for _, g in df.groupby(["lang", "negative"]):
        parts.append(g.sample(min(len(g), max(1, round(n * len(g) / len(df)))), random_state=42))
    s = pd.concat(parts).sort_values(["lang", "qid"]).head(n)
    cols = ["qid", "lang", "type", "question", "expected", "context", "answer_rag"]
    sheet = s[cols].rename(columns={"answer_rag": "answer (with RAG)", "context": "passages given to the model"})
    grade = ["1. Every claim supported by the passages? (yes / partly / no)",
             "2. Agrees with the expected answer? (yes / partly / no)",
             "3. Answered in the language of the question? (yes / no)",
             "4. If the answer is not in the documents: says it does not know? (yes / no / n/a)",
             "Comments"]
    for g in grade:
        sheet[g] = ""
    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        pd.DataFrame({"How to grade": [
            "Read the passages, then the answer. Fill the four columns with the drop-down menus.",
            "1 = faithfulness: 'partly' if at least one claim is not in the passages.",
            "2 = correctness against the expected answer of the bank (the passages may be wrong; grade the answer).",
            "4 = only for questions whose answer is not in the documents; otherwise n/a.",
            "Do not look at other graders' sheets: the goal is to measure agreement (Cohen's kappa) with the judge.",
            f"{len(sheet)} answers, stratified by language and question type, fixed seed (42)."]}).to_excel(xw, "Instructions", index=False)
        sheet.to_excel(xw, "Review", index=False)
        ws = xw.book["Review"]
        widths = [8, 6, 11, 40, 32, 70, 55, 18, 18, 18, 18, 30]
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[ws.cell(1, i).column_letter].width = w
        for row in ws.iter_rows(min_row=2):
            for c in row:
                c.alignment = Alignment(wrap_text=True, vertical="top")
            ws.row_dimensions[row[0].row].height = 160
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="0D1B33")
            c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.row_dimensions[1].height = 48
        ws.freeze_panes = "D2"
        last = len(sheet) + 1
        for col, opts in [("H", "yes,partly,no"), ("I", "yes,partly,no"), ("J", "yes,no"), ("K", "yes,no,n/a")]:
            dv = DataValidation(type="list", formula1=f'"{opts}"', allow_blank=True)
            ws.add_data_validation(dv); dv.add(f"{col}2:{col}{last}")
        xw.book["Instructions"].column_dimensions["A"].width = 110
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--out", default=None)
    ap.add_argument("--sample", type=int, default=40)
    a = ap.parse_args()
    run = Path(a.run)
    out = Path(a.out) if a.out else run / "analysis"
    out.mkdir(parents=True, exist_ok=True)
    df, meta = load(run)
    paired, retr, fit = paired_table(df), retrieval_table(df), prefill_fit(df)
    import pandas as pd
    name = run.name
    with pd.ExcelWriter(out / f"rag_study_{name}.xlsx", engine="openpyxl") as xw:
        paired.to_excel(xw, "Latency (paired)", index=False)
        retr.to_excel(xw, "Retrieval", index=False)
        if fit:
            pd.DataFrame([{k: v for k, v in fit.items() if k not in ("x", "y", "slope_ci")}]).to_excel(xw, "Reading cost (OLS)", index=False)
        df.drop(columns=["context", "answer_rag", "answer_no_rag"]).to_excel(xw, "Per question", index=False)
    write_pdf(df, meta, paired, fit, retr, out / f"rag_study_{name}.pdf", name)
    write_review(df, out / f"manual_review_{name}.xlsx", a.sample)
    print(json.dumps({"out": str(out), "pairs": int(df.d_ttft.notna().sum())}, indent=1))
    print(paired.round(2).to_string())


if __name__ == "__main__":
    main()
