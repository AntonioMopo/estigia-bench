#!/usr/bin/env python3
"""estigia-bench: performance test bench for the AI payload.

Pluton UPV · Estigia mission · AI department · academic year 2026-27.

Quick usage (on the CM5):
    python bench.py card --model <tag>
    python bench.py run  --plan config.yaml --stage baseline --model <tag>
    python bench.py idle --out runs/<run_id> --label no_server --seconds 120
    python bench.py report runs/<run_id>

Every run leaves in runs/<run_id>/:
    meta.json      metadata (versions, model, parameters, method_hash)
    card.json      system and model card
    results.jsonl  one line per measured request
    samples.csv    system samples (CPU, RAM, temperature, power...) with phase
    extras.json    bandwidth, storage read, calibration
    summary.json, baseline_tables.md, bundle.json  (produced by `report`)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing as mp
import os
import random
import re
import secrets
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil
import yaml

import modelcard
import rag_eval
import report
from backends import make_backend
from sysmon import SysMonitor, decode_throttled, read_temp, read_throttled

BENCH_VERSION = "1.1.0"
SYNTH_VERSION = "counting-v1"   # synthetic prompt generator (numeric sequence)
HERE = Path(__file__).resolve().parent


# --------------------------------------------------------------------------- #
# Utilities
# --------------------------------------------------------------------------- #
def load_plan(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def file_sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    except Exception:  # noqa: BLE001
        return None


def resolve(path: str, plan_dir: Path) -> Path:
    """Path relative to the plan; if it does not exist, relative to estigia-bench."""
    p = Path(path)
    if p.is_absolute() or (plan_dir / p).exists():
        return p if p.is_absolute() else plan_dir / p
    return HERE / p


def method_hash(plan: dict, plan_dir: Path) -> str:
    """Fingerprint of the METHOD (not of the model or the engine). If it changes, do not compare."""
    keys = ["method_version", "inference", "sampling", "power", "protocol", "suites",
            "s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9", "s10", "s11"]
    m = {k: plan.get(k) for k in keys}
    pf = (plan.get("s7") or {}).get("prompt_file")
    m["prompt_file_sha"] = file_sha(resolve(pf, plan_dir)) if pf else None
    bf = (plan.get("s10") or {}).get("bank_file")
    m["bank_file_sha"] = file_sha(resolve(bf, plan_dir)) if bf else None
    if plan.get("s12"):                       # v1.1: only when S12 is configured, so that
        m["s12"] = plan["s12"]                # v1.0 hashes stay the same
        s12 = plan["s12"]
        m["rag_bank_sha"] = file_sha(resolve(s12["bank_file"], plan_dir)) if s12.get("bank_file") else None
        docs = s12.get("documents", [])
        docs = list(docs.values()) if isinstance(docs, dict) else docs
        m["rag_docs_sha"] = [file_sha(resolve(d, plan_dir)) for d in docs]
    m["synth"] = SYNTH_VERSION
    blob = json.dumps(m, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(blob).hexdigest()[:12]


def git_commit(path: Path) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=5)
        return r.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def server_env(backend_name: str) -> dict:
    """Environment of the inference service (systemd), e.g. OLLAMA_NUM_PARALLEL."""
    if backend_name != "ollama":
        return {}
    try:
        r = subprocess.run(["systemctl", "show", "ollama", "--property=Environment"],
                           capture_output=True, text=True, timeout=10)
        env = dict(kv.split("=", 1) for kv in r.stdout.strip().removeprefix("Environment=").split()
                   if "=" in kv)
    except Exception:  # noqa: BLE001
        env = {}
    for k in ("OLLAMA_NUM_PARALLEL", "OLLAMA_MAX_LOADED_MODELS", "OLLAMA_KEEP_ALIVE"):
        if k in os.environ and k not in env:
            env[k] = os.environ[k]
    return env


def counting_text(k: int) -> str:
    return ", ".join(str(i) for i in range(1, k + 1)) + ","


def log(msg: str):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# --------------------------------------------------------------------------- #
# Run context
# --------------------------------------------------------------------------- #
class Ctx:
    def __init__(self, plan, backend, mon: SysMonitor, out: Path, plan_dir: Path):
        self.plan = plan
        self.backend = backend
        self.mon = mon
        self.out = out
        self.plan_dir = plan_dir
        self.proto = plan.get("protocol", {})
        self.results = (out / "results.jsonl").open("a", encoding="utf-8")
        self.n = 0
        self.idle_temp = None
        self.calib = None          # [(k, tokens)] calibration points
        self.extras: dict = {}
        self.loaded = False

    # -- protocol -------------------------------------------------------- #
    def cooldown(self):
        self.mon.set_phase("cooldown", "")
        time.sleep(float(self.proto.get("min_gap_s", 1.0)))
        ref = self.idle_temp
        t = read_temp()
        if ref is None or t is None:
            return
        target = ref + float(self.proto.get("cooldown_delta_c", 2.0))
        t0 = time.perf_counter()
        while t is not None and t > target and time.perf_counter() - t0 < float(
                self.proto.get("cooldown_max_s", 60)):
            time.sleep(1.0)
            t = read_temp()

    def ensure_loaded(self):
        if not self.loaded:
            log("loading model into memory...")
            self.mon.set_phase("load", "")
            self.backend.load()
            self.loaded = True
            self.mon.set_phase("gap", "")

    @staticmethod
    def nonce() -> str:
        return f"[{secrets.token_hex(4)}] "

    # -- synthetic prompt generator -------------------------------------- #
    # The synthetic prompt is "[nonce] 1, 2, 3, ..., k,". Its token count is NOT linear in k:
    # long numbers split into more tokens (Salamandra/Estigia3 much more than Llama), so a line
    # fitted at 2 points under-shot the long prompts by ~2x in phase 0. v1.0 (decision D20):
    # piecewise-linear calibration at 3 points + correction with the (discarded) warmup.
    CALIB_K = (60, 360, 1200)

    def calibrate(self):
        if self.calib:
            return
        pts = []
        exact = self.backend.count_tokens(self.nonce() + counting_text(self.CALIB_K[0])) is not None
        if not exact:
            log(f"calibrating prompt length ({len(self.CALIB_K)} requests)...")
        for k in self.CALIB_K:
            txt = self.nonce() + counting_text(k)
            p = self.backend.count_tokens(txt) if exact else \
                self.backend.generate(txt, 1, raw=True)["p_actual"]
            pts.append((k, p))
        self.calib = pts
        self.extras["prompt_calibration"] = {"points_k_tokens": pts, "exact": exact,
                                             "method": "piecewise-linear, 3 points"}
        log("calibration: " + ", ".join(f"k={k}->{p} tok" for k, p in pts))

    def k_for_tokens(self, p_target: int) -> int:
        """Inverse of the piecewise-linear calibration (extrapolates with the end segments)."""
        self.calibrate()
        pts = self.calib
        for (k1, p1), (k2, p2) in zip(pts, pts[1:]):
            if p_target <= p2 or (k2, p2) == pts[-1]:
                slope = (p2 - p1) / (k2 - k1)
                return max(1, round(k1 + (p_target - p1) / slope))
        return 1

    def local_slope(self, k: int) -> float:
        pts = self.calib
        for (k1, p1), (k2, p2) in zip(pts, pts[1:]):
            if k <= k2 or (k2, p2) == pts[-1]:
                return (p2 - p1) / (k2 - k1)
        return 1.0

    def text_for_k(self, k: int) -> str:
        return self.nonce() + counting_text(k)   # a new nonce every time -> cold KV cache

    def synth_prompt(self, p_target: int) -> str:
        k = self.k_for_tokens(p_target)
        txt = self.text_for_k(k)
        # With an exact tokenizer (llama.cpp) it is fine-tuned.
        for _ in range(6):
            n = self.backend.count_tokens(txt)
            if n is None or n == p_target:
                break
            k = max(1, k + round((p_target - n) / self.local_slope(k)))
            txt = txt.split("] ", 1)[0] + "] " + counting_text(k)
        return txt

    # -- one measurement ------------------------------------------------- #
    def measure(self, suite: str, variant: str, prompt: str, n_predict: int, *, rep: int,
                warmup: bool, p_target=None, n_target=None, kv="cold", system=None,
                chat=False, raw=True, cache=True, ignore_eos=True, options=None,
                keep_text=False, cooldown=True, question=None) -> dict:
        if cooldown:
            self.cooldown()
        self.n += 1
        rid = f"{suite.split('_')[0]}-{self.n:05d}"
        temp0, thr0 = read_temp(), read_throttled()
        try:
            res = self.backend.generate(prompt, n_predict, system=system, chat=chat, raw=raw,
                                        cache=cache, ignore_eos=ignore_eos, options=options,
                                        phase_cb=lambda ph: self.mon.set_phase(ph, rid))
        except Exception as e:  # noqa: BLE001
            self.mon.set_phase("gap", "")
            log(f"  ERROR in {rid}: {e}")
            rec = {"id": rid, "suite": suite, "variant": variant, "rep": rep, "warmup": warmup,
                   "error": str(e)}
            self.results.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self.results.flush()
            return rec
        self.mon.set_phase("gap", "")
        temp1, thr1 = read_temp(), read_throttled()

        flags = []
        if p_target and res.get("p_actual") and kv == "cold" and \
                abs(res["p_actual"] - p_target) > max(6, 0.1 * p_target):
            flags.append("prompt_length_out_of_tolerance")
        if n_target and res.get("n_actual") is not None and res["n_actual"] < 0.8 * n_target:
            flags.append("short_output")
        if not warmup and (res.get("load_backend_s") or 0) > 0.5:
            flags.append("model_reload")
        new_bits = set(decode_throttled(thr1)) - set(decode_throttled(thr0))
        if new_bits:
            flags.append("throttling:" + "|".join(sorted(new_bits)))
        num_ctx = int(self.plan.get("inference", {}).get("num_ctx", 4096))
        if res.get("p_actual") and res["p_actual"] + (res.get("n_actual") or 0) >= num_ctx:
            flags.append("context_overflow")     # the engine may have truncated the prompt
        if res.get("tg_tps_backend") and res.get("tg_tps_client"):
            if abs(res["tg_tps_backend"] - res["tg_tps_client"]) / res["tg_tps_backend"] > 0.05:
                flags.append("backend_and_client_differ_>5%")

        text = res.pop("text", "")
        rec = {"id": rid, "suite": suite, "variant": variant, "kv": kv, "rep": rep,
               "warmup": warmup, "p_target": p_target, "n_target": n_target,
               "question": question, **res, "temp_start_c": temp0, "temp_end_c": temp1,
               "throttled_start": thr0, "throttled_end": thr1, "flags": flags,
               "text": text if keep_text else text[:120]}
        self.results.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.results.flush()
        tag = "warmup" if warmup else f"rep {rep}"
        log(f"  {rid} {suite} {variant} {tag}: P={res.get('p_actual')} N={res.get('n_actual')} "
            f"TTFT={_f(res.get('ttft_s'))}s gen={_f(res.get('tg_tps_client'))} tok/s "
            f"T={_f(temp1)}°C {' '.join(flags)}")
        return rec

    def reps(self, suite_cfg: dict | None = None):
        sc = suite_cfg or {}
        return int(sc.get("warmup", self.proto.get("warmup", 1))), int(
            sc.get("reps", self.proto.get("reps", 5)))


def _f(v, nd=2):
    return "—" if v is None else f"{v:.{nd}f}"


# --------------------------------------------------------------------------- #
# Suites
# --------------------------------------------------------------------------- #
def s0_system(ctx: Ctx):
    """The board alone, without the model: memory bandwidth (-> physical ceiling of tok/s)
    and storage read speed (-> how long the cold load of every pass takes).

    Method v1.0 changes (decision D17):
      * bandwidth with 3 processes (flight: the model only gets 3 cores) AND with 4 (board max);
        the 3-process figure is the flight ceiling used by the report;
      * the ceiling uses the MEDIAN repetition, not the best one (the best inflates it);
      * storage read repeated `storage_reps` times (median), because the model is loaded cold
        in every pass;
      * automatic contamination check against the phase 0 reference (same method: 4 processes,
        best repetition), so a desktop or a stray process left running is caught.
    """
    cfg = ctx.plan.get("s0", {})
    procs_list = cfg.get("membw_procs", 4)
    procs_list = procs_list if isinstance(procs_list, list) else [procs_list]
    if cfg.get("membw_mb", 0):
        ctx.backend.unload()
        ctx.loaded = False
        time.sleep(2)
        ctx.mon.set_phase("membw", "")
        by_procs = {}
        for np_ in procs_list:
            log(f"memory bandwidth ({cfg['membw_mb']} MB, {np_} processes)...")
            by_procs[int(np_)] = modelcard.membw(int(cfg["membw_mb"]), int(np_))
            log(f"  {by_procs[int(np_)]}")
        ctx.extras["membw_by_procs"] = by_procs
        flight = int(cfg.get("membw_flight_procs", min(by_procs)))
        ctx.extras["membw"] = dict(by_procs[flight], procs=flight, ceiling_stat="gbps_median")
        ref = cfg.get("membw_ref_gbps")
        if ref and 4 in by_procs and by_procs[4].get("gbps_best"):
            drop = 100 * (1 - by_procs[4]["gbps_best"] / float(ref))
            tol = float(cfg.get("membw_tolerance_pct", 5))
            ctx.extras["membw_check"] = {"ref_gbps": ref, "measured_gbps": by_procs[4]["gbps_best"],
                                         "drop_pct": round(drop, 1), "tolerance_pct": tol,
                                         "contaminated": drop > tol}
            if drop > tol:
                log(f"  WARNING: bandwidth {drop:.1f} % below the reference ({ref} GB/s). "
                    "Something else is using memory (desktop, another process?): check before going on.")
    blob = ctx.extras.get("model_path")
    if cfg.get("storage_read") and blob:
        if modelcard.can_drop_caches():
            ctx.mon.set_phase("storage", "")
            reads = [modelcard.storage_read(blob) for _ in range(int(cfg.get("storage_reps", 1)))]
            mbps = sorted(r["mbps"] for r in reads if r.get("mbps"))
            ctx.extras["storage_read"] = {"mbps": mbps[len(mbps) // 2] if mbps else None,
                                          "reads": reads, "stat": "median"}
            log(f"  storage read: {ctx.extras['storage_read']['mbps']} MB/s (median of {len(reads)})")
        else:
            ctx.extras["storage_read"] = {"skipped": "run with sudo to measure the cold read"}
    ctx.mon.set_phase("gap", "")


def idle_temp_median(seconds: float, every: float = 2.0):
    """Idle reference temperature: median of readings over `seconds` (one reading is noisy)."""
    vals = []
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        v = read_temp()
        if v is not None:
            vals.append(v)
        time.sleep(every)
    return statistics.median(vals) if vals else read_temp()


def s1_idle(ctx: Ctx):
    """Idle power in two states: server without model, and model loaded waiting for questions.

    v1.0 (decision D18): the idle reference temperature (used by every cooldown and by S10
    between passes) is the median of the last minute of the first idle state, not one reading.
    The "model loaded" idle power is used by the report to compute NET energy per answer.
    """
    secs = float(ctx.plan.get("s1", {}).get("seconds_per_state", 120))
    ctx.backend.unload()
    ctx.loaded = False
    time.sleep(5)
    log(f"idle: server without model ({secs:.0f} s)")
    ctx.mon.set_phase("idle:server_no_model", "")
    last = min(60.0, secs)
    time.sleep(max(0.0, secs - last))
    ctx.idle_temp = idle_temp_median(last)
    log(f"  idle reference temperature: {_f(ctx.idle_temp, 1)} °C (median of the last {last:.0f} s)")
    ctx.ensure_loaded()
    time.sleep(5)
    log(f"idle: model loaded ({secs:.0f} s)")
    ctx.mon.set_phase("idle:model_loaded", "")
    time.sleep(secs)
    ctx.mon.set_phase("gap", "")


def s2_load(ctx: Ctx):
    """Model load time, RAM and energy: cold (page cache dropped, read from the eMMC) and warm.

    In flight the CM5 is switched on for every pass, so EVERY load is cold and must fit before
    LoRa opens. Cold needs sudo; without it the report now warns (decision D19).
    """
    cfg = ctx.plan.get("s2", {})
    if ctx.backend.name != "ollama":
        log("S2: with llama-server the model is loaded when the server starts; measure it by hand.")
        return
    modes = []
    if cfg.get("cold", True):
        if modelcard.can_drop_caches():
            modes.append("cold")
        else:
            log("S2: cold load skipped (sudo is required to drop the page cache)")
    modes.append("warm")
    for mode in modes:
        for rep in range(int(cfg.get("reps", 3))):
            ctx.backend.unload()
            time.sleep(2)
            if mode == "cold" and not modelcard.drop_caches():
                log("S2: could not drop the page cache -> cold load skipped")
                break
            ram0 = psutil.virtual_memory()
            ctx.n += 1
            rid = f"S2-{ctx.n:05d}"
            ctx.mon.set_phase("load", rid)
            t_start = time.perf_counter()
            r = ctx.backend.load()
            t_stop = time.perf_counter()
            ctx.mon.set_phase("gap", "")
            time.sleep(1)
            ram1 = psutil.virtual_memory()
            # t_send/t_end let the report integrate the energy of the load (D19):
            # in flight the model is loaded cold at the start of EVERY pass.
            rec = {"id": rid, "suite": "S2_load", "variant": mode, "rep": rep, "warmup": False,
                   **r, "t_send": t_start, "t_end": t_stop, "ram_delta_mb": round(((ram1.total - ram1.available) -
                                               (ram0.total - ram0.available)) / 2**20, 1)}
            ctx.results.write(json.dumps(rec) + "\n")
            ctx.results.flush()
            log(f"  {mode} load rep {rep}: {_f(r.get('load_client_s'))} s, "
                f"+{rec['ram_delta_mb']} MB")
    # Optional (D19): time for the Ollama service to start and answer, which in flight comes
    # BEFORE the model load (boot -> service -> load -> LoRa opens at AOS + 45 s).
    if cfg.get("server_start") and ctx.backend.name == "ollama":
        if not modelcard.can_drop_caches():     # same check: are we root?
            log("S2: server start skipped (sudo is required to restart the service)")
        else:
            for rep in range(int(cfg.get("server_start_reps", 3))):
                ctx.n += 1
                rid = f"S2-{ctx.n:05d}"
                ctx.mon.set_phase("server_start", rid)
                t_start = time.perf_counter()
                try:
                    subprocess.run(["systemctl", "restart", "ollama"], capture_output=True,
                                   timeout=120, check=True)
                except Exception as e:  # noqa: BLE001  no systemd / no service: skip, do not fail
                    log(f"S2: could not restart the Ollama service ({e!r}); server start skipped")
                    ctx.mon.set_phase("gap", "")
                    break
                ready = None
                while time.perf_counter() - t_start < 120:
                    try:
                        ctx.backend.info_version()
                        ready = time.perf_counter()
                        break
                    except Exception:  # noqa: BLE001  not answering yet
                        time.sleep(0.1)
                ctx.mon.set_phase("gap", "")
                rec = {"id": rid, "suite": "S2_load", "variant": "server_start", "rep": rep,
                       "warmup": False, "t_send": t_start, "t_end": ready or time.perf_counter(),
                       "server_start_s": (ready - t_start) if ready else None,
                       "error": None if ready else "service did not answer in 120 s"}
                ctx.results.write(json.dumps(rec) + "\n")
                ctx.results.flush()
                log(f"  server start rep {rep}: {_f(rec['server_start_s'])} s")
            ctx.loaded = False
            ctx.ensure_loaded()
    ctx.loaded = True


def _sweep(ctx: Ctx, suite: str, points: list[tuple[int, int]], cfg: dict):
    """Fixed (prompt, output) points with synthetic prompts and a cold KV cache.

    v1.0 (D20): the warmup's ACTUAL prompt length corrects the prompt before the valid reps,
    and a point that would not fit in the context is skipped instead of being truncated.
    """
    ctx.ensure_loaded()
    w, reps = ctx.reps(cfg)
    num_ctx = int(ctx.plan.get("inference", {}).get("num_ctx", 4096))
    for p, n in points:
        if p + n > 0.95 * num_ctx:
            log(f"  {suite} P{p}_N{n} SKIPPED: does not fit in the context ({num_ctx})")
            ctx.extras.setdefault("skipped_points", []).append(
                {"suite": suite, "p_target": p, "n_target": n, "reason": "context"})
            continue
        k = ctx.k_for_tokens(p)
        for i in range(w + reps):
            txt = ctx.synth_prompt(p) if ctx.backend.count_tokens("x") is not None else ctx.text_for_k(k)
            rec = ctx.measure(suite, f"P{p}_N{n}", txt, n, rep=i - w, warmup=i < w,
                              p_target=p, n_target=n, kv="cold", raw=True, cache=False,
                              ignore_eos=True)
            pa = rec.get("p_actual")
            if i < w and pa and abs(pa - p) > max(6, 0.05 * p):
                k = max(1, k + round((p - pa) / ctx.local_slope(k)))   # correct with the warmup


def s3_prefill(ctx: Ctx):
    cfg = ctx.plan.get("s3", {})
    _sweep(ctx, "S3_prefill", [(p, 1) for p in cfg.get("prompt_tokens", [])], cfg)


def s4_generation(ctx: Ctx):
    cfg = ctx.plan.get("s4", {})
    p = int(cfg.get("prompt_tokens", 32))
    _sweep(ctx, "S4_generation", [(p, n) for n in cfg.get("output_tokens", [])], cfg)


def s5_matrix(ctx: Ctx):
    cfg = ctx.plan.get("s5", {})
    pts = [(p, n) for p in cfg.get("prompt_tokens", []) for n in cfg.get("output_tokens", [])]
    _sweep(ctx, "S5_matrix", pts, cfg)


def load_reference(ctx: Ctx, allow_placeholder: bool) -> dict | None:
    pf = ctx.plan.get("s7", {}).get("prompt_file", "prompts/reference_v1.json")
    path = resolve(pf, ctx.plan_dir)
    ref = json.loads(path.read_text(encoding="utf-8"))
    if "<<" in ref.get("system", "") and not allow_placeholder:
        log(f"S6/S7 SKIPPED: {path} still has the placeholder system prompt. "
            "Paste the real production prompt or use --allow-placeholder to try it out.")
        return None
    return ref


def s6_kv_cache(ctx: Ctx, allow_placeholder=False):
    cfg = ctx.plan.get("s6", {})
    ref = load_reference(ctx, allow_placeholder)
    if not ref:
        return
    ctx.ensure_loaded()
    w, reps = ctx.reps(cfg)
    # Same output length as production: that way the % of time in prefill is the real one.
    n = cfg.get("output_tokens", "production")
    if n == "production":
        v0 = (ctx.plan.get("s7", {}).get("variants") or [{"num_predict": 300}])[0]
        n = v0["num_predict"]
    n = int(n)
    qs = ref["questions"][: int(cfg.get("questions", 5))]
    system = ref["system"]
    for qi, q in enumerate(qs):
        for i in range(w + reps):
            # Cold: unique prefix at the start of the system prompt -> nothing reusable.
            ctx.measure("S6_kv_cache", "cold", q, n, rep=i - w, warmup=i < w, kv="cold",
                        system=ctx.nonce() + system, chat=True, cache=False, ignore_eos=False,
                        question=qi, keep_text=True)
        for i in range(w + reps):
            # Warm: an earlier request with the same system prompt leaves the prefix cached.
            other = qs[(qi + 1) % len(qs)]
            ctx.measure("S6_kv_cache", "primer", other, 1, rep=-1, warmup=True, kv="warm",
                        system=system, chat=True, cache=True, ignore_eos=False, question=qi,
                        cooldown=True)
            ctx.measure("S6_kv_cache", "warm", q, n, rep=i - w, warmup=i < w, kv="warm",
                        system=system, chat=True, cache=True, ignore_eos=False, question=qi,
                        cooldown=False, keep_text=True)


def s7_scenario(ctx: Ctx, allow_placeholder=False):
    cfg = ctx.plan.get("s7", {})
    ref = load_reference(ctx, allow_placeholder)
    if not ref:
        return
    ctx.ensure_loaded()
    w, reps = ctx.reps(cfg)
    variants = cfg.get("variants") or [{"name": "production", "num_predict": 300}]
    for v in variants:
        # Warmup: first question, discarded.
        for _ in range(w):
            ctx.measure("S7_scenario", v["name"], ref["questions"][0], int(v["num_predict"]),
                        rep=-1, warmup=True, kv="production", system=ref["system"], chat=True,
                        ignore_eos=False, options=v.get("options"))
        for rep in range(reps):
            for qi, q in enumerate(ref["questions"]):
                ctx.measure("S7_scenario", v["name"], q, int(v["num_predict"]), rep=rep,
                            warmup=False, kv="production", system=ref["system"], chat=True,
                            ignore_eos=False, options=v.get("options"), keep_text=True,
                            question=qi)


def s8_soak(ctx: Ctx):
    """Thermal characterization of the board (decision D22).

    1. Start COLD: wait until the board is back at idle temperature (in v0 it started already
       hot after the other suites, so the measured drop was 10-16 % instead of the real 25-28 %).
    2. Heating: continuous generation for `seconds` (worst case: when does throttling start,
       how much does generation slow down).
    3. Cooling: `cooling_record_s` with no requests, recording the temperature. Heating +
       cooling curves are what the Thermal team needs for its RC model (R in K/W, time constant).
    4. Duty cycles (optional): `on_s` generating / `off_s` resting, `n` times -> the temperature
       at which the board settles under intermittent load.
    """
    cfg = ctx.plan.get("s8", {})
    secs = float(cfg.get("seconds", 600))
    p, n = int(cfg.get("prompt_tokens", 64)), int(cfg.get("output_tokens", 128))
    ctx.ensure_loaded()
    info: dict = {}
    if cfg.get("start_from_idle", True):
        log("thermal: waiting for the board to be back at idle temperature...")
        t_wait = time.perf_counter()
        _wait_idle(ctx, float(cfg.get("start_wait_max_s", 900)))
        info["start_wait_s"] = round(time.perf_counter() - t_wait, 1)
    info["start_temp_c"] = read_temp()

    def run_load(variant: str, seconds: float, rep0: int) -> int:
        t0_ = time.perf_counter()
        i = rep0
        while time.perf_counter() - t0_ < seconds:
            ctx.measure("S8_soak", variant, ctx.synth_prompt(p), n, rep=i, warmup=False,
                        p_target=p, n_target=n, raw=True, cache=False, ignore_eos=True,
                        cooldown=False)
            i += 1
        return i

    # 2. Heating
    log(f"thermal soak: {secs:.0f} s of continuous generation (from {_f(info['start_temp_c'], 1)} °C)")
    info["t_heat_start"] = time.perf_counter()
    run_load("soak", secs, 0)
    info["t_heat_end"] = time.perf_counter()
    info["end_temp_c"] = read_temp()

    # 3. Cooling curve
    cool = float(cfg.get("cooling_record_s", 300))
    if cool > 0:
        log(f"thermal: recording cooling for {cool:.0f} s (no requests)")
        ctx.mon.set_phase("s8_cooling", "")
        time.sleep(cool)
        ctx.mon.set_phase("gap", "")
        info["t_cool_end"] = time.perf_counter()
        info["cooled_temp_c"] = read_temp()

    # 4. Duty cycles
    cyc = cfg.get("cycles") or {}
    if cyc.get("n"):
        if cfg.get("start_from_idle", True):
            _wait_idle(ctx, float(cfg.get("start_wait_max_s", 900)))
        on_s, off_s = float(cyc.get("on_s", 60)), float(cyc.get("off_s", 120))
        log(f"thermal: {cyc['n']} duty cycles of {on_s:.0f} s on / {off_s:.0f} s off")
        info["cycles"] = []
        for c in range(int(cyc["n"])):
            t_on = time.perf_counter()
            run_load(f"cycle{c + 1}", on_s, 0)
            t_off = time.perf_counter()
            ctx.mon.set_phase("s8_cycle_off", "")
            time.sleep(off_s)
            ctx.mon.set_phase("gap", "")
            info["cycles"].append({"cycle": c + 1, "t_on": t_on, "t_off": t_off,
                                   "t_end": time.perf_counter(), "temp_after_on_c": read_temp()})
    ctx.extras["s8"] = info


def _bg_worker(kind: str, core: int, mem_mb: int, stop):
    """Simulated on-board software on the free core: 'cpu' (busy loop) or 'mem' (reads memory,
    competing with the model for bandwidth, our bottleneck)."""
    try:
        os.sched_setaffinity(0, {core})
    except Exception:  # noqa: BLE001  not Linux / not allowed: runs unpinned
        pass
    if kind == "mem":
        import numpy as np
        a = np.ones(mem_mb * 2**20 // 8)
        while not stop.is_set():
            a.sum()
    else:
        x = 0
        while not stop.is_set():
            x = (x * 1103515245 + 12345) % 2**31


def _pin_server(ctx: Ctx, cores: set | None) -> bool:
    """Pin the inference server to `cores` (None = all cores again). Needs sudo."""
    ok = False
    for proc in psutil.process_iter(["name"]):
        if any(n in (proc.info.get("name") or "") for n in ctx.backend.proc_names):
            try:
                proc.cpu_affinity(sorted(cores) if cores else list(range(psutil.cpu_count())))
                for th in proc.threads():          # threads already created keep their own mask
                    try:
                        os.sched_setaffinity(th.id, cores or set(range(psutil.cpu_count())))
                    except Exception:  # noqa: BLE001
                        pass
                ok = True
            except Exception:  # noqa: BLE001
                pass
    return ok


def s9_threads(ctx: Ctx):
    """Cost of the flight requirement (3 threads for the model, 1 core free for the satellite).

    v1.0 (decision D23): besides 1/2/3/4 threads with the 4th core idle, it measures 3 threads
    with the free core BUSY, simulating the rest of the satellite: 'cpu' (light) and 'mem'
    (reads memory, which competes with the model for bandwidth). Load levels are PROVISIONAL
    until the on-board computer team says what really runs there.
    """
    cfg = ctx.plan.get("s9", {})
    if ctx.backend.name != "ollama":
        log("S9: with llama-server threads are fixed at startup (-t); repeat the run per value.")
        return
    w, reps = ctx.reps(cfg)
    p, n = int(cfg.get("prompt_tokens", 128)), int(cfg.get("output_tokens", 64))
    for t in cfg.get("num_thread", [1, 2, 3, 4]):
        for i in range(w + reps):  # the warmup absorbs the model reload
            ctx.measure("S9_threads", f"threads{t}", ctx.synth_prompt(p), n, rep=i - w,
                        warmup=i < w, p_target=p, n_target=n, raw=True, cache=False,
                        ignore_eos=True, options={"num_thread": int(t)})

    bg = cfg.get("background") or {}
    if not bg.get("kinds"):
        return
    ncpu = psutil.cpu_count() or 4
    core = int(bg.get("core", ncpu - 1))
    model_cores = set(range(ncpu)) - {core}
    tb = int(bg.get("threads", 3))
    for kind in bg["kinds"]:
        pinned = _pin_server(ctx, model_cores)
        if not pinned:
            log("  S9: could not pin the server to the model cores (needs sudo); measuring unpinned")
        stop = mp.Event()
        proc = mp.Process(target=_bg_worker, args=(kind, core, int(bg.get("mem_mb", 64)), stop),
                          daemon=True)
        proc.start()
        log(f"  S9: {tb} threads with core {core} busy ({kind})")
        try:
            for i in range(w + reps):
                ctx.measure("S9_threads", f"threads{tb}_bg-{kind}", ctx.synth_prompt(p), n,
                            rep=i - w, warmup=i < w, p_target=p, n_target=n, raw=True,
                            cache=False, ignore_eos=True, options={"num_thread": tb})
        finally:
            stop.set()
            proc.join(timeout=10)
            _pin_server(ctx, None)
        ctx.extras.setdefault("s9_background", []).append(
            {"kind": kind, "core": core, "server_pinned": pinned, "threads": tb})

# --------------------------------------------------------------------------- #
# S10 · Pass scenario (method v1.0)
# --------------------------------------------------------------------------- #
def load_bank(ctx: Ctx) -> dict:
    """Question bank v1.0: 96 questions in 10 topics + weights of each usage profile."""
    bf = ctx.plan.get("s10", {}).get("bank_file", "prompts/banco_v1.json")
    return json.loads(resolve(bf, ctx.plan_dir).read_text(encoding="utf-8"))


def pass_plan(bank: dict, profile: str, mean_gap_s: float, chat_s: float, seed: int,
              followup_frac: float = 0.0, max_turns: int = 3, mean_think_s: float = 15.0) -> list:
    """Script of one pass: [(arrival second after LoRa opens, question, follow-ups)].

    New users arrive as a Poisson process (exponential gaps, mean `mean_gap_s`). The topic of
    each question is drawn with the profile weights; within a topic questions are drawn WITHOUT
    replacement, so none repeats inside a pass (a repeated one would reuse the KV cache).

    Conversations (decision D24): with probability `followup_frac` a user asks again after
    reading the answer, up to `max_turns` turns, on the same topic, with the history included.
    WHAT is asked and the thinking time are decided here (deterministic with the seed); WHEN it
    arrives depends on when the previous answer ends, so it is decided during the pass.
    """
    rng = random.Random(seed)
    by_topic: dict = {}
    for q in bank["preguntas"]:
        by_topic.setdefault(q["tema"], []).append(q)
    for lst in by_topic.values():
        rng.shuffle(lst)
    topics, weights = zip(*bank["perfiles"][profile].items())

    def draw(topic):
        if not by_topic[topic]:                      # topic exhausted: refill it
            by_topic[topic] = [q for q in bank["preguntas"] if q["tema"] == topic]
            rng.shuffle(by_topic[topic])
        return by_topic[topic].pop()

    script, t = [], rng.expovariate(1 / mean_gap_s)
    while t < chat_s:
        topic = rng.choices(topics, weights=weights)[0]
        q = draw(topic)
        follow = []
        while len(follow) + 1 < max_turns and rng.random() < followup_frac:
            follow.append((round(rng.expovariate(1 / mean_think_s), 2), draw(topic)))
        script.append((round(t, 2), q, follow))
        t += rng.expovariate(1 / mean_gap_s)
    return script


def _wait_idle(ctx: Ctx, max_s: float):
    """Between passes the CM5 is switched off: wait until it is back near idle temperature."""
    ref, t = ctx.idle_temp, read_temp()
    if ref is None or t is None:
        return
    target = ref + float(ctx.proto.get("cooldown_delta_c", 2.0))
    t0 = time.perf_counter()
    while t is not None and t > target and time.perf_counter() - t0 < max_s:
        time.sleep(2.0)
        t = read_temp()


def s10_pass(ctx: Ctx):
    """One satellite pass, as in the ConOps (PLUTON-COP-001).

    t = 0          CM5 switched on: model NOT in memory -> cold load from the eMMC, cold KV cache.
    t = open_s     LoRa opens: new users start arriving (open loop: each one at its time, even if
                   earlier answers are not finished -> queues become visible).
                   Some users go on talking (follow-ups with the history, decision D24).
    chat_s later   no more questions are admitted (LOS - close_before_los_s).
    LOS            end of pass: answers finishing later are LOST (never reach the ground).
    No cooldown between questions: accumulated heat and throttling are what is measured.
    """
    cfg = ctx.plan.get("s10", {})
    bank = load_bank(ctx)
    system = bank.get("system") or json.loads(
        resolve(cfg.get("system_file", "prompts/reference_v1.json"), ctx.plan_dir)
        .read_text(encoding="utf-8"))["system"]
    open_s, chat_s = float(cfg.get("open_s", 45)), float(cfg.get("chat_s", 330))
    close_s = float(cfg.get("close_before_los_s", 30))
    n_predict = int(cfg.get("num_predict", 300))
    passes = int(cfg.get("passes", 3))
    seed0 = int(ctx.plan.get("inference", {}).get("seed", 42))
    conv = cfg.get("conversations") or {}
    profiles = list((cfg.get("profiles") or {"uso_real": 20.0}).items())

    for pi, (profile, mean_gap) in enumerate(profiles):
        for n in range(1, passes + 1):
            script = pass_plan(bank, profile, float(mean_gap), chat_s, seed0 + 100 * pi + n,
                               float(conv.get("followup_frac", 0.0)), int(conv.get("max_turns", 3)),
                               float(conv.get("mean_think_s", 15.0)))
            n_follow = sum(len(f) for _, _, f in script)
            log(f"S10 {profile} pass {n}/{passes}: {len(script)} users, {n_follow} follow-ups "
                f"planned, mean gap {mean_gap} s")
            # t = 0: switched on, model out of memory
            ctx.backend.unload()
            ctx.loaded = False
            # In flight the CM5 is powered on for the pass: the page cache is empty, so the
            # model is read from the eMMC (cold load). Without sudo the load is warm (faster).
            load_mode = "cold" if modelcard.can_drop_caches() and modelcard.drop_caches() else "warm"
            if load_mode == "warm":
                log("  WARNING: no sudo -> warm load (faster than in flight). Run with sudo.")
            ctx.mon.set_phase(f"pass:{profile}:{n}", "")
            T0 = time.perf_counter()
            ld = ctx.backend.load()           # no prompt: model in RAM, KV cache still cold
            ctx.loaded = True
            t_load = time.perf_counter() - T0
            if t_load > open_s:
                log(f"  WARNING: load {t_load:.1f} s does not fit before LoRa opens ({open_s} s)")
            t_open = T0 + open_s
            t_close = t_open + chat_s
            t_los = t_close + close_s
            recs, lock, threads = [], threading.Lock(), []
            seq = [0]

            def ask(user, turn, t_arr, q, history, follow):
                dt_ = t_arr - time.perf_counter()
                if dt_ > 0:
                    time.sleep(dt_)
                temp0 = read_temp()
                try:
                    res = ctx.backend.generate(q["question_es"], n_predict, system=system,
                                               history=history, chat=True, cache=True,
                                               ignore_eos=False)
                    err = None
                except Exception as e:  # noqa: BLE001  one failure must not kill the pass
                    res, err = {}, str(e)
                t_end = time.perf_counter()
                text = res.pop("text", "")
                # Measured from the ARRIVAL (queueing included), not from when it is sent.
                send_offset = (res["t_send"] - t_arr) if res.get("t_send") else None
                ttft_c = res.get("ttft_s")
                with lock:
                    seq[0] += 1
                    recs.append({
                        "suite": "S10_pass", "variant": profile, "kv": "pass", "rep": n,
                        "concurrent": True,
                        "warmup": False, "question": q["id"], "topic": q["tema"], **res,
                        "user": user, "turn": turn, "history_msgs": len(history),
                        "t_arrival_s": round(t_arr - T0, 3), "t_end_s": round(t_end - T0, 3),
                        "user_ttft_s": (ttft_c + send_offset)
                        if ttft_c is not None and send_offset is not None else None,
                        "user_e2e_s": t_end - t_arr,
                        "served": err is None and t_end <= t_los,
                        "hit_cap": (res.get("n_actual") or 0) >= n_predict,
                        "temp_start_c": temp0, "temp_end_c": read_temp(),
                        "flags": [] if err is None else ["error"], "error": err,
                        "text": text, "pass_seq": seq[0]})
                # The same user goes on talking after reading the answer (if there is time).
                if follow and err is None:
                    think, q2 = follow[0]
                    t2 = t_end + think
                    if t2 < t_close:
                        h2 = history + [{"role": "user", "content": q["question_es"]},
                                        {"role": "assistant", "content": text}]
                        th = threading.Thread(target=ask, daemon=True,
                                              args=(user, turn + 1, t2, q2, h2, follow[1:]))
                        with lock:
                            threads.append(th)
                        th.start()

            for u, (t_rel, q, follow) in enumerate(script):
                th = threading.Thread(target=ask, daemon=True,
                                      args=(u, 1, t_open + t_rel, q, [], follow))
                threads.append(th)
                th.start()
            i = 0
            while True:                       # follow-ups add threads while we wait
                with lock:
                    if i >= len(threads):
                        break
                    th = threads[i]
                th.join()
                i += 1
            ctx.mon.set_phase("gap", "")
            recs.sort(key=lambda r: r["t_arrival_s"])
            for r in recs:
                ctx.n += 1
                r["id"] = f"S10-{ctx.n:05d}"
                ctx.results.write(json.dumps(r, ensure_ascii=False) + "\n")
            ctx.results.flush()
            served = [r for r in recs if r["served"]]
            ttft = sorted(r["user_ttft_s"] for r in served if r["user_ttft_s"] is not None)
            ctx.extras.setdefault("s10_passes", []).append({
                "profile": profile, "pass": n, "seed": seed0 + 100 * pi + n, "users": len(script),
                "questions": len(recs), "followups": sum(1 for r in recs if r["turn"] > 1),
                "served": len(served), "lost": len(recs) - len(served),
                "load_s": round(t_load, 2), "load_backend_s": ld.get("load_backend_s"),
                "load_mode": load_mode, "t0_perf": T0, "t_los_s": round(t_los - T0, 3),
                "user_ttft_p50_s": ttft[len(ttft) // 2] if ttft else None,
                "first_question_ttft_s": recs[0]["user_ttft_s"] if recs else None})
            log(f"  served {len(served)}/{len(recs)} · user TTFT p50 "
                f"{_f(ttft[len(ttft) // 2] if ttft else None)} s")
            if n < passes or pi < len(profiles) - 1:
                log("  cooling down between passes (the CM5 is off outside passes)...")
                _wait_idle(ctx, float(cfg.get("cooldown_between_passes_max_s", 600)))


# --------------------------------------------------------------------------- #
# S11 · Several users at the same time (method v1.0, decision D25)
# --------------------------------------------------------------------------- #
def s11_concurrency(ctx: Ctx):
    """N users asking at the same time (closed loop: each user asks again as soon as it gets its
    answer, so there are always N questions in progress) for `seconds_per_level`.

    Per level it records what each USER lives (wait to the first word, speed of its answer) and
    what the BOARD delivers in total (tokens/s adding everyone up, energy per answer).
    Queue vs parallel is decided by OLLAMA_NUM_PARALLEL in the service (recorded in meta.json):
    run S11 once per mode (tools/ollama_parallel.sh) and compare with tools/compare_s11.py.
    """
    cfg = ctx.plan.get("s11", {})
    bank = load_bank(ctx)
    system = bank.get("system") or json.loads(
        resolve(cfg.get("system_file", "prompts/reference_v1.json"), ctx.plan_dir)
        .read_text(encoding="utf-8"))["system"]
    n_predict = int(cfg.get("num_predict", 300))
    secs = float(cfg.get("seconds_per_level", 120))
    seed = int(ctx.plan.get("inference", {}).get("seed", 42))
    mode = (ctx.extras.get("server_env") or {}).get("OLLAMA_NUM_PARALLEL", "unknown")
    ctx.ensure_loaded()
    # Warm the system prompt once: in a pass it is already cached after the first question.
    ctx.backend.generate(bank["preguntas"][0]["question_es"], 1, system=system, chat=True,
                         cache=True, ignore_eos=False)
    for n_users in cfg.get("users", [1, 2, 4]):
        _wait_idle(ctx, float(cfg.get("cooldown_between_levels_max_s", 180)))
        rng = random.Random(seed + int(n_users))
        pool = list(bank["preguntas"])
        rng.shuffle(pool)
        lock = threading.Lock()
        recs: list = []
        ctx.mon.set_phase(f"s11:users{n_users}", "")
        log(f"S11: {n_users} user(s) at the same time for {secs:.0f} s (server parallel = {mode})")
        t_start = time.perf_counter()

        def user(u):
            k = 0
            while time.perf_counter() - t_start < secs:
                with lock:
                    q = pool.pop() if pool else bank["preguntas"][rng.randrange(len(bank["preguntas"]))]
                try:
                    res = ctx.backend.generate(q["question_es"], n_predict, system=system, chat=True,
                                               cache=True, ignore_eos=False)
                    err = None
                except Exception as e:  # noqa: BLE001
                    res, err = {}, str(e)
                res.pop("text", None)
                with lock:
                    recs.append({"suite": "S11_concurrency", "variant": f"users{n_users}",
                                 "kv": "warm", "rep": k, "warmup": False, "user": u,
                                 "question": q["id"], "topic": q["tema"], "server_parallel": mode,
                                 "concurrent": True, **res, "error": err,
                                 "flags": [] if err is None else ["error"]})
                k += 1

        ths = [threading.Thread(target=user, args=(u,), daemon=True) for u in range(int(n_users))]
        for th in ths:
            th.start()
        for th in ths:
            th.join()
        t_end = time.perf_counter()
        ctx.mon.set_phase("gap", "")
        # Keep sampling a moment so the level's energy can be integrated up to t_end.
        time.sleep(2 * float(ctx.plan.get("sampling", {}).get("interval_s", 0.5)))
        for r in recs:
            ctx.n += 1
            r["id"] = f"S11-{ctx.n:05d}"
            ctx.results.write(json.dumps(r, ensure_ascii=False) + "\n")
        ctx.results.flush()
        ok = [r for r in recs if not r["error"]]
        toks = sum(r.get("n_actual") or 0 for r in ok)
        ctx.extras.setdefault("s11_levels", []).append({
            "users": int(n_users), "server_parallel": mode, "t_start": t_start, "t_end": t_end,
            "answers": len(ok), "errors": len(recs) - len(ok), "tokens": toks,
            "aggregate_tps": toks / (t_end - t_start) if t_end > t_start else None})
        log(f"  {len(ok)} answers · {toks / (t_end - t_start):.2f} tok/s in total")


def s12_rag(ctx: Ctx):
    """RAG (v1.1, decision D27). For each question of the RAG bank and each language:

    1. retrieval: time of the search and whether the top-k chunks contain the evidence quote
       (hit@k, rank -> MRR, evidence recall). Independent of chunking: matched by quote text.
    2. the same question WITH the retrieved context and WITHOUT it (paired, order alternated):
       the difference in prompt tokens and TTFT is the latency the RAG adds.
    3. answers, context and expected answer go to s12_rag.jsonl for the offline judge
       (tools/eval_rag.py, RAGAS: faithfulness and correctness; abstention on negatives).

    `documents` is a list (one joint index) or a dict {bank document name: path}: one index per
    document, as Amany's RAG works (one document at a time). Negatives are asked on every index.
    """
    cfg = ctx.plan.get("s12", {})
    bank = rag_eval.load_rag_bank(resolve(cfg["bank_file"], ctx.plan_dir))
    if cfg.get("max_questions"):
        bank = bank[:int(cfg["max_questions"])]
    docs_cfg = cfg["documents"]
    if isinstance(docs_cfg, dict):
        groups = [(name, [str(resolve(p, ctx.plan_dir))],
                   [q for q in bank if q.get("documento") == name or str(q["id"]).startswith("NEG")])
                  for name, p in docs_cfg.items()]
    else:
        groups = [("all", [str(resolve(p, ctx.plan_dir)) for p in docs_cfg], bank)]
    k, thr = int(cfg.get("k", 3)), float(cfg.get("match_threshold", 0.8))
    langs = cfg.get("languages", ["es", "en"])
    n_predict = int(cfg.get("num_predict", 300))
    baseline = bool(cfg.get("no_rag_baseline", True))
    system = None
    if cfg.get("use_system", True):
        system = json.loads(resolve(cfg.get("system_file", "prompts/reference_v1.json"), ctx.plan_dir)
                            .read_text(encoding="utf-8"))["system"]

    t = time.perf_counter()
    retr = rag_eval.make_retriever(cfg.get("retriever", "bm25"), cfg.get("retriever_options"))
    init_s = time.perf_counter() - t
    builder = getattr(retr, "build_prompt", None) or (
        lambda question, chunks: rag_eval.build_prompt(question, chunks, cfg.get("template")))
    log(f"S12: {sum(len(g[2]) for g in groups)} questions x {len(langs)} languages, "
        f"retriever={cfg.get('retriever', 'bm25')} (loaded in {init_s:.1f} s), k={k}")
    ctx.ensure_loaded()

    def ask(prompt, variant, qid, warmup=False):
        return ctx.measure("S12_rag", variant, prompt, n_predict, rep=0 if warmup else 1,
                           warmup=warmup, kv="production", system=system, chat=True,
                           ignore_eos=False, keep_text=True, question=qid)

    out = (ctx.out / "s12_rag.jsonl").open("a", encoding="utf-8")
    index_info, n = [], 0
    for gname, paths, qs in groups:
        ctx.mon.set_phase("rag_index", gname)
        t = time.perf_counter()
        retr.index(paths)                     # once per document: in flight the index is pre-built
        index_info.append({"group": gname, "documents": [Path(p).name for p in paths],
                           "documents_sha": [file_sha(Path(p)) for p in paths],
                           "index_s": round(time.perf_counter() - t, 2),
                           "chunks": getattr(retr, "n_chunks", None) or len(getattr(retr, "chunks", []))})
        log(f"S12 index '{gname}': {index_info[-1]['chunks']} chunks in {index_info[-1]['index_s']} s")
        if not qs:
            log(f"S12 index '{gname}': no questions for this document, skipped")
            continue
        # warmup with a fixed text that is never measured: loads the model and the code paths
        # without leaving the first measured prompt in the KV prefix cache
        warm = "Estigia warmup question: what is a CubeSat?"
        ask(builder(warm, retr.search(warm, k)), "rag", "warmup", warmup=True)
        for q in qs:
            for lang in langs:
                question = q.get(f"pregunta_{lang}") or ""
                if not question:
                    continue
                ctx.mon.set_phase("rag_search", "")
                t = time.perf_counter()
                chunks = retr.search(question, k)
                t_ret = time.perf_counter() - t
                met = rag_eval.retrieval_metrics(q.get("cita_evidencia", ""), chunks, thr)
                conds = ["rag", "no_rag"] if baseline else ["rag"]
                if baseline and n % 2:                  # alternate the order: no order effect
                    conds.reverse()
                recs = {}
                for c in conds:
                    prompt = builder(question, chunks) if c == "rag" else question
                    recs[c] = ask(prompt, f"{c}:{lang}", q["id"])
                n += 1
                r, b = recs.get("rag", {}), recs.get("no_rag", {})
                line = {"qid": q["id"], "lang": lang, "tipo": q.get("tipo"), "documento": q.get("documento"),
                        "index": gname, "question": question, "expected": q.get("respuesta_esperada"),
                        "evidence": q.get("cita_evidencia"), "t_retrieval_s": round(t_ret, 4), "k": k,
                        "chunks": chunks, **met,
                        "rag_req": r.get("id"), "no_rag_req": b.get("id"),
                        "answer_rag": r.get("text"), "answer_no_rag": b.get("text"),
                        "p_rag": r.get("p_actual"), "p_no_rag": b.get("p_actual"),
                        "ttft_rag_s": r.get("ttft_s"), "ttft_no_rag_s": b.get("ttft_s"),
                        "e2e_rag_s": r.get("e2e_s"), "e2e_no_rag_s": b.get("e2e_s")}
                if q["id"].startswith("NEG"):
                    line["abstains_rag_regex"] = rag_eval.abstains(r.get("text", ""))
                out.write(json.dumps(line, ensure_ascii=False) + "\n")
                out.flush()
                hit = "-" if not met.get("has_evidence") else ("hit" if met["hit"] else "MISS")
                log(f"  {q['id']} {lang}: retrieval {t_ret * 1000:.0f} ms {hit} "
                    f"P {r.get('p_actual')} vs {b.get('p_actual')}")
    out.close()
    ctx.extras["s12"] = {"retriever": cfg.get("retriever", "bm25"), "k": k, "match_threshold": thr,
                         "retriever_init_s": round(init_s, 2), "indexes": index_info,
                         "bank_sha": file_sha(resolve(cfg["bank_file"], ctx.plan_dir)),
                         "questions": len(bank), "languages": langs, "system_prompt": bool(system)}


SUITES = {"S0_system": s0_system, "S1_idle": s1_idle, "S2_load": s2_load,
          "S3_prefill": s3_prefill, "S4_generation": s4_generation, "S5_matrix": s5_matrix,
          "S6_kv_cache": s6_kv_cache, "S7_scenario": s7_scenario,
          "S8_soak": s8_soak, "S9_threads": s9_threads, "S10_pass": s10_pass,
          "S11_concurrency": s11_concurrency, "S12_rag": s12_rag}


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def build_card(plan: dict, backend, model: str, gguf_path: str | None = None) -> dict:
    info = backend.info()
    blob = gguf_path or (modelcard.ollama_blob_path(info.get("show", {}))
                         if backend.name == "ollama" else None)
    card = {"system": modelcard.system_card(blob), "backend": info, "model_path": blob}
    if blob:
        card["gguf"] = modelcard.gguf_histogram(blob)
    if backend.name == "ollama":
        card["loader_log"] = modelcard.loader_log()
    return card


def print_card(card: dict):
    s, b = card["system"], card["backend"]
    show = b.get("show", {}) if isinstance(b.get("show"), dict) else {}
    det = show.get("details", {})
    mi = show.get("model_info", {}) or {}
    print("\n=== System card ===")
    for k in ("board", "board_slug", "kernel", "cpu_model", "cpu_count", "governor", "freq_max_mhz",
              "ram_total_mb", "swap_total_mb", "pmic_ext5v_v", "throttled_at_start", "storage"):
        print(f"  {k:20s} {s.get(k)}")
    print("=== Model ===")
    print(f"  tag                  {b.get('model')}")
    print(f"  engine               {b.get('backend')} {b.get('version', '')}")
    print(f"  family               {det.get('family')}  parameters {mi.get('general.parameter_count', det.get('parameter_size'))}")
    print(f"  format / quant.      {det.get('format')} / {det.get('quantization_level')}")
    g = card.get("gguf") or {}
    if "types" in g:
        print(f"  file                 {g['path']} ({g['file_bytes'] / 1e9:.3f} GB, "
              f"{g['bits_per_weight']} bits/weight)")
        for t in g["types"]:
            print(f"    {t['type']:8s} {t['tensors']:4d} tensors  {t['bytes'] / 2**20:9.1f} MiB  "
                  f"{t['pct_bytes']:5.1f} %")
    elif g:
        print(f"  GGUF: {g.get('error')}")
    for line in card.get("loader_log", [])[-12:]:
        print(f"  log> {line}")


def cmd_card(args):
    plan = load_plan(args.plan)
    model = args.model or plan["backend"].get("model")
    backend = make_backend(plan, model)
    card = build_card(plan, backend, model, args.gguf)
    out = Path(args.out or Path(args.runs) / f"card_{datetime.now():%Y%m%d-%H%M%S}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "card.json").write_text(json.dumps(card, indent=2, ensure_ascii=False, default=str))
    print_card(card)
    print(f"\nCard saved to {out / 'card.json'}")


def cmd_run(args):
    plan_path = Path(args.plan).resolve()
    plan = load_plan(str(plan_path))
    if args.backend_url:
        plan["backend"]["url"] = args.backend_url
    if args.backend:
        plan["backend"]["type"] = args.backend
    model = args.model or plan["backend"].get("model") or (Path(args.gguf).name if args.gguf else None)
    if not model:
        sys.exit("Give the model with --model (or --gguf with llama.cpp) or in config.yaml.")
    if str(plan.get("method_version", "")).startswith("v1.0") and args.ambient_c is None:
        sys.exit("Method v1.0: give the room temperature with --ambient-c (mandatory metadata).")
    if args.think:                         # D29: reasoning models (qwen3.5) answer only after thinking
        plan.setdefault("inference", {})["think"] = args.think == "on"
    backend = make_backend(plan, model)
    suites = args.suites.split(",") if args.suites else plan.get("suites", list(SUITES))
    board = args.board or modelcard.detect_board()
    slug = lambda x: re.sub(r"[^A-Za-z0-9.]+", "-", str(x)).strip("-")[:48]
    run_id = f"{datetime.now():%Y%m%d-%H%M}_{board}_{backend.name}_{slug(model)}_{slug(args.stage)}"
    out = Path(args.runs) / run_id
    out.mkdir(parents=True, exist_ok=True)

    log(f"run {run_id} · engine {backend.name} · model {model}")
    card = build_card(plan, backend, model, args.gguf)
    (out / "card.json").write_text(json.dumps(card, indent=2, ensure_ascii=False, default=str))
    mh = method_hash(plan, plan_path.parent)
    meta = {
        "run_id": run_id, "stage": args.stage, "board": board, "note": args.note,
        "bench_version": BENCH_VERSION,
        "bench_commit": git_commit(HERE), "payload_commit": args.payload_commit,
        "backend": backend.name, "backend_url": plan["backend"]["url"], "model": model,
        "method_version": plan.get("method_version"), "method_hash": mh, "plan": plan,
        "suites": suites, "started": datetime.now().isoformat(timespec="seconds"),
        "temp_start_c": read_temp(), "allow_placeholder": args.allow_placeholder,
        # v1.0 mandatory metadata: room temperature and the exact question bank used
        "ambient_temp_c": args.ambient_c,
        # OLLAMA_NUM_PARALLEL decides whether simultaneous questions queue or run together:
        # it changes S10/S11 a lot, so it is recorded (decision D24).
        "server_env": server_env(backend.name),
        "bank_sha": file_sha(resolve((plan.get("s10") or {}).get("bank_file"), plan_path.parent))
        if (plan.get("s10") or {}).get("bank_file") else None,
        "is_demo": False,
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False, default=str))

    smp = plan.get("sampling", {})
    mon = SysMonitor(out / "samples.csv", interval=float(smp.get("interval_s", 0.5)),
                     power_cfg=plan.get("power", {}), proc_names=backend.proc_names,
                     throttle_every_s=float(smp.get("throttle_every_s", 2.0)))
    mon.start()
    ctx = Ctx(plan, backend, mon, out, plan_path.parent)
    ctx.extras["model_path"] = card.get("model_path")
    ctx.extras["server_env"] = meta.get("server_env") or {}
    ctx.idle_temp = idle_temp_median(10)   # S1 refines it if it is in the plan
    status = "complete"
    try:
        for s in suites:
            fn = SUITES.get(s)
            if not fn:
                log(f"unknown suite: {s}")
                continue
            log(f"=== {s} ===")
            ctx.mon.set_phase("gap", "")
            try:
                if s in ("S6_kv_cache", "S7_scenario"):
                    fn(ctx, args.allow_placeholder)
                else:
                    fn(ctx)
            except KeyboardInterrupt:
                raise
            except Exception as e:  # noqa: BLE001  a broken suite must not kill the run
                status = "with_errors"
                log(f"ERROR in {s}: {e!r}; continuing with the next suite")
                ctx.extras.setdefault("suite_errors", {})[s] = repr(e)
    except KeyboardInterrupt:
        status = "interrupted"
        log("interrupted: saving what has been measured so far")
    finally:
        mon.stop()
        ctx.results.close()
        meta.update({"finished": datetime.now().isoformat(timespec="seconds"), "status": status,
                     "swap_max_mb": round(mon.swap_max_mb, 1), "idle_temp_c": ctx.idle_temp,
                     "throttled_end": read_throttled()})
        (out / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False, default=str))
        (out / "extras.json").write_text(json.dumps(ctx.extras, indent=2, ensure_ascii=False,
                                                    default=str))
    report.build(out)
    log(f"done: {out}")


def cmd_idle(args):
    out = Path(args.out)
    if not out.exists():
        sys.exit(f"{out} does not exist: point to the folder of an existing run.")
    plan = load_plan(args.plan)
    smp = plan.get("sampling", {})
    mon = SysMonitor(out / "samples.csv", interval=float(smp.get("interval_s", 0.5)),
                     power_cfg=plan.get("power", {}), proc_names=("ollama", "llama-server"))
    mon.set_phase(f"idle:{args.label}", "")
    log(f"idle '{args.label}' for {args.seconds} s -> {out / 'samples.csv'}")
    mon.start()
    try:
        time.sleep(args.seconds)
    finally:
        mon.set_phase("gap", "")
        time.sleep(float(smp.get("interval_s", 0.5)) * 2)
        mon.stop()
    log("done; run `report` again to include it")


def cmd_report(args):
    report.build(Path(args.run))


def main():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--plan", default=str(HERE / "config.yaml"),
                        help="test plan (config.yaml by default)")
    common.add_argument("--runs", default=str(HERE / "runs"), help="results folder")
    ap = argparse.ArgumentParser(description="estigia-bench · AI payload test bench")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("card", parents=[common], help="system and model card")
    c.add_argument("--model")
    c.add_argument("--gguf", help="path to the GGUF (for llama.cpp, or if not detected)")
    c.add_argument("--out")
    c.set_defaults(fn=cmd_card)

    r = sub.add_parser("run", parents=[common], help="execute the test plan")
    r.add_argument("--model")
    r.add_argument("--stage", default="baseline",
                   help="stage of the course: baseline, post_llamacpp, post_arm_quant, ...")
    r.add_argument("--suites", help="comma-separated list, e.g. S3_prefill,S4_generation")
    r.add_argument("--backend", choices=["ollama", "llamacpp"])
    r.add_argument("--backend-url")
    r.add_argument("--gguf")
    r.add_argument("--payload-commit", help="commit of the payload code being measured")
    r.add_argument("--board", help="pi5, pi4, cm5... (detected by default)")
    r.add_argument("--note", default="")
    r.add_argument("--think", choices=["on", "off"],
                   help="reasoning models (Qwen3.x): send think=true/false to Ollama (default: model's)")
    r.add_argument("--ambient-c", type=float,
                   help="room temperature in °C (mandatory metadata from method v1.0)")
    r.add_argument("--allow-placeholder", action="store_true",
                   help="allow S6/S7 with the placeholder reference prompt (testing only)")
    r.set_defaults(fn=cmd_run)

    i = sub.add_parser("idle", parents=[common], help="measure an idle state and add it to a run")
    i.add_argument("--out", required=True)
    i.add_argument("--label", required=True)
    i.add_argument("--seconds", type=float, default=120)
    i.set_defaults(fn=cmd_idle)

    p = sub.add_parser("report", parents=[common],
                       help="aggregate a run: tables, summary and dashboard bundle")
    p.add_argument("run")
    p.set_defaults(fn=cmd_report)

    args = ap.parse_args()
    args.plan = args.plan if Path(args.plan).exists() else str(HERE / args.plan)
    args.fn(args)


if __name__ == "__main__":
    main()
