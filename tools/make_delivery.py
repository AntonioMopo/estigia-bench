#!/usr/bin/env python3
"""Builds the delivery package of estigia-bench runs (for the team Drive, in English).

    python tools/make_delivery.py --runs ~/Desktop/PLUTON/runs --out "~/Desktop/PLUTON/delivery"

Package layout:
    00_README.md / .html          what is inside, conditions, key numbers, known issues
    01_Model_comparison.pdf/.xlsx comparative study of the full benchmarks (app/export_report.py)
    02_RAG_study_*.pdf            RAG study of each S12 run (tools/rag_report.py), when available
    03_dashboard.html             results dashboard with every run embedded (open it in a browser)
    runs/<date>_<model>_<kind>[_think-on]/
        bundle.json  summary.json  meta.json  card.json  report.md  [s12_rag.jsonl]  [analysis/]

Only copies and summarises: nothing is measured or changed in the runs.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

KEEP = ["bundle.json", "summary.json", "meta.json", "card.json", "s12_rag.jsonl"]


def clear_name(meta: dict, kind: str) -> str:
    day = (meta.get("started") or "")[:10] or "undated"
    model = (meta.get("model") or "model").replace(":", "-").replace("/", "-")
    think = (meta.get("plan") or {}).get("inference", {}).get("think")
    k = {"Full benchmark": "full-benchmark", "RAG": "rag", "Chat parts": "chat-parts"}.get(kind, "partial")
    t = "" if think is None else ("_think-on" if think else "_think-off")
    return f"{day}_{model}_{k}{t}"


def main():
    import history
    import summarize
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", nargs="*", help="run folder names to include (default: every complete run)")
    ap.add_argument("--title", default=f"estigia-bench v1.1 runs ({datetime.now():%b %Y})")
    a = ap.parse_args()
    src, out = Path(a.runs).expanduser(), Path(a.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    (out / "runs").mkdir(exist_ok=True)

    chosen = []
    for d in sorted(src.iterdir()):
        if not (d / "summary.json").exists() or (a.only and d.name not in a.only):
            continue
        meta = json.loads((d / "meta.json").read_text())
        if meta.get("status") not in ("complete", "with_errors") and not a.only:
            continue
        s = summarize.load_run(d)
        kind = history._kind(meta, s)
        if kind == "Partial / test" and not a.only:
            continue
        chosen.append((d, meta, s, kind))

    rows, used = [], set()
    for d, meta, s, kind in chosen:
        name = clear_name(meta, kind)
        while name in used:
            name += "b"
        used.add(name)
        dst = out / "runs" / name
        dst.mkdir(parents=True, exist_ok=True)
        for f in KEEP:
            if (d / f).exists():
                shutil.copy2(d / f, dst / f)
        if (d / "baseline_tables.md").exists():
            shutil.copy2(d / "baseline_tables.md", dst / "report.md")
        if (d / "analysis").is_dir():
            shutil.copytree(d / "analysis", dst / "analysis", dirs_exist_ok=True)
        (dst / "SOURCE.txt").write_text(f"Original run folder: {d.name}\n", encoding="utf-8")
        r = summarize.readable(s)
        rows.append({"folder": name, "orig": d.name, "kind": kind, "meta": meta, "cards": {c["key"]: c for c in r["cards"]},
                     "warnings": r["warnings"], "s": s})

    # 01 comparison (full benchmarks + RAG runs)
    import export_report
    comp = [d for d, _, _, k in chosen if k in ("Full benchmark", "Chat parts")]   # RAG runs have their own study
    if comp:
        export_report.export(comp, out / "01_Model_comparison")

    # 02 RAG studies
    import rag_report
    for d, meta, s, kind in chosen:
        if (d / "s12_rag.jsonl").exists():
            tmp = out / "_tmp_rag"
            df, m = rag_report.load(d)
            paired, retr, fit = rag_report.paired_table(df), rag_report.retrieval_table(df), rag_report.prefill_fit(df)
            tmp.mkdir(exist_ok=True)
            rag_report.write_pdf(df, m, paired, fit, retr, out / f"02_RAG_study_{clear_name(meta, kind)}.pdf", d.name)
            shutil.rmtree(tmp, ignore_errors=True)

    # 03 dashboard
    from build_dashboard import slim
    demo = [slim(json.loads((d / "bundle.json").read_text(encoding="utf-8"))) for d, *_ in chosen if (d / "bundle.json").exists()]
    html = (ROOT / "dashboard.html").read_text(encoding="utf-8")
    blob = json.dumps(demo, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = re.sub(r"/\*__DEMO__\*/.*?/\*__END__\*/", lambda m: f"/*__DEMO__*/{blob}/*__END__*/", html, count=1, flags=re.S)
    (out / "03_dashboard.html").write_text(html, encoding="utf-8")

    readme = write_readme(rows, a.title)
    (out / "00_README.md").write_text(readme, encoding="utf-8")
    try:
        subprocess.run(["pandoc", str(out / "00_README.md"), "-s", "--metadata", f"title={a.title}", "-o",
                        str(out / "00_README.html")], check=True, capture_output=True)
    except Exception:  # noqa: BLE001
        pass
    print(json.dumps({"out": str(out), "runs": [r["folder"] for r in rows]}, indent=1))


def v(row, key):
    c = row["cards"].get(key)
    if not c or c.get("value") is None:
        return "—"
    return f"{c['value']} {c.get('unit', '')}".strip()


def write_readme(rows, title):
    full = [r for r in rows if r["kind"] == "Full benchmark"]
    rag = [r for r in rows if r["kind"] == "RAG"]
    other = [r for r in rows if r["kind"] not in ("Full benchmark", "RAG")]
    L = [f"# {title}", "",
         "Measurements of the language models candidates for the Estigia payload, made with **estigia-bench v1.1** "
         "(method v1.0 plus the RAG suite S12) on the flight-like board: **Raspberry Pi CM5, 16 GB, 3 CPU threads, Ollama**.",
         "", "## What is in this folder", "",
         "| File | What it is |", "|---|---|",
         "| `00_README` | This page. |",
         "| `01_Model_comparison.pdf` / `.xlsx` | Comparative study of the models (full benchmarks and chat-only runs): ranking, "
         "writing speed with confidence intervals and tests, latency model, heat, satellite passes, several users, energy, Pareto "
         "front. The Excel file has every number. |",
         "| `02_RAG_study_*.pdf` | Cost and quality of the retrieval of each RAG run: extra wait for the first word, answer length, "
         "evidence found by language. |",
         "| `03_dashboard.html` | The results dashboard with all these runs already loaded. Open it in a browser. |",
         "| `runs/<date>_<model>_<kind>/` | One folder per run: `bundle.json` (loads in the dashboard), `summary.json`, "
         "`meta.json` (full configuration), `card.json`, `report.md` (tables), and for RAG runs `s12_rag.jsonl` "
         "(every question, retrieved passages and both answers). |", "",
         "## Conditions", "",
         "- Board without fan or heatsink, next to a window at home; room temperature recorded in each run (`ambient_temp_c`).",
         "- Same method for every model: same questions (bank v1, 96 questions; RAG bank v1), answer cap 300 tokens, "
         "temperature 0, 3 threads, cold cache on the first question of a pass.",
         "- Qwen 3.5 models were measured with thinking **off** (`--think off`) and, for the chat suites, also with thinking **on**.",
         ""]
    if full:
        L += ["## Full benchmarks · key numbers", "",
              "| Run | Writing (tok/s) | Reading (tok/s) | Cold load | Pass, real use | Pass, educational | Max temp | Energy / pass |",
              "|---|---|---|---|---|---|---|---|"]
        for r in full:
            L.append(f"| `{r['folder']}` | {v(r, 'speed')} | {v(r, 'prefill')} | {v(r, 'load')} | {v(r, 'pass_uso_real')} | "
                     f"{v(r, 'pass_educativo')} | {v(r, 'heat')} | {v(r, 'energy')} |")
        L.append("")
    if rag:
        L += ["## RAG runs · key numbers", "", "| Run | Evidence found | Extra prompt tokens | Extra wait for the first word |", "|---|---|---|---|"]
        for r in rag:
            a = (r["s"].get("s12") or {}).get("all", {})
            L.append(f"| `{r['folder']}` | {a.get('hit_at_k_pct', 0):.0f} % | {a.get('extra_prompt_tokens') or 0:.0f} | "
                     f"{a.get('extra_ttft_s') or 0:.1f} s |")
        L.append("")
    if other:
        L += ["## Other runs", ""] + [f"- `{r['folder']}` ({r['kind']})" for r in other] + [""]
    L += ["## Known issues and how to read them", "",
          "- **Energy is below the real input power.** The board's PMIC only sees its own rails; a USB-C meter calibration "
          "(`power.calib_a/b` in `config.yaml`) is pending. Compare energy between runs, not against the power budget.",
          "- **No fan, no heatsink.** Flight will use passive heatsinks; the thermal results here are a pessimistic bound for "
          "speed and an upper bound for temperature.", ""]
    flagged = {}
    for r in rows:
        for w in r["warnings"]:
            m = re.match(r"(\d+) requests flagged «(.+)»", w)
            if m:
                flagged.setdefault(m.group(2), []).append(f"{r['folder']}: {m.group(1)}")
    if flagged:
        L += ["**Flags raised by the bench** (per run; flagged requests are kept, errors are excluded from statistics):", ""]
        L += [f"- `{k}` · " + "; ".join(x) for k, x in flagged.items()] + [""]
    L += ["## How to reproduce", "",
          "```bash", "python bench.py run --model <model> --ambient-c <room °C> --stage v1.0-baseline --note \"<conditions>\"",
          "python bench.py run --plan config_rag.yaml --model gemma3:1b --ambient-c <room °C> --stage rag-v0",
          "```", "", "Repository: `estigia-bench`, branch `v1.1`. Questions: `prompts/banco_v1.json`, `prompts/banco_rag_v1.csv`.",
          "", f"_Generated {datetime.now():%d %b %Y %H:%M} by tools/make_delivery.py._", ""]
    return "\n".join(L)


if __name__ == "__main__":
    main()
