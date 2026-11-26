"""Command-line interface for PinPitch (`pinpitch serve`, `pinpitch scout`, `pinpitch export`)."""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from pinpitch import __version__
from pinpitch.ai import AIEngine
from pinpitch.config import AppConfig
from pinpitch.models import ScoutRequest
from pinpitch.pipeline import PinPitchPipeline
from pinpitch.server import create_app
from pinpitch.storage import Storage


def _find_open_port(host: str, preferred: int) -> int:
    for port in range(preferred, preferred + 25):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex((host, port)) != 0:
                return port
    return preferred


def cmd_serve(args: argparse.Namespace) -> int:
    config = AppConfig.load()
    host = args.host or config.host
    port = _find_open_port(host, args.port or config.port)
    url = f"http://{host}:{port}"

    print(f"PinPitch v{__version__} — {url}")
    print(f"Database: {config.db_path}")
    print("Press Ctrl+C to stop.")

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    app = create_app()
    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0


def cmd_scout(args: argparse.Namespace) -> int:
    config = AppConfig.load()
    storage = Storage(config.db_path)
    ai_engine = AIEngine(config)
    pipeline = PinPitchPipeline(config, storage, ai_engine)

    source = args.source if args.source != "auto" else config.default_map_source
    req = ScoutRequest(
        query=args.query,
        location=args.location,
        lat=args.lat,
        lng=args.lng,
        radius_km=args.radius,
        limit=args.limit,
        source=source,  # type: ignore[arg-type]
        headless=not args.headed,
        crawl_websites=not args.no_crawl,
        draft_emails=not args.no_draft,
        workers=args.workers,
        preset_id=args.preset,
    )

    print(
        f"Scouting '{req.query}' ({req.location or 'global'}) via {req.source} "
        f"[limit={req.limit}, crawl={req.crawl_websites}, draft={req.draft_emails}]..."
    )
    leads = pipeline.run_scout_sync(req)
    if pipeline.last_error:
        print(f"Error: {pipeline.last_error}", file=sys.stderr)
        return 1

    print(
        f"Completed: {len(leads)} leads processed "
        f"(enriched={pipeline.run_stats['enriched']}, drafted={pipeline.run_stats['drafted']})."
    )

    if args.output:
        out_path = Path(args.output)
        if out_path.suffix.lower() == ".json":
            out_path.write_text(storage.export_json(), encoding="utf-8")
        else:
            out_path.write_text(storage.export_csv(), encoding="utf-8")
        print(f"Exported to {out_path}")

    return 0


def cmd_export(args: argparse.Namespace) -> int:
    config = AppConfig.load()
    storage = Storage(config.db_path)
    content = storage.export_json() if args.format == "json" else storage.export_csv()

    if args.output:
        out_path = Path(args.output)
        out_path.write_text(content, encoding="utf-8")
        print(f"Exported {storage.get_stats()['total']} leads to {out_path}")
    else:
        sys.stdout.write(content)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pinpitch",
        description="PinPitch — Drop a pin, craft a pitch. Google Maps lead extractor & AI cold email drafter.",
    )
    parser.add_argument("--version", action="version", version=f"pinpitch {__version__}")
    sub = parser.add_subparsers(dest="command")

    # serve
    p_serve = sub.add_parser("serve", help="Start the local PinPitch web workspace (default)")
    p_serve.add_argument("--host", default="", help="Bind host (default: 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=0, help="Bind port (default: 8000)")
    p_serve.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")

    # scout
    p_scout = sub.add_parser("scout", help="Extract leads and draft AI cold emails from the CLI")
    p_scout.add_argument("query", help="Search query (e.g., 'Architecture Studio' or 'Dental Clinic')")
    p_scout.add_argument("--location", "-l", default="", help="Target city or region (e.g., 'Austin, TX' or 'London')")
    p_scout.add_argument("--lat", type=float, default=None, help="Center latitude")
    p_scout.add_argument("--lng", type=float, default=None, help="Center longitude")
    p_scout.add_argument("--radius", type=float, default=10.0, help="Search radius in km (default: 10)")
    p_scout.add_argument("--limit", "-n", type=int, default=20, help="Max leads to extract (default: 20)")
    p_scout.add_argument(
        "--source",
        choices=["auto", "places_api", "playwright"],
        default="auto",
        help="Map source provider (default: auto)",
    )
    p_scout.add_argument("--headed", action="store_true", help="Run Playwright browser in visible window")
    p_scout.add_argument("--no-crawl", action="store_true", help="Skip website crawling")
    p_scout.add_argument("--no-draft", action="store_true", help="Skip AI email drafting")
    p_scout.add_argument("--workers", type=int, default=4, help="Parallel enrichment workers (default: 4)")
    p_scout.add_argument("--preset", default="", help="Optional market preset ID (e.g., 'global_smb')")
    p_scout.add_argument("--output", "-o", default="", help="Optional output file path (.csv or .json)")

    # export
    p_export = sub.add_parser("export", help="Export saved leads to CSV or JSON")
    p_export.add_argument("--format", "-f", choices=["csv", "json"], default="csv")
    p_export.add_argument("--output", "-o", default="", help="Output file path (prints to stdout if omitted)")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "scout":
        return cmd_scout(args)
    if args.command == "export":
        return cmd_export(args)

    # Default to `serve` when invoked with no subcommand
    if args.command is None:
        serve_args = argparse.Namespace(host="", port=0, no_browser=False)
        return cmd_serve(serve_args)
    return cmd_serve(args)


if __name__ == "__main__":
    raise SystemExit(main())
