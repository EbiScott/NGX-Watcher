"""Entry point: `python -m ngx_watcher MODE` (or the `ngx-watcher` script).

Modes (each is one short-lived batch run - GitHub Actions supplies the
schedule):
  poll     drain Telegram commands, poll market + news, send real-time alerts
  digest   drain Telegram commands, send the end-of-day digest
  once     poll + digest printed to the console (local smoke test; default)

Flags:
  --mock   force synthetic market data regardless of .env
"""

import argparse
import asyncio
import logging
import sys


def main() -> None:
    parser = argparse.ArgumentParser(prog="ngx-watcher")
    parser.add_argument("mode", nargs="?", default="once",
                        choices=["poll", "digest", "once"],
                        help="which batch job to run (default: once)")
    parser.add_argument("--mock", action="store_true",
                        help="force mock market data")
    args = parser.parse_args()

    # Windows consoles can default to a legacy code page; alerts contain the
    # naira sign, so force UTF-8 (replace, never crash on a print).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    from ngx_watcher.config import Settings
    settings = Settings()
    if args.mock:
        settings.use_mock_data = True

    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    # httpx logs a line per request at INFO; keep it for DEBUG only.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    from ngx_watcher.app import App
    app = App(settings)
    try:
        asyncio.run(app.run(args.mode))
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
