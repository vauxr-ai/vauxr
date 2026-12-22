"""Bundled OpenClaw connector plugin package."""

from vauxr.plugins.connectors.openclaw.client import OpenClawClient
from vauxr.plugins.connectors.openclaw.plugin import (
    HOMEPAGE,
    MANIFEST,
    OpenClawPluginAdapter,
    plugin,
)

__all__ = [
    "HOMEPAGE",
    "MANIFEST",
    "OpenClawClient",
    "OpenClawPluginAdapter",
    "plugin",
]
