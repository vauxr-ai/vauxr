"""Explicit local-console owner setup. Never invoked automatically at startup."""

from __future__ import annotations

import argparse
import sys

from vauxr.auth.owner import OwnerAuth, OwnerError, configured_origin, environment_token, generate_token
from vauxr.auth.service import get_store
from vauxr.cli import _style, render_logo


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for vauxr owner matching vauxr --help."""
    st = _style(sys.stdout)
    logo = render_logo(st)
    subtitle = "Local owner console; run as the server OS account"
    desc = f"{logo}\n{st.purple('Vauxr owner')} — {subtitle}" if logo else subtitle
    parser = argparse.ArgumentParser(
        prog="vauxr owner",
        description=desc,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    sub.add_parser(
        "generate-token",
        help="Generate a new random operator token",
    )
    sub.add_parser(
        "claim",
        help="Start first-time owner setup and print a single-use claim code",
    )
    sub.add_parser(
        "recover",
        help="Recover lost owner access with a single-use claim code",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if not raw_args:
        parser.print_help()
        return
    args = parser.parse_args(raw_args)
    if args.command is None:
        parser.print_help()
        return
    # Secrets must never enter redirected logs/files. No --force/stdout bypass.
    if not sys.stdout.isatty() or not sys.stdin.isatty():
        parser.exit(2, "An interactive private terminal is required; disable terminal/session recording.\n")
    try:
        if args.command == "generate-token":
            print(generate_token())
            return
        origin = configured_origin()
        service = OwnerAuth(get_store(), environment_token())
        # Do not reconcile environment here: only server startup can observe override removal.
        code = service.console_claim(recover=args.command == "recover")
        if origin.startswith("https://"):
            print(f"First establish browser-trusted HTTPS at {origin}; never bypass a certificate warning.")
        else:
            print(f"Use the intended LAN endpoint {origin}; HTTP exposes credentials to on-path LAN peers.")
        print("Enter this single-use claim code within 15 minutes in the trusted setup flow:")
        print(code)
    except (ValueError, OSError, OwnerError) as exc:
        message = str(exc) if isinstance(exc, (ValueError, OwnerError)) else "Owner storage unavailable"
        parser.exit(2, message + "\n")


if __name__ == "__main__":
    main()
