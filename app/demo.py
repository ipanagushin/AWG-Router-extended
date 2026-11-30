"""Локальный запуск панели на имитации сервера AWG."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from types import SimpleNamespace


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local AWG Router demo")
    parser.add_argument("--port", default=8080, type=int, help="Local HTTP port (default: 8080)")
    parser.add_argument("--data-dir", default=Path(__file__).resolve().parents[1] / "demo", type=Path,
                        help="Separate directory for demo data (default: demo/ in the checkout)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    data_dir = args.data_dir.resolve()
    fresh = not (data_dir / "state.json").exists()
    os.environ.update(DRY_RUN="1", DATA_DIR=str(data_dir), PANEL_HOST="127.0.0.1",
                      PANEL_PORT=str(args.port), PANEL_USERNAME="admin", PANEL_PASSWORD="demo", PANEL_PASSWORD_HASH="",
                      PANEL_BASE_PATH="", PANEL_PUBLIC_URL="",
                      PUBLIC_HOST="203.0.113.5", TLS_MODE="off")
    from .main import run
    from .api import auth, exits
    from .panel import store

    if not store.peek(lambda st: "demo-admin" in st.get("panel_accounts", {})):
        auth.create_account("demo-admin", "demo-admin")
    if fresh:
        exits.add_upstream(SimpleNamespace(json=lambda: {
            "name": "Demo reserve", "config": "socks5://203.0.113.20:1080", "quota_gb": 500,
            "rate_down": 150, "rate_up": 75,
        }))
    print(f"Demo: http://127.0.0.1:{args.port}/  admin / demo, demo-admin / demo-admin", flush=True)
    run()


if __name__ == "__main__":
    main()
