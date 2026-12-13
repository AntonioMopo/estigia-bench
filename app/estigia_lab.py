#!/usr/bin/env python3
"""Estigia Lab: a small local web app to run and read estigia-bench on the CM5.

    python3 app/estigia_lab.py            # opens http://127.0.0.1:8765 in the browser

Only the Python standard library + PyYAML (already needed by the bench). It runs on the
Mac and talks to the board with the user's own `ssh` (host alias in app/config.json).

Light on the board by design: status is cached, and while a benchmark is running
("measuring") the app polls at most once a minute and refuses heavy actions.
"""
import json
import os
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
from summarize import BENCH  # noqa: E402
sys.path.insert(0, str(BENCH))
import summarize  # noqa: E402
import history  # noqa: E402
from board import Board  # noqa: E402

CFG_FILE = APP / "config.json"
DEFAULT_CFG = {"host": "estigia", "bench_dir": "~/Documents/estigia-bench-v1",
               "local_runs": "~/Desktop/PLUTON/runs", "port": 8765,
               "poll_s": 20, "poll_measuring_s": 60,
               "export_weights": None, "export_sections": None, "export_formats": ["pdf", "xlsx"]}
EDITABLE = {"host", "bench_dir", "local_runs", "poll_s", "poll_measuring_s",
            "export_weights", "export_sections", "export_formats"}


def cfg() -> dict:
    c = dict(DEFAULT_CFG)
    if CFG_FILE.exists():
        c.update(json.loads(CFG_FILE.read_text()))
    return c


C = cfg()
BOARD = Board(C["host"], C["bench_dir"])
LOCAL_RUNS = Path(os.environ.get("ESTIGIA_LOCAL_RUNS", C["local_runs"])).expanduser()
OUT = APP / "out"
_cache = {"status": (0, None), "live": (0, None), "models": (0, None)}
_temps: list = []          # (epoch, °C) collected from status calls, for the live chart
_lock = threading.Lock()


def apply_config(new: dict) -> dict:
    """Save the editable settings to app/config.json and apply them without restarting."""
    global C, BOARD, LOCAL_RUNS
    saved = json.loads(CFG_FILE.read_text()) if CFG_FILE.exists() else {}
    for k, v in new.items():
        if k not in EDITABLE:
            continue
        if k in ("poll_s", "poll_measuring_s"):
            v = max(10, min(600, int(v)))
        if k == "export_weights" and v is not None:
            v = {kk: max(0.0, float(vv)) for kk, vv in v.items()}
        saved[k] = v
    CFG_FILE.write_text(json.dumps(saved, indent=2))
    C = cfg()
    BOARD = Board(C["host"], C["bench_dir"])
    LOCAL_RUNS = Path(os.environ.get("ESTIGIA_LOCAL_RUNS", C["local_runs"])).expanduser()
    with _lock:
        for k in list(_cache):
            _cache[k] = (0, None)
    return C


def settings_info() -> dict:
    import export_report
    return {"config": C, "defaults": DEFAULT_CFG, "local_runs_resolved": str(LOCAL_RUNS),
            "weights_default": export_report.WEIGHTS, "sections": export_report.SECTIONS,
            "compare_keys": [{"key": k, "title": t, "better": b} for k, t, b in summarize.COMPARE_KEYS],
            "card_keys": [{"key": "speed", "title": "Writing speed"}, {"key": "ceiling", "title": "Use of the hardware"},
                          {"key": "prefill", "title": "Reading the question"}, {"key": "load", "title": "Cold model load"},
                          {"key": "pass", "title": "Satellite pass (all profiles)"}, {"key": "users", "title": "Several users at once"},
                          {"key": "heat", "title": "Heat under continuous use"}, {"key": "idle_power", "title": "Power at rest"},
                          {"key": "energy", "title": "Energy per pass"}, {"key": "rag", "title": "RAG: finds the evidence"}]}


def run_dir(name: str) -> Path:
    """A run folder inside the local runs folder (refuses anything else)."""
    d = (LOCAL_RUNS / name).resolve()
    if LOCAL_RUNS.resolve() not in d.parents or not (d / "summary.json").exists():
        raise FileNotFoundError(f"Run not found on the Mac: {name}")
    return d


def cached(key, ttl, fn):
    with _lock:
        t, v = _cache.get(key, (0, None))
        if v is not None and time.time() - t < ttl:
            return v
    v = fn()
    with _lock:
        _cache[key] = (time.time(), v)
    return v


def status():
    st0 = _cache["status"][1]
    ttl = C["poll_measuring_s"] if st0 and st0.get("measuring") else C["poll_s"]

    def fetch():
        st = BOARD.status()
        if st.get("connected") and st.get("temp_c") is not None:
            _temps.append((time.time(), st["temp_c"]))
            del _temps[:-720]                       # last ~12 h at 1/min
        return st
    return cached("status", ttl, fetch)


def scripts_alive(st) -> list[str]:
    code, out = BOARD.run("pgrep -af 'bash .*[.]sh' | grep -o '[A-Za-z0-9_.-]*[.]sh' | sort -u")
    return [l for l in out.splitlines() if l.endswith(".sh")]


def board_queue():
    """Every queue script alive on the board, each line marked done / running / pending by matching it to the
    run folders created after the script started (folder name = <date>_<board>_<backend>_<model>_<stage>)."""
    st = status()
    if not st.get("connected"):
        return {"connected": False}

    def fetch():
        b = C["bench_dir"]
        code, out = BOARD.run(
            "now=$(date +%s); for p in $(pgrep -f 'bash .*[.]sh'); do e=$(ps -o etimes= -p $p | tr -d ' '); "
            "[ -z \"$e\" ] && continue; s=$(date +%Y%m%d-%H%M -d @$((now-e))); "
            "for sh in $(tr '\\0' ' ' < /proc/$p/cmdline | grep -o '[A-Za-z0-9_.-]*[.]sh'); do echo \"$sh $s\"; done; done | sort -u")
        starts = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2:
                starts[parts[0]] = min(starts.get(parts[0], parts[1]), parts[1])
        runs = sorted(BOARD.remote_runs(), key=lambda r: r["name"])
        running = st["running"][0] if st.get("running") else None
        queues, used, t_acc = [], set(), 0.0
        lv = live()
        t_acc = lv.get("eta_run_min") or 0
        for sh, t0 in sorted(starts.items(), key=lambda x: x[1]):
            items = summarize.parse_queue(BOARD.file_text(f"{b}/{sh}", 20000), [])
            for it in items:
                tok = f"_{(it.get('model') or '').replace(':', '-').replace('/', '-')}_{it.get('stage') or ''}"
                match = next((r for r in runs if r["name"] >= t0 and r["name"].endswith(tok) and r["name"] not in used), None)
                it["run"] = match["name"] if match else None
                if match:
                    used.add(match["name"])
                    it["run_status"] = match["status"]
                    it["state"] = "done" if match["status"] in ("complete", "with_errors", "interrupted", "failed") else "running"
                elif running and running.get("model") == it.get("model") and running.get("stage") == it.get("stage"):
                    it["state"] = "running"
                else:
                    it["state"] = "pending"
                import launcher
                frac = launcher._s12_fraction(BENCH, it.get("plan"))
                dur = sum(summarize.expected_min(su, it.get("model", "")) * (frac if su.startswith("S12") else 1)
                          for su in summarize.plan_suites(it.get("plan"), it.get("suites")))
                it["expected_min"] = round(dur)
                if it["state"] == "running":
                    it["eta_end_min"] = lv.get("eta_run_min")
                elif it["state"] == "pending":
                    t_acc += dur
                    it["eta_end_min"] = round(t_acc)
            # a queue runs in order: anything before the last started line has already run
            last = max([i for i, it in enumerate(items) if it["state"] != "pending"] or [-1])
            for it in items[:last]:
                if it["state"] == "pending":
                    it["state"], it["eta_end_min"] = "done", None
                    t_acc -= it["expected_min"]
            if items:
                queues.append({"script": sh, "started": t0, "items": items})
        return {"connected": True, "measuring": st.get("measuring"), "queues": queues,
                "waiting": st.get("queue_waiting")}
    return cached("board_queue", C["poll_measuring_s"] if st.get("measuring") else C["poll_s"], fetch)


def live():
    st = status()
    if not st.get("connected"):
        return {"connected": False}

    def fetch():
        b = C["bench_dir"]
        logs = st.get("logs", [])
        active = logs[0] if logs else None
        lines = BOARD.log_tail(active, 600) if active else []
        summarize.learn_durations(lines)
        queue = []
        for sh in scripts_alive(st):
            log = f"{b}/runs/{sh[:-3]}.log"
            items = summarize.parse_queue(BOARD.file_text(f"{b}/{sh}", 20000),
                                          BOARD.log_tail(log, 2000) if log != active else lines)
            queue += [{**i, "script": sh} for i in items if i["state"] == "pending"]
        running = st["running"][0] if st.get("running") else None
        out = summarize.live(running, lines, queue)
        out.update({"connected": True, "measuring": st.get("measuring"), "active_log": active,
                    "sweep_running": st.get("sweep_running")})
        return out
    return cached("live", C["poll_measuring_s"] if st.get("measuring") else C["poll_s"], fetch)


def local_runs():
    rows = []
    if LOCAL_RUNS.exists():
        for d in sorted(LOCAL_RUNS.iterdir(), reverse=True):
            f = d / "summary.json"
            if f.exists():
                try:
                    m = json.loads(f.read_text(encoding="utf-8")).get("meta", {})
                except Exception:  # noqa: BLE001
                    continue
                rows.append({"name": d.name, "label": summarize.run_label(m), "status": m.get("status"),
                             "started": m.get("started"), "note": m.get("note"), "has_rag": (d / "s12_rag.jsonl").exists()})
    return rows


def build_dashboard(names):
    """Pedro's dashboard (dashboard.html from the bench) with the chosen runs embedded."""
    sys.path.insert(0, str(BENCH / "tools"))
    import re
    from build_dashboard import slim
    demo = [slim(json.loads((LOCAL_RUNS / n / "bundle.json").read_text(encoding="utf-8"))) for n in names
            if (LOCAL_RUNS / n / "bundle.json").exists()]
    html = (BENCH / "dashboard.html").read_text(encoding="utf-8")
    blob = json.dumps(demo, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = re.sub(r"/\*__DEMO__\*/.*?/\*__END__\*/", lambda m: f"/*__DEMO__*/{blob}/*__END__*/",
                  html, count=1, flags=re.S)
    OUT.mkdir(exist_ok=True)
    (OUT / "dashboard.html").write_text(html, encoding="utf-8")
    return {"ok": True, "runs": len(demo), "url": "/out/dashboard.html"}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (json.dumps(body, default=str) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "text" in ctype or "json" in ctype else ""))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in ("/", "/index.html"):
                return self._send(200, (APP / "static" / "index.html").read_bytes(), "text/html")
            if u.path.startswith("/static/") or u.path.startswith("/out/"):
                base = APP / ("static" if u.path.startswith("/static/") else "out")
                f = (base / u.path.split("/", 2)[2]).resolve()
                if base.resolve() not in f.parents or not f.exists():
                    return self._send(404, {"error": "not found"})
                ctype = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".pdf": "application/pdf",
                         ".svg": "image/svg+xml", ".webmanifest": "application/manifest+json", ".png": "image/png", ".ico": "image/x-icon",
                         ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}.get(f.suffix, "application/octet-stream")
                return self._send(200, f.read_bytes(), ctype)
            if u.path == "/api/status":
                return self._send(200, {**status(), "temps": _temps[-240:], "config": C})
            if u.path == "/api/models":
                st = status()
                return self._send(200, cached("models", 600 if st.get("measuring") else 60, BOARD.models))
            if u.path == "/api/live":
                return self._send(200, live())
            if u.path == "/api/runs/remote":
                return self._send(200, cached("remote_runs", 120, BOARD.remote_runs))
            if u.path == "/api/runs/local":
                return self._send(200, local_runs())
            if u.path == "/api/run":
                return self._send(200, summarize.readable(summarize.load_run(LOCAL_RUNS / q["name"])))
            if u.path == "/api/compare":
                names = [n for n in q.get("runs", "").split(",") if n]
                return self._send(200, summarize.compare([summarize.readable(summarize.load_run(LOCAL_RUNS / n))
                                                          for n in names]))
            if u.path == "/api/settings":
                return self._send(200, settings_info())
            if u.path == "/api/queue":
                return self._send(200, board_queue())
            if u.path == "/api/launch/scripts":
                import launcher
                return self._send(200, launcher.mac_scripts(BENCH))
            if u.path == "/api/history":
                st = status()
                remote = []
                if st.get("connected"):
                    try:
                        remote = cached("remote_metas", C["poll_measuring_s"] if st.get("measuring") else C["poll_s"],
                                        BOARD.remote_metas)
                    except Exception:  # noqa: BLE001  (history still works with the Mac copies only)
                        remote = []
                H = history.history(LOCAL_RUNS, remote)
                H["board_connected"] = bool(st.get("connected"))
                return self._send(200, H)
            if u.path == "/api/history/run":
                return self._send(200, history.run_detail(run_dir(q["name"])))
            if u.path == "/api/history/compare":
                return self._send(200, history.compare_two(run_dir(q["a"]), run_dir(q["b"])))
            if u.path == "/api/download":
                d = run_dir(q["name"])
                if q.get("suite"):
                    data, fname, ctype = history.suite_csv(d, q["suite"]), f"{d.name}__{q['suite']}.csv", "text/csv"
                else:
                    data, fname, ctype = history.zip_run(d), f"{d.name}.zip", "application/zip"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if u.path == "/api/rag":
                return self._send(200, summarize.rag_overview(LOCAL_RUNS))
            return self._send(404, {"error": "unknown"})
        except FileNotFoundError as e:
            return self._send(404, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"error": repr(e)})

    def do_POST(self):
        u = urlparse(self.path)
        try:
            body = self._json_body() if u.path != "/api/push" else {}
            measuring = bool(status().get("measuring"))
            if u.path == "/api/pull":
                name = body["name"]
                st_run = next((r for r in BOARD.remote_runs() if r["name"] == name), {})
                if st_run.get("status") not in ("complete", "with_errors", "interrupted"):
                    return self._send(409, {"error": "This run has not finished yet: copy it when it ends."})
                code, out = BOARD.pull(f"{C['bench_dir']}/runs/{name}", LOCAL_RUNS)
                _cache.pop("remote_runs", None)
                _cache.pop("remote_metas", None)
                return self._send(200 if code == 0 else 500, {"ok": code == 0, "output": out[-500:]})
            if u.path == "/api/exec":
                if measuring and not body.get("force"):
                    return self._send(409, {"error": "A benchmark is running: commands are blocked so they do not "
                                                     "disturb the measurement. Tick 'run anyway' for light commands."})
                code, out = BOARD.run(body["cmd"], timeout=float(body.get("timeout", 30)))
                return self._send(200, {"code": code, "output": out[-20000:]})
            if u.path == "/api/settings":
                apply_config(body)
                return self._send(200, settings_info())
            if u.path in ("/api/quit", "/api/restart"):
                self._send(200, {"ok": True})
                threading.Timer(0.3, lambda: SERVER.shutdown()).start()
                return
            if u.path == "/api/settings/test":
                host, bdir = body.get("host") or C["host"], body.get("bench_dir") or C["bench_dir"]
                if any(ch in host + bdir for ch in ";|&`$<>\n\"'"):
                    return self._send(400, {"error": "Invalid characters in the host or folder."})
                code, out = Board(host, bdir).run(f"hostname; cd {bdir} 2>/dev/null && test -f bench.py "
                                                  "&& echo BENCH_OK || echo BENCH_MISSING", timeout=15)
                ok = code == 0
                return self._send(200, {"ok": ok, "bench_found": "BENCH_OK" in out,
                                        "output": out.strip()[-300:]})
            if u.path == "/api/export":
                import export_report
                from datetime import datetime
                names = body.get("runs", [])
                base = OUT / f"estigia-report_{datetime.now():%Y%m%d-%H%M}"
                try:
                    r = export_report.export([LOCAL_RUNS / n for n in names], base,
                                             weights=body.get("weights") or C.get("export_weights"),
                                             sections=body.get("sections") or C.get("export_sections"),
                                             formats=body.get("formats") or C.get("export_formats") or ["pdf", "xlsx"])
                except ImportError as e:
                    return self._send(500, {"error": f"Missing Python package ({e.name}). Install once with: "
                                                     "pip install numpy pandas scipy matplotlib openpyxl"})
                return self._send(200, {"pdf": r.get("pdf") and "/out/" + Path(r["pdf"]).name,
                                        "xlsx": r.get("xlsx") and "/out/" + Path(r["xlsx"]).name, "best": r["best"]})
            if u.path in ("/api/launch/preflight", "/api/launch"):
                import launcher
                name = Path(body.get("name", "")).name
                text = body.get("text")
                if text is None:                       # a script saved on the Mac
                    sp = BENCH / name
                    if not launcher.NAME_OK.match(name) or not sp.exists():
                        return self._send(404, {"error": f"{name} is not in {BENCH}."})
                    text = sp.read_text(encoding="utf-8")
                models = [m["name"] for m in (cached("models", 60, BOARD.models) or [])]
                if u.path == "/api/launch/preflight":
                    return self._send(200, launcher.preflight(BOARD, BENCH, name, text, models))
                r = launcher.launch(BOARD, BENCH, OUT / "queue_scripts", name, text, body.get("password"), models)
                body.pop("password", None)
                for k in ("status", "board_queue", "live"):
                    _cache[k] = (0, None)
                return self._send(200 if r["ok"] else 409, r if r["ok"] else {"error": r["error"]})
            if u.path == "/api/dashboard":
                return self._send(200, build_dashboard(body.get("runs", [])))
            if u.path == "/api/push":
                if measuring:
                    return self._send(409, {"error": "A benchmark is running: uploads wait until it ends."})
                name = Path(self.headers.get("X-Filename", "upload.bin")).name
                n = int(self.headers.get("Content-Length") or 0)
                tmp = OUT / "uploads" / name
                tmp.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_bytes(self.rfile.read(n))
                dest = self.headers.get("X-Dest", f"{C['bench_dir']}/rag_docs")
                code, out = BOARD.push(tmp, dest)
                return self._send(200 if code == 0 else 500, {"ok": code == 0, "output": out[-500:], "dest": dest})
            return self._send(404, {"error": "unknown"})
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"error": repr(e)})


SERVER = None


def main():
    global SERVER
    port = int(C["port"])
    srv = SERVER = ThreadingHTTPServer(("127.0.0.1", port), H)
    url = f"http://127.0.0.1:{port}"
    print(f"Estigia Lab running at {url}  (Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
