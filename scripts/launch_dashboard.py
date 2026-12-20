"""Launch Economy Hub dashboard silently: reuse running server or start pythonw in background."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import webbrowser

HUB_ROOT = Path(__file__).resolve().parents[1]
URL = "http://127.0.0.1:8765/"
HEALTH_URL = URL + "api/health"


def _is_running() -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(HEALTH_URL, timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def main() -> int:
    if _is_running():
        webbrowser.open(URL)
        return 0

    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pythonw if pythonw.is_file() else Path(sys.executable))
    env = os.environ.copy()
    env["PYTHONPATH"] = str(HUB_ROOT / "src")
    env["ECONOMY_HUB_ROOT"] = str(HUB_ROOT)
    kwargs: dict[str, object] = {"env": env, "cwd": str(HUB_ROOT)}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
    subprocess.Popen([exe, "-m", "economy_hub.web", "--host", "127.0.0.1", "--port", "8765"], **kwargs)  # type: ignore[arg-type]

    for _ in range(30):
        time.sleep(0.15)
        if _is_running():
            break
    webbrowser.open(URL)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
