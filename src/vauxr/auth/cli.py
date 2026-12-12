"""Explicit local-console owner setup. Never invoked automatically at startup."""

import argparse
import sys

from vauxr.auth.service import get_store
from vauxr.auth.owner import OwnerAuth, OwnerError, configured_origin, environment_token, generate_token


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="vauxr owner",
        description="Local owner console; run as the server OS account",
    )
    parser.add_argument("command", choices=["generate-token", "claim", "recover"])
    args = parser.parse_args(argv)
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
        print("Enter this single-use claim code within 5 minutes in the trusted setup flow:")
        print(code)
    except (ValueError, OSError, OwnerError) as exc:
        message = str(exc) if isinstance(exc, (ValueError, OwnerError)) else "Owner storage unavailable"
        parser.exit(2, message + "\n")


if __name__ == "__main__":
    main()
