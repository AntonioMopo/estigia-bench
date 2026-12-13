#!/usr/bin/env python3
"""Evaluates RAGAS as a tool (Trello: "Evaluar RAGAS como herramienta").

Compares the judge's scores (tools/eval_rag.py) with the hand grades of the review sheet
(tools/rag_report.py -> manual_review_<run>.xlsx) and, if the judge was run twice, with itself.

    python tools/ragas_agreement.py RUN_DIR --review manual_review_<run>.xlsx [--second-tag pass2]

Answers four questions, each in one table of the output (ragas_evaluation_<run>.md / .xlsx):
  1. Does it agree with a human?   Cohen's kappa (pass/fail) and Spearman rho (graded), per metric and language.
  2. Is it stable?                 the same judge twice on the same answers: Spearman rho and mean |difference|.
  3. Does it work equally in es/en? agreement split by language.
  4. What does it cost?            minutes, seconds per question, failed judge calls.

Mapping of hand grades: yes = 1, partly = 0.5, no = 0. Pass/fail threshold for RAGAS scores: 0.5
(change with --threshold). Kappa >= 0.6 is usually read as substantial agreement.
"""
import argparse
import json
import math
from pathlib import Path

GRADE = {"yes": 1.0, "partly": 0.5, "no": 0.0, "si": 1.0, "sí": 1.0}
COLS = {"faithfulness": "1. Every claim supported by the passages? (yes / partly / no)",
        "factual_correctness": "2. Agrees with the expected answer? (yes / partly / no)"}
ABST = "4. If the answer is not in the documents: says it does not know? (yes / no / n/a)"


def kappa(a, b):
    n = len(a)
    if n == 0:
        return math.nan
    po = sum(x == y for x, y in zip(a, b)) / n
    pa, pb = sum(a) / n, sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return (po - pe) / (1 - pe) if pe < 1 else math.nan


def load_judged(run: Path, tag: str = ""):
    f = run / (f"s12_judged_{tag}.jsonl" if tag else "s12_judged.jsonl")
    return {(r["qid"], r["lang"]): r for r in map(json.loads, f.read_text(encoding="utf-8").splitlines()) if r}, f


def main():
    import pandas as pd
    from scipy import stats
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--review", required=True)
    ap.add_argument("--tag", default="")
    ap.add_argument("--second-tag", default=None)
    ap.add_argument("--threshold", type=float, default=0.5)
    a = ap.parse_args()
    run = Path(a.run)
    J, jf = load_judged(run, a.tag)
    summ = json.loads((run / (f"s12_judge_summary_{a.tag}.json" if a.tag else "s12_judge_summary.json")).read_text())
    R = pd.read_excel(a.review, sheet_name="Review")
    rows = []
    for _, h in R.iterrows():
        j = J.get((h["qid"], h["lang"]))
        if not j:
            continue
        for m, col in COLS.items():
            g = GRADE.get(str(h.get(col, "")).strip().lower())
            if g is not None and isinstance(j.get(m), (int, float)):
                rows.append({"metric": m, "lang": h["lang"], "human": g, "judge": float(j[m])})
        g = str(h.get(ABST, "")).strip().lower()
        if g in ("yes", "no") and j.get("abstains_judge") is not None:
            rows.append({"metric": "abstention", "lang": h["lang"], "human": 1.0 if g == "yes" else 0.0,
                         "judge": 1.0 if j["abstains_judge"] else 0.0})
    D = pd.DataFrame(rows)
    agree = []
    if len(D):
        for (m, lang), g in list(D.groupby(["metric", "lang"])) + [((m, "all"), x) for m, x in D.groupby("metric")]:
            hb = [1 if v >= 0.75 else 0 for v in g.human]        # 'yes' passes; 'partly' and 'no' fail
            jb = [1 if v >= a.threshold else 0 for v in g.judge]
            rho = stats.spearmanr(g.human, g.judge).statistic if g.human.nunique() > 1 and g.judge.nunique() > 1 else math.nan
            agree.append({"metric": m, "language": lang, "answers": len(g), "kappa_pass_fail": round(kappa(hb, jb), 2),
                          "raw_agreement_pct": round(100 * sum(x == y for x, y in zip(hb, jb)) / len(g)),
                          "spearman_rho": round(rho, 2) if not math.isnan(rho) else None,
                          "judge_mean": round(g.judge.mean(), 2), "human_mean": round(g.human.mean(), 2)})
    A = pd.DataFrame(agree)
    stab = []
    if a.second_tag:
        J2, _ = load_judged(run, a.second_tag)
        for m in ("faithfulness", "factual_correctness"):
            pairs = [(J[k][m], J2[k][m]) for k in J if k in J2 and isinstance(J[k].get(m), (int, float))
                     and isinstance(J2[k].get(m), (int, float))]
            if len(pairs) > 2:
                x, y = zip(*pairs)
                stab.append({"metric": m, "answers": len(pairs), "spearman_rho": round(stats.spearmanr(x, y).statistic, 2),
                             "mean_abs_difference": round(sum(abs(p - q) for p, q in pairs) / len(pairs), 3),
                             "identical_pct": round(100 * sum(p == q for p, q in pairs) / len(pairs))})
    S = pd.DataFrame(stab)
    cost = pd.DataFrame([{"judge_model": summ.get("judge_model"), "questions": summ.get("n"),
                          "total_min": summ.get("total_min"), "median_s_per_question": summ.get("median_s_per_question"),
                          "failed_judge_calls": summ.get("judge_failures")}])
    out = run / "analysis"
    out.mkdir(exist_ok=True)
    with pd.ExcelWriter(out / f"ragas_evaluation_{run.name}.xlsx", engine="openpyxl") as xw:
        A.to_excel(xw, "Agreement with human", index=False)
        if len(S):
            S.to_excel(xw, "Stability", index=False)
        cost.to_excel(xw, "Cost", index=False)
        D.to_excel(xw, "Pairs", index=False)
    md = [f"# Evaluation of RAGAS as a judge · {run.name}", "",
          f"Judge: `{summ.get('judge_model')}`. Hand grades: `{Path(a.review).name}`. Pass threshold for RAGAS scores: {a.threshold}.", "",
          "## 1 + 3. Agreement with the human grades (by language)", "", A.to_markdown(index=False) if len(A) else "_No graded answers yet._", "",
          "Kappa ≥ 0.6: substantial agreement · 0.4–0.6: moderate · < 0.4: the judge cannot replace a human for this metric.", "",
          "## 2. Stability (same judge, run twice)", "", S.to_markdown(index=False) if len(S) else "_Run eval_rag.py again with --tag pass2 and pass --second-tag pass2._", "",
          "## 4. Cost", "", cost.to_markdown(index=False), ""]
    (out / f"ragas_evaluation_{run.name}.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
