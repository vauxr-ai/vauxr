"""Real application on an OS-assigned loopback socket; no live configuration."""

import argparse
import asyncio
import os
import signal
import socket
from unittest.mock import patch

from aiohttp import web


async def main() -> None:
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", int(os.environ.get("VAUXR_TEST_PORT", "0"))))
    listener.setblocking(False)
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    os.environ["OWNER_HTTP_ORIGIN"] = origin
    # Import only after fixing the exact owner authority.
    from vauxr.server import _cleanup, _startup, make_app

    app = make_app()
    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)
    runner = web.AppRunner(app, access_log=None)
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    try:
        await runner.setup()
        await web.SockSite(runner, listener).start()
        print(origin, flush=True)  # The only fixture output; never credentials.
        await stop.wait()
    finally:
        await runner.cleanup()
        listener.close()


async def unavailable_collector(_runtime: object, _raw: bytes) -> int:
    # Keep real serialized reports queued for the UI preview without opening a connection.
    return 503


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mock-telemetry", action="store_true")
    args = parser.parse_args()

    os.environ["VAUXR_TELEMETRY_ENABLED"] = "false"
    if args.mock_telemetry:
        with patch("vauxr.telemetry.runtime.Telemetry._http_send", unavailable_collector):
            os.environ.pop("VAUXR_TELEMETRY_ENABLED")
            asyncio.run(main())
    else:
        asyncio.run(main())
