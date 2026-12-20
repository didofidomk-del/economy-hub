"""Windowless background server manager for Economy Hub Dashboard (127.0.0.1:8765)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
PID_FILE = DATA_DIR / "dashboard_server.pid"
LOG_FILE = DATA_DIR / "dashboard_server.log"
HOST = "127.0.0.1"
PORT = 8765
HEALTH_URL = f"http://{HOST}:{PORT}/api/health"
PYTHONW_DEFAULT = Path(r"C:\Users\minky\AppData\Local\Programs\Python\Python314\pythonw.exe")


def _pythonw_executable() -> str:
    if PYTHONW_DEFAULT.exists():
        return str(PYTHONW_DEFAULT)
    cand = Path(sys.executable).with_name("pythonw.exe")
    if cand.exists():
        return str(cand)
    return sys.executable


def is_healthy(timeout: float = 1.5) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(HEALTH_URL, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _read_pid() -> int | None:
    if not PID_FILE.exists():
        return None
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return None


def _kill_pid(pid: int | None) -> None:
    if not pid:
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        check=False,
    )


def _find_pids_on_port(port: int) -> set[int]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        raw = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            timeout=5,
        )
        out = raw.decode("mbcs", errors="ignore")
    except Exception:
        return set()
    pids: set[int] = set()
    needle = f":{port}"
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(needle) and parts[3].upper() == "LISTENING":
            try:
                pids.add(int(parts[4]))
            except ValueError:
                pass
    return pids


def start_server(wait_seconds: float = 12.0) -> bool:
    if is_healthy():
        print(f"ALREADY_RUNNING http://{HOST}:{PORT}")
        return True

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    src_str = str(ROOT / "src")
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src_str + (f";{existing_pp}" if existing_pp else "")
    env["ECONOMY_HUB_ROOT"] = str(ROOT)
    env["PYTHONUTF8"] = "1"

    pyw = _pythonw_executable()
    cmd = [
        pyw,
        "-m",
        "economy_hub.web",
        "--root",
        str(ROOT),
        "--host",
        HOST,
        "--port",
        str(PORT),
    ]

    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )

    with open(LOG_FILE, "a", encoding="utf-8") as log_fp:
        log_fp.write(f"\n=== Start Economy Hub Dashboard ({time.strftime('%Y-%m-%d %H:%M:%S')}) ===\n")
        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_fp,
            stderr=log_fp,
            creationflags=creationflags,
            close_fds=True,
        )

    PID_FILE.write_text(str(proc.pid), encoding="utf-8")

    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if is_healthy(timeout=1.0):
            print(f"STARTED pid={proc.pid} url=http://{HOST}:{PORT}")
            return True
        if proc.poll() is not None:
            print(f"FAILED exit_code={proc.returncode} log={LOG_FILE}")
            return False
        time.sleep(0.25)

    print(f"TIMEOUT waiting for http://{HOST}:{PORT} log={LOG_FILE}")
    return False


def stop_server() -> bool:
    killed: set[int] = set()
    saved = _read_pid()
    if saved:
        _kill_pid(saved)
        killed.add(saved)
    for pid in _find_pids_on_port(PORT):
        if pid not in killed:
            _kill_pid(pid)
            killed.add(pid)
    if PID_FILE.exists():
        try:
            PID_FILE.unlink()
        except OSError:
            pass
    time.sleep(0.4)
    print(f"STOPPED pids={sorted(killed)}")
    return not is_healthy(timeout=0.8)


def main() -> None:
    action = (sys.argv[1] if len(sys.argv) > 1 else "start").lower()
    if action == "start":
        ok = start_server()
        sys.exit(0 if ok else 1)
    if action == "stop":
        ok = stop_server()
        sys.exit(0 if ok else 1)
    if action == "restart":
        stop_server()
        ok = start_server()
        sys.exit(0 if ok else 1)
    if action == "status":
        alive = is_healthy()
        pid = _read_pid()
        print(f"RUNNING={alive} pid={pid} url=http://{HOST}:{PORT}")
        sys.exit(0 if alive else 1)
    print("Usage: server_control.py [start|stop|restart|status]")
    sys.exit(2)


if __name__ == "__main__":
    main()
