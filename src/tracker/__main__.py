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

    url = args.url or "https://trendlyne.com/"
    login_interactive(url=url)
    return 0


def _cmd_discover(args: argparse.Namespace) -> int:
    """Discover all superstar investors from Trendlyne's index pages."""
    try:
        from tracker.scraper.discovery import discover_all_investors
    except ImportError:
        print("Playwright is not installed.")
        return 1

    print("Discovering all investors from Trendlyne (this opens a browser)...")
    cache = discover_all_investors()
    total = len(cache.individual) + len(cache.institutional) + len(cache.fii)
    print(f"\nDiscovery complete:")
    print(f"  Individual: {len(cache.individual)}")
    print(f"  Institutional: {len(cache.institutional)}")
    print(f"  FII: {len(cache.fii)}")
    print(f"  Total: {total}")
    print(f"\nCache saved. The server will use these as targets for collection.")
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
        help="URL to navigate to (defaults to Trendlyne homepage).",
    )

    # Discover subcommand
    subparsers.add_parser(
        "discover",
        help="Discover all superstar investors from Trendlyne index pages.",
    )

    # Detect whether a known subcommand was given. If not, fall back to
    # legacy serve behavior so `python -m tracker --config-path x` still works.
    raw = argv if argv is not None else sys.argv[1:]
    known_commands = {"serve", "login", "discover"}
    if raw and raw[0] in known_commands:
        args = parser.parse_args(raw)
        if args.command == "login":
            return _cmd_login(args)
        if args.command == "discover":
            return _cmd_discover(args)
        return _cmd_serve(args)

    # No subcommand: legacy behavior — parse as serve args directly.
    legacy_parser = argparse.ArgumentParser(prog="tracker")
    legacy_parser.add_argument("--host", default=DEFAULT_HOST)
    legacy_parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    legacy_parser.add_argument("--db-path", default="tracker.db")
    legacy_parser.add_argument("--config-path", default=None)
    args = legacy_parser.parse_args(raw)
    return _cmd_serve(args)


if __name__ == "__main__":
    raise SystemExit(main())
