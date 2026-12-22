"""Distribution of implemented Vauxr integration plugins."""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from aiohttp import web

def catalog() -> list[dict[str, str]]:
    return [
        {"id": "support", "name": "Vauxr Support", "distribution": "builtin"},
        {"id": "openclaw", "name": "OpenClaw"},
        {"id": "langchain", "name": "LangChain", "distribution": "bundled"},
    ]


def attach_plugins(
    app: web.Application,
    boundary: Callable[
        [Callable[[web.Request], Awaitable[web.StreamResponse]]],
        Callable[[web.Request], Awaitable[web.StreamResponse]],
    ],
) -> None:
    from vauxr.plugins.http import attach_plugin_routes
    from vauxr.plugins.settings import attach_plugin_settings

    attach_plugin_settings(app, boundary)
    attach_plugin_routes(app, boundary, catalog_fn=catalog)
