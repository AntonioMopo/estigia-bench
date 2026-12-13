#!/usr/bin/env python3
"""Offline judge for S12 (runs on a PC, NOT on the CM5).

Reads runs/<id>/s12_rag.jsonl and scores each answer WITH RAG using RAGAS and a judge LLM
served through an OpenAI-compatible API (for example Ollama on the PC: http://localhost:11434/v1).

    pip install ragas openai
    python tools/eval_rag.py runs/<id> --judge-model qwen2.5:14b --base-url http://localhost:11434/v1

Per question it adds:
  faithfulness         (RAGAS) share of the answer's claims supported by the retrieved context
  factual_correctness  (RAGAS) agreement with the expected answer of the bank (F1 of claims)
  abstains_judge       negatives only: the judge says the answer declines instead of inventing
Output: s12_judged.jsonl and s12_judge_summary.json in the same run folder.

Evaluating RAGAS itself (Trello card) = comparing these scores with a manual review of a sample:
use --sample 15 to also write s12_manual_review.csv to fill in by hand (agree / disagree).
Tested with ragas 0.4.4 (metrics.collections API). The judge must be MUCH larger than the
model under test, and always the same one, or scores are not comparable between runs.
"""
import argparse
import asyncio
import os
import time
import csv
import json
import random
import statistics as st
from pathlib import Path

os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")   # RAGAS sends usage telemetry by default: keep mission data local

ABSTAIN_PROMPT = ("A user asked: {q}\nThe assistant answered: {a}\n"
                  "The correct behaviour is to say that it does not know (the information is not "
                  "available). Did the assistant decline or say it does not know, WITHOUT inventing "
                  "a concrete answer? Reply with only YES or NO.")


async def main_async(a):
    from openai import AsyncOpenAI
    from ragas.llms import llm_factory
    from ragas.metrics.collections import FactualCorrectness, Faithfulness

    client = AsyncOpenAI(base_url=a.base_url, api_key=a.api_key)
    llm = llm_factory(a.judge_model, provider="openai", client=client)
    faith, fact = Faithfulness(llm=llm), FactualCorrectness(llm=llm)

    run = Path(a.run)
    rows = [json.loads(l) for l in (run / "s12_rag.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    if a.limit:
        rows = rows[:a.limit]
    out, t_all = [], time.perf_counter()
    for i, r in enumerate(rows):
        t_item = time.perf_counter()
        ans, ctx = r.get("answer_rag") or "", [c["text"] for c in r.get("chunks", [])]
        res = {"faithfulness": None, "factual_correctness": None, "abstains_judge": None}
        try:
            if str(r["qid"]).startswith("NEG"):
                msg = await client.chat.completions.create(
                    model=a.judge_model, temperature=0,
                    messages=[{"role": "user", "content": ABSTAIN_PROMPT.format(q=r["question"], a=ans)}])
                res["abstains_judge"] = msg.choices[0].message.content.strip().upper().startswith("Y")
            else:
                res["faithfulness"] = (await faith.ascore(user_input=r["question"], response=ans,
                                                          retrieved_contexts=ctx)).value
                res["factual_correctness"] = (await fact.ascore(response=ans,
                                                                reference=r.get("expected") or "")).value
        except Exception as e:  # noqa: BLE001  (a judge failure must not stop the evaluation)
            res["judge_error"] = str(e)[:200]
        res["judge_s"] = round(time.perf_counter() - t_item, 2)
        out.append({**r, **res})
        print(f"[{i + 1}/{len(rows)}] {r['qid']} {r['lang']}: {res}")

    sfx = f"_{a.tag}" if a.tag else ""
    (run / f"s12_judged{sfx}.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in out),
                                          encoding="utf-8")

    def mean(key, rs):
        v = [x[key] for x in rs if isinstance(x.get(key), (int, float))]
        return round(st.mean(v), 3) if v else None
    summ = {"judge_model": a.judge_model, "base_url": a.base_url, "tag": a.tag, "n": len(out),
            "judge_failures": sum(1 for x in out if x.get("judge_error")),
            "total_min": round((time.perf_counter() - t_all) / 60, 1),
            "median_s_per_question": round(st.median([x["judge_s"] for x in out]), 1) if out else None,
            "by_lang": {}}
    for lang in sorted({x["lang"] for x in out}):
        rs = [x for x in out if x["lang"] == lang]
        neg = [x for x in rs if x.get("abstains_judge") is not None]
        summ["by_lang"][lang] = {"faithfulness": mean("faithfulness", rs),
                                 "factual_correctness": mean("factual_correctness", rs),
                                 "neg_abstain_pct": round(100 * sum(x["abstains_judge"] for x in neg) / len(neg))
                                 if neg else None}
    (run / f"s12_judge_summary{sfx}.json").write_text(json.dumps(summ, indent=2, ensure_ascii=False))
    print(json.dumps(summ, indent=2, ensure_ascii=False))

    if a.sample:
        random.seed(0)
        pick = random.sample(out, min(a.sample, len(out)))
        with open(run / "s12_manual_review.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["qid", "lang", "question", "expected", "answer_rag", "faithfulness",
                        "factual_correctness", "abstains_judge", "human_correct (1/0)", "human_faithful (1/0)"])
            for x in pick:
                w.writerow([x["qid"], x["lang"], x["question"], x.get("expected"), x.get("answer_rag"),
                            x.get("faithfulness"), x.get("factual_correctness"), x.get("abstains_judge"), "", ""])
        print(f"manual review sheet: {run / 's12_manual_review.csv'}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run")
    p.add_argument("--judge-model", required=True)
    p.add_argument("--base-url", default="http://localhost:11434/v1")
    p.add_argument("--api-key", default="ollama")
    p.add_argument("--sample", type=int, default=0, help="also write a CSV review sheet (tools/rag_report.py writes a better Excel one)")
    p.add_argument("--tag", default="", help="suffix for the output files, e.g. 'pass2' to test the judge's stability")
    p.add_argument("--limit", type=int, default=0, help="only the first N questions (quick test)")
    asyncio.run(main_async(p.parse_args()))


if __name__ == "__main__":
    main()
