"""Launch a queue script on the board from the app (Benchmarks → Launch on the board).

Flow:  preflight()  checks everything with ONE light ssh call and says what will be copied.
       launch()     copies the script + its plan files (+ any RAG document the board lacks),
                    then starts it detached as root, logging to runs/<script>.log.

The sudo password, if the board asks for one, goes once to sudo's stdin over ssh. It is
never written to disk, logged or kept in memory after the call.
"""
import re
import shlex
from pathlib import Path

import yaml

import summarize

NAME_OK = re.compile(r"^[A-Za-z0-9_.-]+\.sh$")
SEARCH_ROOT = Path.home() / "Desktop" / "PLUTON"


def mac_scripts(bench: Path) -> list[dict]:
    """Queue scripts in the bench folder on the Mac (any .sh with 'bench.py run' lines), newest first."""
    out = []
    for p in bench.glob("*.sh"):
        try:
            txt = p.read_text(encoding="utf-8")
        except OSError:
            continue
        if "bench.py run" in txt:
            items = summarize.parse_queue(txt, [])
            out.append({"name": p.name, "mtime": p.stat().st_mtime, "runs": len(items)})
    return sorted(out, key=lambda r: -r["mtime"])


def _plans(text: str) -> list[str]:
    return sorted({m for m in re.findall(r"--plan\s+(\S+)", text)})


def _docs(bench: Path, plan: str) -> list[str]:
    """RAG documents (paths relative to the bench folder) that a plan file needs on the board."""
    try:
        y = yaml.safe_load((bench / plan).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    docs = ((y.get("s12") or {}).get("documents") or {})
    return [v for v in docs.values() if isinstance(v, str)]


def _s12_fraction(bench: Path, plan: str | None) -> float:
    """Share of the full RAG bank a plan asks (a plan with fewer documents asks fewer questions)."""
    import csv
    try:
        y = yaml.safe_load((bench / (plan or "config.yaml")).read_text(encoding="utf-8")) or {}
        s12 = y.get("s12") or {}
        rows = list(csv.DictReader(open(bench / s12["bank_file"], encoding="utf-8")))
    except Exception:  # noqa: BLE001
        return 1.0
    col = "documento" if rows and "documento" in rows[0] else "document"
    docs_all = {r[col] for r in rows if r[col] != "cualquiera"}
    neg = sum(r[col] == "cualquiera" for r in rows)
    mine = set((s12.get("documents") or {}).keys()) & docs_all
    full = len(rows) - neg + neg * len(docs_all)
    part = sum(r[col] in mine for r in rows) + neg * len(mine)
    return part / full if full and mine else 1.0


def _find_on_mac(bench: Path, rel: str) -> Path | None:
    p = bench / rel
    if p.exists():
        return p
    hits = [h for h in SEARCH_ROOT.rglob(Path(rel).name) if "_to_delete" not in h.parts]
    return max(hits, key=lambda h: h.stat().st_mtime) if hits else None


def preflight(board, bench: Path, name: str, text: str, models_on_board: list[str]) -> dict:
    if not NAME_OK.match(name):
        return {"ok": False, "problems": ["Invalid script name."]}
    items = summarize.parse_queue(text, [])
    for it in items:
        frac = _s12_fraction(bench, it.get("plan"))
        it["expected_min"] = round(sum(summarize.expected_min(su, it.get("model", "")) * (frac if su.startswith("S12") else 1)
                                       for su in summarize.plan_suites(it.get("plan"), it.get("suites"))))
        it["model_ok"] = not models_on_board or it.get("model") in models_on_board
    problems = []
    if not items:
        problems.append("The script has no 'bench.py run' lines.")
    files = [{"what": "Queue script", "local": None, "remote": name, "action": "copy"}]
    docs = []
    for pl in _plans(text):
        lp = bench / pl
        files.append({"what": "Plan file", "local": str(lp), "remote": pl, "action": "copy" if lp.exists() else "missing"})
        if not lp.exists():
            problems.append(f"Plan file {pl} is not in {bench} on the Mac.")
        docs += [d for d in _docs(bench, pl) if d not in docs]

    # one light ssh call: which docs exist on the board, does sudo need a password, is the board busy
    b = board.bench_dir
    checks = " ".join(f"[ -f {shlex.quote(d)} ] && echo 'DOC_Y {d}' || echo 'DOC_N {d}';" for d in docs)
    code, out = board.run(f"cd {b} 2>/dev/null || {{ echo NO_BENCH; exit 0; }}; {checks} "
                          "sudo -n true 2>/dev/null && echo SUDO_NOPW; "
                          "pgrep -af '[b]ench.py run' | head -1 | sed 's/^/BUSY_RUN /'; "
                          "pgrep -af 'bash [A-Za-z0-9_.-]*[.]sh' | head -1 | sed 's/^/BUSY_SH /'", timeout=20)
    if code == 255:
        return {"ok": False, "problems": ["The board is not reachable."], "items": items}
    if "NO_BENCH" in out:
        problems.append(f"{b} does not exist on the board.")
    on_board = {l[6:] for l in out.splitlines() if l.startswith("DOC_Y ")}
    for d in docs:
        if d in on_board:
            files.append({"what": "RAG document", "local": None, "remote": d, "action": "on board"})
            continue
        lp = _find_on_mac(bench, d)
        files.append({"what": "RAG document", "local": str(lp) if lp else None, "remote": d,
                      "action": "copy" if lp else "missing", "mb": round(lp.stat().st_size / 1e6, 1) if lp else None})
        if not lp:
            problems.append(f"{Path(d).name} is not on the board and was not found under Desktop/PLUTON.")
    busy = next((l.split(" ", 1)[1] for l in out.splitlines() if l.startswith(("BUSY_RUN", "BUSY_SH"))), None)
    if busy:
        problems.append("The board is already running something. Wait until it ends (or stop it) before launching.")
    bad = sorted({it["model"] for it in items if not it["model_ok"]})
    if bad:
        problems.append("Model not downloaded on the board: " + ", ".join(bad))
    total = sum(it["expected_min"] for it in items)
    return {"ok": not problems, "problems": problems, "items": items, "files": files, "total_min": total,
            "needs_password": "SUDO_NOPW" not in out, "busy": busy, "log": f"runs/{Path(name).stem}.log"}


def launch(board, bench: Path, tmp_dir: Path, name: str, text: str, password: str | None,
           models_on_board: list[str]) -> dict:
    pre = preflight(board, bench, name, text, models_on_board)
    if not pre["ok"]:
        return {"ok": False, "error": " ".join(pre["problems"])}
    b = board.bench_dir
    tmp_dir.mkdir(parents=True, exist_ok=True)
    sp = tmp_dir / name
    sp.write_text(text, encoding="utf-8")
    copied = []
    for f in pre["files"]:
        if f["action"] != "copy":
            continue
        local = sp if f["what"] == "Queue script" else Path(f["local"])
        parent = str(Path(f["remote"]).parent)
        dest = b if parent == "." else f"{b}/{parent}"
        code, out = board.push(local, dest, timeout=900)
        if code != 0:
            return {"ok": False, "error": f"Could not copy {f['remote']}: {out[-300:]}"}
        copied.append(f["remote"])
    log = pre["log"]
    inner = f"setsid nohup bash {name} > {log} 2>&1 < /dev/null & P=$!; sleep 3; kill -0 $P 2>/dev/null && echo LAUNCHED_OK"
    cmd = f"cd {b} && sudo -S -p '' bash -c {shlex.quote(inner)}"
    code, out = board.run(cmd, timeout=40, input=(password + "\n") if password else "")
    if "LAUNCHED_OK" in out:
        return {"ok": True, "copied": copied, "log": log, "total_min": pre["total_min"]}
    if "incorrect password" in out or "no password was provided" in out or "a password is required" in out:
        return {"ok": False, "error": "Wrong board password (nothing was started)."}
    return {"ok": False, "error": "The queue did not start: " + out[-400:]}
