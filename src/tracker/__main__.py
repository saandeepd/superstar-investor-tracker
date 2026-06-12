"""Project entry point for the Superstar Investor Tracker.

Starts the local API server bound to the loopback interface, or opens an
interactive browser for Trendlyne login (``python -m tracker login``).
"""

from __future__ import annotations

import argparse
import sys

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def _cmd_serve(args: argparse.Namespace) -> int:
    """Start the local API server."""
    try:
        import uvicorn  # noqa: F401
    except ImportError:
        print(
            "uvicorn is not installed. Install dependencies with "
            "`pip install -e .[dev]`."
        )
        return 1

    from tracker.api import run

    run(
        host=args.host,
        port=args.port,
        db_path=args.db_path,
        config_path=args.config_path,
    )
    return 0


def _cmd_login(args: argparse.Namespace) -> int:
    """Open a headed browser for Trendlyne login (saves session to disk)."""
    try:
        from tracker.scraper.browser import login_interactive
    except ImportError:
        print(
            "Playwright is not installed. Install it with "
            "`pip install playwright && python -m playwright install chromium`."
        )
        return 1

    url = args.url or "https://trendlyne.com/account/login/"
    login_interactive(url=url)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tracker",
        description="Local-first Superstar Investor Tracker.",
    )
    subparsers = parser.add_subparsers(dest="command")

    # Default: serve (backwards-compatible — also runs when no subcommand given)
    serve_parser = subparsers.add_parser("serve", help="Start the API server.")
    serve_parser.add_argument("--host", default=DEFAULT_HOST)
    serve_parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve_parser.add_argument("--db-path", default="tracker.db")
    serve_parser.add_argument("--config-path", default=None)

    # Login subcommand
    login_parser = subparsers.add_parser(
        "login",
        help="Open a browser to log in to Trendlyne (saves session for scraping).",
    )
    login_parser.add_argument(
        "--url",
        default=None,
        help="URL to navigate to (defaults to Trendlyne login page).",
    )

    # For backwards compatibility: if no subcommand is given, treat all args
    # as the serve command.
    args = parser.parse_args(argv)

    if args.command == "login":
        return _cmd_login(args)

    if args.command == "serve":
        return _cmd_serve(args)

    # No subcommand: legacy behavior — parse as serve args.
    legacy_parser = argparse.ArgumentParser(prog="tracker")
    legacy_parser.add_argument("--host", default=DEFAULT_HOST)
    legacy_parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    legacy_parser.add_argument("--db-path", default="tracker.db")
    legacy_parser.add_argument("--config-path", default=None)
    args = legacy_parser.parse_args(argv)
    return _cmd_serve(args)


if __name__ == "__main__":
    raise SystemExit(main())
