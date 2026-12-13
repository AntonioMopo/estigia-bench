"""Talking to the CM5 over SSH, with the user's own `ssh` (keys, keychain and ~/.ssh/config).

Everything here is deliberately LIGHT on the board: one short command per call, no
scans, no Python on the board. While a benchmark is running the app asks only for the
temperature, the running process and the last lines of the log (see `measuring`).

Test mode: if the environment variable ESTIGIA_MOCK_HOME points to a folder, commands
run locally with HOME set to that folder (a fake board) instead of going through SSH.
"""
import os
import shlex
import subprocess
from pathlib import Path

MOCK_HOME = os.environ.get("ESTIGIA_MOCK_HOME")
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            "-o", "ControlMaster=auto", "-o", "ControlPersist=10m",
            "-o", f"ControlPath={Path.home() / '.ssh'}/estigia-lab-%r@%h-%p"]


class Board:
    def __init__(self, host="estigia", bench_dir="~/Documents/estigia-bench-v1"):
        self.host = host
        self.bench_dir = bench_dir

    # -- low level ------------------------------------------------------- #
    def run(self, cmd: str, timeout: float = 20, input: str | None = None) -> tuple[int, str]:
        """Run a shell command on the board. Returns (exit code, stdout+stderr).
        `input` goes to the command's stdin (used once for the sudo password; never stored or logged)."""
        if MOCK_HOME:
            env = {**os.environ, "HOME": MOCK_HOME,
                   "PATH": f"{MOCK_HOME}/bin:{os.environ.get('PATH', '')}"}
            p = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True,
                               timeout=timeout, env=env, cwd=MOCK_HOME, input=input)
        else:
            p = subprocess.run(["ssh", *SSH_OPTS, self.host, cmd], capture_output=True,
                               text=True, timeout=timeout, input=input)
        return p.returncode, (p.stdout + p.stderr).strip()

    def pull(self, remote_path: str, local_dir: Path, timeout: float = 600) -> tuple[int, str]:
        """Copy a file or folder from the board to the Mac (scp -r)."""
        local_dir.mkdir(parents=True, exist_ok=True)
        if MOCK_HOME:
            src = Path(remote_path.replace("~", MOCK_HOME, 1))
            p = subprocess.run(["cp", "-R", str(src), str(local_dir)], capture_output=True, text=True)
        else:
            p = subprocess.run(["scp", *SSH_OPTS, "-r", f"{self.host}:{remote_path}", str(local_dir)],
                               capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()

    def push(self, local_path: Path, remote_dir: str, timeout: float = 600) -> tuple[int, str]:
        """Copy a file from the Mac to a folder on the board."""
        if MOCK_HOME:
            dst = Path(remote_dir.replace("~", MOCK_HOME, 1))
            dst.mkdir(parents=True, exist_ok=True)
            p = subprocess.run(["cp", str(local_path), str(dst)], capture_output=True, text=True)
        else:
            self.run(f"mkdir -p {remote_dir}")
            p = subprocess.run(["scp", *SSH_OPTS, str(local_path), f"{self.host}:{remote_dir}/"],
                               capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()

    # -- status (light) -------------------------------------------------- #
    def status(self) -> dict:
        """Everything the Board tab shows, in ONE ssh call (a few tiny commands)."""
        b = self.bench_dir
        cmd = (
            "echo '##host'; hostname; "
            "echo '##uptime'; cat /proc/uptime; cat /proc/loadavg; "
            "echo '##temp'; vcgencmd measure_temp 2>/dev/null; "
            "echo '##throttled'; vcgencmd get_throttled 2>/dev/null; "
            "echo '##mem'; grep -E 'MemTotal|MemAvailable' /proc/meminfo; "
            "echo '##disk'; df -h / | tail -1; "
            "echo '##bench'; pgrep -af '[b]ench.py run' | cut -c1-400; "
            "echo '##sweep'; pgrep -af '[r]ag_sweep.py' | cut -c1-300; "
            "echo '##waiting'; pgrep -af '[w]hile pgrep|[u]ntil grep' | cut -c1-300; "
            f"echo '##logs'; ls -t {b}/runs/*.log 2>/dev/null | head -3"
        )
        code, out = self.run(cmd)
        if code == 255 or "##host" not in out:
            return {"connected": False, "error": out[-300:]}
        sec = {}
        cur = None
        for line in out.splitlines():
            if line.startswith("##"):
                cur = line[2:]
                sec[cur] = []
            elif cur:
                sec[cur].append(line)
        st = {"connected": True, "host": (sec.get("host") or [""])[0]}
        up = sec.get("uptime", [])
        if up:
            st["uptime_h"] = round(float(up[0].split()[0]) / 3600, 1)
            if len(up) > 1:
                st["load"] = [float(x) for x in up[1].split()[:3]]
        t = "".join(sec.get("temp", []))
        st["temp_c"] = float(t.split("=")[1].split("'")[0]) if "=" in t else None
        th = "".join(sec.get("throttled", []))
        st["throttled"] = decode_throttled(th.split("=")[1]) if "=" in th else None
        mem = {l.split(":")[0]: int(l.split()[1]) // 1024 for l in sec.get("mem", []) if ":" in l}
        st["ram_total_mb"], st["ram_free_mb"] = mem.get("MemTotal"), mem.get("MemAvailable")
        d = (sec.get("disk") or [""])[0].split()
        st["disk"] = {"size": d[1], "used": d[2], "free": d[3], "pct": d[4]} if len(d) >= 5 else None
        st["running"] = [parse_bench_cmd(l) for l in sec.get("bench", []) if l.strip()]
        st["sweep_running"] = bool([l for l in sec.get("sweep", []) if l.strip()])
        st["queue_waiting"] = bool([l for l in sec.get("waiting", []) if l.strip()])
        st["logs"] = [l for l in sec.get("logs", []) if l.strip()]
        st["measuring"] = bool(st["running"] or st["sweep_running"])
        return st

    def models(self) -> list[dict]:
        code, out = self.run("ollama list 2>/dev/null")
        rows = []
        for line in out.splitlines()[1:]:
            p = line.split()
            if len(p) >= 4:
                rows.append({"name": p[0], "size": f"{p[2]} {p[3]}", "modified": " ".join(p[4:])})
        return rows

    def log_tail(self, path: str, n: int = 400) -> list[str]:
        code, out = self.run(f"tail -n {int(n)} {rq(path)} 2>/dev/null")
        return out.splitlines() if code == 0 else []

    def remote_runs(self) -> list[dict]:
        """Run folders on the board with model, stage and status (only greps small meta.json)."""
        b = self.bench_dir
        cmd = (f"cd {b}/runs 2>/dev/null && for d in */; do d=${{d%/}}; "
               "s=$(grep -ho '\"status\": *\"[a-z_]*\"' \"$d/meta.json\" 2>/dev/null | head -1 | cut -d'\"' -f4); "
               "[ -z \"$s\" ] && [ -f \"$d/summary.csv\" ] && s=complete; "
               "echo \"$d|${s:-running?}\"; done")
        code, out = self.run(cmd, timeout=30)
        rows = []
        for line in out.splitlines():
            if "|" in line:
                name, status = line.rsplit("|", 1)
                rows.append({"name": name, "status": status})
        return sorted(rows, key=lambda r: r["name"], reverse=True)

    def remote_metas(self) -> list[dict]:
        """meta.json of every run folder on the board (one ssh call, ~5 KB per run)."""
        import json as _json
        cmd = (f"cd {self.bench_dir}/runs 2>/dev/null && for d in */; do d=${{d%/}}; [ -f \"$d/meta.json\" ] || continue; "
               "printf '\\n@@RUN %s\\n' \"$d\"; head -c 60000 \"$d/meta.json\"; "
               "[ -f \"$d/summary.json\" ] && printf '\\n@@SUMMARY\\n'; done")
        code, out = self.run(cmd, timeout=40)
        res = []
        for block in out.split("\n@@RUN ")[1:]:
            name, _, rest = block.partition("\n")
            has_summary = "\n@@SUMMARY" in rest
            try:
                meta = _json.loads(rest.split("\n@@SUMMARY")[0])
            except ValueError:
                meta = {}
            res.append({"name": name.strip(), "meta": meta, "has_summary": has_summary})
        return res

    def file_text(self, path: str, max_bytes: int = 200_000) -> str:
        code, out = self.run(f"head -c {max_bytes} {rq(path)} 2>/dev/null")
        return out if code == 0 else ""


def rq(path: str) -> str:
    """Quote a remote path but keep ~ working (shlex.quote would stop its expansion)."""
    if path.startswith("~/"):
        return '"$HOME/' + path[2:].replace('"', '\\"') + '"'
    return shlex.quote(path)


def decode_throttled(hexval: str) -> dict:
    """vcgencmd get_throttled bits -> words. Bits 0-3: happening now. Bits 16-19: since boot."""
    v = int(hexval, 16)
    names = {0: "under-voltage", 1: "frequency capped", 2: "throttled", 3: "soft temperature limit"}
    now = [n for b, n in names.items() if v & (1 << b)]
    past = [n for b, n in names.items() if v & (1 << (b + 16))]
    return {"raw": hexval, "now": now, "since_boot": past, "ok_now": not now}


def parse_bench_cmd(line: str) -> dict:
    """'1234 python bench.py run --model x --stage y ...' -> {pid, model, stage, plan, suites, think, note}."""
    parts = line.split(None, 1)
    out = {"pid": parts[0], "cmd": parts[1] if len(parts) > 1 else ""}
    try:
        toks = shlex.split(out["cmd"])
    except ValueError:
        toks = out["cmd"].split()
    keys = {"--model": "model", "--stage": "stage", "--plan": "plan", "--suites": "suites",
            "--think": "think", "--note": "note", "--ambient-c": "ambient_c"}
    for i, tok in enumerate(toks):
        if tok in keys and i + 1 < len(toks):
            out[keys[tok]] = tok if tok == "--note" and False else toks[i + 1]
    if "note" in out:          # the note is everything after --note until the next option
        i = toks.index("--note")
        rest = []
        for tok in toks[i + 1:]:
            if tok.startswith("--"):
                break
            rest.append(tok)
        out["note"] = " ".join(rest)
    return out
