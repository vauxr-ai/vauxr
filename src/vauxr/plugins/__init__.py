"""Distribution of implemented Vauxr integration plugins."""
from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from importlib.resources import files

from aiohttp import web

REVISION = "9b3b0f5fca46b536aa69d258c2ec161ad2698b2a"
PACKAGE = "openclaw-9b3b0f5f.tgz"


def package() -> bytes:
    return files(__package__).joinpath(PACKAGE).read_bytes()


def catalog() -> list[dict[str, str]]:
    return [{"id": "support", "name": "Vauxr Support", "distribution": "builtin"}, {
        "id": "openclaw", "name": "OpenClaw", "distribution": "archive", "revision": REVISION,
        "source": "https://github.com/vauxr-ai/vauxr-openclaw/tree/" + REVISION,
        "sha256": hashlib.sha256(package()).hexdigest(), "download": "/api/plugins/openclaw/package",
        "filename": "vauxr-openclaw-9b3b0f5f.tgz",
    }, {"id":"langchain", "name":"LangChain", "distribution":"bundled"}]


def attach_plugins(
    app: web.Application,
    boundary: Callable[[Callable[[web.Request], Awaitable[web.StreamResponse]]], Callable[[web.Request], Awaitable[web.StreamResponse]]],
) -> None:
    from vauxr.plugins.http import attach_plugin_routes
    from vauxr.plugins.settings import attach_plugin_settings

    attach_plugin_settings(app, boundary)
    attach_plugin_routes(app, boundary, catalog_fn=catalog, package_fn=package)
