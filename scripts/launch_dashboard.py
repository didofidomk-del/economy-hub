"""Launch Economy Hub dashboard silently via server_control and open browser."""
from __future__ import annotations

import webbrowser
from server_control import HOST, PORT, start_server


def main() -> int:
    start_server()
    webbrowser.open(f"http://{HOST}:{PORT}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
