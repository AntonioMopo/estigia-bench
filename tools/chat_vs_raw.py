#!/usr/bin/env python3
"""Why does qwen3.5:0.8b write at ~11.7 tok/s in S4/S5 (raw prompt) but ~6.5 tok/s in S10/S11 (chat)?

Asks the SAME question through three Ollama paths and compares the writing speed reported by Ollama
(eval_count / eval_duration), with the same options as the bench (3 threads, temperature 0, 4096 ctx):
  raw       /api/generate  raw=true   (no chat template; what S4/S5 use)
  template  /api/generate  raw=false  (model's template applied by Ollama)
  chat      /api/chat                 (template + system prompt; what S10/S11 use)
Also with and without the Estigia system prompt, to separate "template" from "longer prompt".

  raw-counting  /api/generate  raw=true with the counting prompt that S3/S4/S5 use ("1, 2, 3, ...")
Run ON THE BOARD when nothing else is running (~10 min for one model):
    python tools/chat_vs_raw.py --model qwen3.5:0.8b --reps 3
    python tools/chat_vs_raw.py --model gemma3:1b --reps 3      # control: gemma did not show the drop
"""
import argparse
import json
import statistics as st
import time
from pathlib import Path

import requests

URL = "http://127.0.0.1:11434"
Q = "¿Qué es un CubeSat y para qué sirve en una misión universitaria?"


def call(path, body):
    t0 = time.perf_counter()
    r = requests.post(URL + path, json={**body, "stream": False}, timeout=900)
    r.raise_for_status()
    d = r.json()
    return {"wall_s": time.perf_counter() - t0, "p": d.get("prompt_eval_count"), "n": d.get("eval_count"),
            "tg": d["eval_count"] / (d["eval_duration"] / 1e9) if d.get("eval_duration") else None,
            "pp": d["prompt_eval_count"] / (d["prompt_eval_duration"] / 1e9) if d.get("prompt_eval_duration") else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--only", nargs="*", help="run only these variants, e.g. --only raw raw-counting")
    ap.add_argument("--system", default=str(Path(__file__).resolve().parents[1] / "prompts" / "reference_v1.json"))
    a = ap.parse_args()
    sysp = ""
    try:
        sysp = json.loads(Path(a.system).read_text(encoding="utf-8")).get("system", "")
    except Exception:  # noqa: BLE001
        pass
    opts = {"num_thread": 3, "temperature": 0, "seed": 42, "num_ctx": 4096, "num_predict": a.n}
    base = {"model": a.model, "options": opts, "keep_alive": "30m", "think": False}
    count = "[" + str(int(time.time())) + "] " + ", ".join(str(i) for i in range(1, 11)) + ","
    variants = {
        "raw": ("/api/generate", {**{k: v for k, v in base.items() if k != "think"}, "prompt": Q, "raw": True}),
        # what S3/S4/S5 send: a counting prompt the model keeps counting (very predictable text)
        "raw-counting": ("/api/generate", {**{k: v for k, v in base.items() if k != "think"}, "prompt": count, "raw": True}),
        "template": ("/api/generate", {**base, "prompt": Q, "raw": False}),
        "chat": ("/api/chat", {**base, "messages": [{"role": "user", "content": Q}]}),
        "chat+system": ("/api/chat", {**base, "messages": [{"role": "system", "content": sysp}, {"role": "user", "content": Q}]}),
    }
    if a.only:
        variants = {k: v for k, v in variants.items() if k in a.only}
    call("/api/generate", {"model": a.model, "prompt": "hi", "options": {"num_predict": 1}, "keep_alive": "30m"})  # load
    rows = []
    for rep in range(a.reps):
        for name, (path, body) in variants.items():
            r = call(path, body)
            rows.append({"variant": name, "rep": rep, **r})
            print(f"{name:13s} rep {rep}: P={r['p']} N={r['n']} writing {r['tg']:.2f} tok/s  reading {r['pp'] or 0:.0f} tok/s")
            time.sleep(5)
    print("\nmedian writing speed (tok/s):")
    for name in variants:
        v = [r["tg"] for r in rows if r["variant"] == name and r["tg"]]
        print(f"  {name:13s} {st.median(v):.2f}")
    out = Path("runs") / f"chat_vs_raw_{a.model.replace(':', '-')}_{time.strftime('%Y%m%d-%H%M')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(rows, indent=1))
    print(f"saved {out}")


if __name__ == "__main__":
    main()
