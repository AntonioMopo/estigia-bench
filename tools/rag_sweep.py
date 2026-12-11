#!/usr/bin/env python3
"""Light-RAG sweep (D30): which RAG configuration puts the fewest tokens in the prompt
without losing the evidence. Retrieval only (no answers generated), so it takes minutes.

For every variant (chunk size, k, sentence trimming) and every question of the RAG bank,
in Spanish and English, it records:
  - whether the context contains the evidence quote (hit@k, MRR, evidence recall),
  - how long the prompt is (characters and estimated tokens) and the search time,
  - the similarity of the best chunk, also for the 24 chat questions of bank v1.0, to see
    whether a threshold can skip the RAG on chat ("RAG only when needed").

    sudo HF_HOME=$HOME/.cache/huggingface ~/rag-venv/bin/python tools/rag_sweep.py \\
         --out runs/rag-sweep-<date> --model gemma3:1b

Tokens: characters / ratio, with the ratio measured at the start on 4 real prompts through
Ollama (prompt_eval_count with a unique prefix, so the prefix cache does not hide tokens).
Output folder: rows.jsonl (one line per question, language and variant), summary.csv,
router.csv, meta.json. The R report reads them.
"""
import argparse
import csv
import json
import statistics as st
import sys
import time
import uuid
from pathlib import Path

import requests
import yaml

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import rag_eval                                    # noqa: E402
from rag_adapter_amany import AmanyRAG              # noqa: E402

VARIANTS = {   # name: (chunk_size, k, trim_chars)
    "V0_800_k3": (800, 3, None),     # Amany's RAG as it is
    "V1_800_k2": (800, 2, None),
    "V2_400_k3": (400, 3, None),
    "V3_400_k2": (400, 2, None),
    "V4_400_k3_trim600": (400, 3, 600),
    "V5_800_k3_trim600": (800, 3, 600),
}
THRESHOLDS = [0.78, 0.80, 0.82, 0.84, 0.86, 0.88]


def calibrate(url, model, prompts):
    """Characters per token of this model on real RAG prompts."""
    ratios = []
    for p in prompts:
        nonce = f"[{uuid.uuid4().hex[:8]}] "
        r = requests.post(f"{url}/api/generate", json={"model": model, "prompt": nonce + p, "stream": False,
                                                       "options": {"num_predict": 1, "temperature": 0}},
                          timeout=600)
        r.raise_for_status()
        lines = [l for l in r.text.splitlines() if l.strip()]
        n = json.loads(lines[-1]).get("prompt_eval_count")   # last line, even if it streamed
        if n:
            ratios.append(len(nonce + p) / n)
            print(f"  calibration: {len(p)} chars -> {n} tokens ({ratios[-1]:.2f} chars/token)")
    return st.median(ratios) if ratios else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", default=str(HERE / "config_rag.yaml"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="gemma3:1b", help="Ollama model used to count tokens")
    ap.add_argument("--url", default="http://127.0.0.1:11434")
    ap.add_argument("--variants", help="comma-separated subset, e.g. V0_800_k3,V3_400_k2")
    ap.add_argument("--chars-per-token", type=float, help="skip the calibration and use this ratio")
    a = ap.parse_args()

    cfg = yaml.safe_load(open(a.plan, encoding="utf-8"))["s12"]
    bank = rag_eval.load_rag_bank(HERE / cfg["bank_file"])
    chat = [q for q in json.load(open(HERE / "prompts/banco_v1.json", encoding="utf-8"))["preguntas"]
            if q["tema"] == "Charla con Estigia"]
    docs = {name: str(HERE / p) for name, p in cfg["documents"].items()}
    main_doc = next(iter(docs))
    names = a.variants.split(",") if a.variants else list(VARIANTS)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    opts = dict(cfg.get("retriever_options", {}))

    for size in sorted({VARIANTS[n][0] for n in names}, reverse=True):
        rag = AmanyRAG(**{**opts, "chunk_size": size})
        for doc, path in docs.items():
            t = time.perf_counter()
            rag.index([path])
            print(f"index {doc} chunk {size}: {rag.n_chunks} chunks in {time.perf_counter() - t:.0f} s")
            qs = [q for q in bank if q["documento"] == doc or q["id"].startswith("NEG")]
            extra = [{"id": f"CHAT-{c['id']}", "pregunta_es": c["question_es"], "pregunta_en": c["question_en"],
                      "tipo": "charla", "cita_evidencia": ""} for c in chat] if doc == main_doc else []
            for n in [n for n in names if VARIANTS[n][0] == size]:
                _, k, trim = VARIANTS[n]
                rag.trim_chars = trim
                for q in qs + extra:
                    for lang in ("es", "en"):
                        question = q.get(f"pregunta_{lang}")
                        t = time.perf_counter()
                        ch = rag.search(question, k)
                        dt = time.perf_counter() - t
                        m = rag_eval.retrieval_metrics(q.get("cita_evidencia", ""), ch)
                        prompt = rag.build_prompt(question, ch)
                        rows.append({"variant": n, "chunk": size, "k": k, "trim": trim, "doc": doc,
                                     "qid": q["id"], "tipo": q.get("tipo"), "lang": lang,
                                     "search_ms": round(dt * 1000, 1), "prompt_chars": len(prompt),
                                     "context_chars": sum(len(c["text"]) for c in ch),
                                     "top_score": ch[0]["score"] if ch else None, **m})
                print(f"  {n}: done")

    # chars -> tokens, measured with the real model on real prompts
    ratio = a.chars_per_token
    if not ratio:
        sample = [r for r in rows if r["variant"] == names[0] and r.get("has_evidence")][:4]
        rag = AmanyRAG(**{**opts, "chunk_size": VARIANTS[names[0]][0]})
        rag.index([docs[main_doc]])
        prompts = [rag.build_prompt(next(q[f"pregunta_{r['lang']}"] for q in bank if q["id"] == r["qid"]),
                                    rag.search(next(q[f"pregunta_{r['lang']}"] for q in bank if q["id"] == r["qid"]),
                                               VARIANTS[names[0]][1]))
                   for r in sample]
        try:
            ratio = calibrate(a.url, a.model, prompts)
        except Exception as e:  # noqa: BLE001
            print(f"calibration failed ({e!r}); using 3.5 chars/token")
        ratio = ratio or 3.5
    for r in rows:
        r["prompt_tokens_est"] = round(r["prompt_chars"] / ratio)

    with open(out / "rows.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)

    summ = []
    for n in names:
        for lang in ("es", "en", "all"):
            rs = [r for r in rows if r["variant"] == n and (lang == "all" or r["lang"] == lang)]
            ev = [r for r in rs if r.get("has_evidence")]
            summ.append({"variant": n, "lang": lang, "chunk": VARIANTS[n][0], "k": VARIANTS[n][1],
                         "trim": VARIANTS[n][2] or "", "n_evidence": len(ev),
                         "hit_pct": round(100 * sum(r["hit"] for r in ev) / len(ev), 1),
                         "mrr": round(st.mean(r["rr"] for r in ev), 3),
                         "evidence_recall": round(st.mean(r["evidence_recall"] for r in ev), 3),
                         "prompt_tokens_median": st.median(r["prompt_tokens_est"] for r in ev),
                         "prompt_tokens_p95": sorted(r["prompt_tokens_est"] for r in ev)[int(0.95 * (len(ev) - 1))],
                         "search_ms_median": st.median(r["search_ms"] for r in rs)})
    with open(out / "summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(summ[0]))
        w.writeheader()
        w.writerows(summ)

    rout = []
    for n in names:
        rs = [r for r in rows if r["variant"] == n and r["doc"] == main_doc]
        chat_s = [r["top_score"] for r in rs if r["tipo"] == "charla"]
        tech = [r for r in rs if r.get("has_evidence")]
        for t in THRESHOLDS:
            rout.append({"variant": n, "threshold": t,
                         "chat_skipped_pct": round(100 * sum(s < t for s in chat_s) / len(chat_s), 1),
                         "technical_skipped_pct": round(100 * sum(r["top_score"] < t for r in tech) / len(tech), 1),
                         "hits_lost_pct": round(100 * sum(r["hit"] and r["top_score"] < t for r in tech) / len(tech), 1)})
    with open(out / "router.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rout[0]))
        w.writeheader()
        w.writerows(rout)
    json.dump({"variants": {n: VARIANTS[n] for n in names}, "chars_per_token": ratio, "model": a.model,
               "bank": cfg["bank_file"], "documents": cfg["documents"], "thresholds": THRESHOLDS},
              open(out / "meta.json", "w"), indent=2)

    print(f"\nchars/token {ratio:.2f}\n")
    print(f"{'variant':22} {'lang':4} {'hit%':>5} {'MRR':>5} {'tokens':>6} {'p95':>5} {'ms':>5}")
    for s in summ:
        print(f"{s['variant']:22} {s['lang']:4} {s['hit_pct']:5.0f} {s['mrr']:5.2f} {s['prompt_tokens_median']:6.0f} "
              f"{s['prompt_tokens_p95']:5.0f} {s['search_ms_median']:5.0f}")
    print(f"\nfiles in {out}")


if __name__ == "__main__":
    main()
