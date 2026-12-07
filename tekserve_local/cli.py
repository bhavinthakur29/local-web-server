"""Command-line entry: no arguments opens the GUI, `serve` runs headless (servers, SSH, scripts)."""

from __future__ import annotations

import argparse
import getpass
import os
import signal
import sys
from typing import List, Optional

from tekserve_local import __version__, qr
from tekserve_local.netinfo import lan_ip
from tekserve_local.server import ConfigError, ServerConfig, TekServer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tekserve-local",
        description="Share a folder on your local network with browsing, downloads and uploads.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="run without the GUI")
    serve.add_argument("directory", help="folder to share")
    serve.add_argument("-p", "--port", type=int, default=12000, help="port (default: 12000)")
    serve.add_argument("--host", default="0.0.0.0", help="address to bind (default: all interfaces)")
    serve.add_argument("--passcode", help="passcode (prefer the TEKSERVE_PASSCODE env var or the prompt)")
    serve.add_argument("--read-only", action="store_true", help="disable uploads")
    serve.add_argument("--allow-modify", action="store_true",
                       help="let signed-in users delete and rename files and empty folders")
    serve.add_argument("--https", action="store_true",
                       help="serve over HTTPS with a self-signed certificate (browsers warn once per device)")
    serve.add_argument("--qr", action="store_true", help="print a QR code of the address")
    serve.add_argument("--max-upload-mb", type=int, default=2048, help="per-file upload limit in MB, 0 = unlimited")
    return parser


def _resolve_passcode(args: argparse.Namespace) -> str:
    passcode = args.passcode or os.environ.get("TEKSERVE_PASSCODE") or ""
    if not passcode and sys.stdin is not None and sys.stdin.isatty():
        passcode = getpass.getpass("Passcode: ")
    return passcode.strip()


def _serve(args: argparse.Namespace) -> int:
    cfg = ServerConfig(
        directory=os.path.abspath(args.directory),
        port=args.port,
        passcode=_resolve_passcode(args),
        host=args.host,
        allow_uploads=not args.read_only,
        allow_modify=args.allow_modify,
        max_upload_mb=args.max_upload_mb,
        https=args.https,
    )
    try:
        server = TekServer(cfg)
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Error: cannot listen on {cfg.host}:{cfg.port} ({exc.strerror or exc})", file=sys.stderr)
        return 2

    def _terminate(signum, frame):  # let SIGTERM (systemd, docker, kill) shut down cleanly
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, _terminate)
    except (ValueError, OSError):
        pass

    host = lan_ip() if cfg.host in ("0.0.0.0", "") else cfg.host
    modes = ["read-only" if args.read_only else f"uploads on (limit {cfg.max_upload_mb or 'none'} MB)"]
    if cfg.allow_modify:
        modes.append("delete/rename on")
    url = f"{server.scheme}://{host}:{server.port}/"
    print(f"Sharing {server.ctx.root}\nURL: {url}  [{', '.join(modes)}]", flush=True)
    if server.certificate:
        print(f"HTTPS certificate SHA-256: {server.certificate.fingerprint}", flush=True)
    if args.qr:
        try:
            print(qr.terminal_text(url), flush=True)
        except (qr.QrError, UnicodeEncodeError) as exc:
            print(f"(QR code unavailable: {exc})", file=sys.stderr)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "serve":
        return _serve(args)
    try:
        from tekserve_local.gui import run_gui
    except ImportError as exc:
        print(
            f"The GUI needs Tkinter and customtkinter ({exc}).\n"
            "Install them (Linux: sudo apt install python3-tk; then pip install -r requirements.txt) "
            "or run headless:  python -m tekserve_local serve <folder>",
            file=sys.stderr,
        )
        return 1
    run_gui()
    return 0
