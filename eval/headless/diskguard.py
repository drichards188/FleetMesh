"""A guard against filling the disk or the memory under heavy work.

Why it exists: on 2026-12-05 two batches of headless runs wrote raw audit logs of up to 4.7 GB a
run, the WSL virtual disk grew to 371 GB, the Windows drive that holds it reached 100%, and WSL
restarted twice. A file deleted inside WSL frees room inside the virtual disk but does not shrink
it, so what matters is the room left before the virtual disk has to grow again, and the room the
Windows drive has for that growth.

    python eval/headless/diskguard.py            print the state; exit 1 when under a limit
    python eval/headless/diskguard.py --hook     a Claude Code PreToolUse hook: reads the tool call
                                                 on stdin, exits 2 for heavy work when under a limit

The batch runner calls `check()` before it starts each run and `compress()` when a run ends.
Standard library only, and no import of the package, so the hook starts fast and works anywhere.

Limits (environment):
    FLEETMESH_DISK_MIN_HEADROOM_GB   least room to write, default 40
    FLEETMESH_MEM_MIN_AVAILABLE_GB   least memory available, default 4
    FLEETMESH_VHDX                   the WSL virtual disk's path, when it is not found
    FLEETMESH_DISKGUARD=off          no checks (compress still runs)
"""

from __future__ import annotations

import glob
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

GB = 1 << 30
VHDX_GLOBS = ("/mnt/c/Users/*/AppData/Local/wsl/*/ext4.vhdx",
              "/mnt/c/Users/*/AppData/Local/Packages/*/LocalState/ext4.vhdx")
RAW_LOGS = ("audit.jsonl", "truth.jsonl")
# what the hook holds back when a limit is crossed: builds, test suites, headless runs, new agents
HEAVY = re.compile(r"\bcargo\s+(build|test|check|clippy|run|bench|install)\b|eval\.headless\.(run|batch)|"
                   r"\bmake\s+(headless|check|setup|start|up|build)\b|\bpytest\b|\bwaf\b|\bnpm\s+(ci|install|run)\b")


def _env_gb(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _vhdx(used: int) -> Path | None:
    """The virtual disk this WSL runs on: the named one, else the only candidate at least as large
    as what is in use here (another distribution's disk is smaller or absent)."""
    named = os.environ.get("FLEETMESH_VHDX")
    if named:
        return Path(named) if Path(named).exists() else None
    found = []
    for g in VHDX_GLOBS:
        for p in glob.glob(g):
            try:
                if os.path.getsize(p) >= 0.9 * used:
                    found.append(Path(p))
            except OSError:
                pass
    return found[0] if len(found) == 1 else None


def status(root: str = "/") -> dict[str, Any]:
    """The room there is, in GB. `headroom_gb` is what can still be written: the free space in the
    filesystem, and under WSL no more than the room inside the virtual disk plus what the Windows
    drive can give it."""
    du = shutil.disk_usage(root)
    out: dict[str, Any] = {"used_gb": du.used / GB, "free_gb": du.free / GB, "vhdx": None, "vhdx_gb": None,
                           "host_free_gb": None, "headroom_gb": du.free / GB, "mem_available_gb": None}
    vhdx = _vhdx(du.used)
    if vhdx is not None:
        try:
            size = os.path.getsize(vhdx)
            host_free = shutil.disk_usage(vhdx.parent).free
            out.update(vhdx=str(vhdx), vhdx_gb=size / GB, host_free_gb=host_free / GB,
                       headroom_gb=min(du.free, max(0, size - du.used) + host_free) / GB)
        except OSError:
            pass
    elif os.path.isdir("/mnt/c"):
        # WSL, virtual disk not identified: the Windows drive's free space is the safe bound
        try:
            host_free = shutil.disk_usage("/mnt/c").free
            out.update(host_free_gb=host_free / GB, headroom_gb=min(du.free, host_free) / GB)
        except OSError:
            pass
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                out["mem_available_gb"] = int(line.split()[1]) * 1024 / GB
    except OSError:
        pass
    return out


def check(root: str = "/") -> tuple[bool, str]:
    """(ok, one line saying why). Never raises: a guard that cannot look says so and lets work go on."""
    if os.environ.get("FLEETMESH_DISKGUARD", "").lower() == "off":
        return True, "disk guard off (FLEETMESH_DISKGUARD=off)"
    try:
        s = status(root)
    except OSError as e:
        return True, f"disk guard could not look ({e})"
    need = _env_gb("FLEETMESH_DISK_MIN_HEADROOM_GB", 40)
    need_mem = _env_gb("FLEETMESH_MEM_MIN_AVAILABLE_GB", 4)
    line = describe(s)
    if s["headroom_gb"] < need:
        return False, (f"disk: {s['headroom_gb']:.0f} GB of room left, under the {need:.0f} GB limit ({line}). "
                       "Free space before more heavy work: delete or compress run logs under logs/headless, "
                       "remove merged worktrees and their target/, then compact the WSL virtual disk from Windows.")
    if s["mem_available_gb"] is not None and s["mem_available_gb"] < need_mem:
        return False, (f"memory: {s['mem_available_gb']:.1f} GB available, under the {need_mem:.0f} GB limit. "
                       "Wait for running builds and batches to finish, or run fewer at a time.")
    return True, line


def describe(s: dict[str, Any]) -> str:
    parts = [f"{s['used_gb']:.0f} GB used here", f"{s['headroom_gb']:.0f} GB of room to write"]
    if s["vhdx_gb"] is not None:
        parts.append(f"virtual disk {s['vhdx_gb']:.0f} GB, its Windows drive {s['host_free_gb']:.0f} GB free")
    elif s["host_free_gb"] is not None:
        parts.append(f"Windows drive {s['host_free_gb']:.0f} GB free")
    if s["mem_available_gb"] is not None:
        parts.append(f"memory {s['mem_available_gb']:.0f} GB available")
    return "; ".join(parts)


def compress(run_dir: Path | str, names: tuple[str, ...] = RAW_LOGS, min_bytes: int = 1 << 20) -> list[str]:
    """Gzip a finished run's raw logs in place (`<name>.gz`, which eval.measure reads). A run's audit
    log is mostly repeated check inputs and shrinks about tenfold. Returns the names compressed."""
    done = []
    pigz = shutil.which("pigz")
    for name in names:
        p = Path(run_dir) / name
        try:
            if not p.is_file() or p.stat().st_size < min_bytes:
                continue
            if pigz:
                subprocess.run([pigz, "-6", "-p", "4", "-n", "-f", str(p)], check=True)
            else:
                tmp = p.with_name(name + ".gz.tmp")
                with open(p, "rb") as src, open(tmp, "wb") as raw, \
                        gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=6, mtime=0) as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                os.replace(tmp, p.with_name(name + ".gz"))
                p.unlink()
            done.append(name)
        except (OSError, subprocess.CalledProcessError) as e:
            print(f"warning: could not compress {p}: {e}", file=sys.stderr)
    return done


def hook() -> int:
    """PreToolUse: let everything through while there is room; under a limit, hold back heavy shell
    commands and new agents (exit 2 shows the reason to the model) and let cleanup go on."""
    try:
        call = json.load(sys.stdin)
    except ValueError:
        return 0
    tool = call.get("tool_name")
    heavy = tool in ("Agent", "Task", "Workflow")
    if tool == "Bash":
        heavy = bool(HEAVY.search(str((call.get("tool_input") or {}).get("command", ""))))
    if not heavy:
        return 0
    ok, why = check()
    if ok:
        return 0
    print(f"Held by the disk guard (eval/headless/diskguard.py). {why}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--hook" in argv:
        return hook()
    ok, why = check()
    print(("ok: " if ok else "LOW: ") + why)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
