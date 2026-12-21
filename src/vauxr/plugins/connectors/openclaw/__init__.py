"""Bundled OpenClaw connector plugin package."""

from vauxr.plugins.connectors.openclaw.client import OpenClawClient
from vauxr.plugins.connectors.openclaw.plugin import (
    DOWNLOAD_PATH,
    MANIFEST,
    PACKAGE_FILENAME,
    PACKAGE_RESOURCE,
    REVISION,
    SOURCE_URL,
    OpenClawPluginAdapter,
    package,
    package_sha256,
    plugin,
)

__all__ = [
    "DOWNLOAD_PATH",
    "MANIFEST",
    "PACKAGE_FILENAME",
    "PACKAGE_RESOURCE",
    "REVISION",
    "SOURCE_URL",
    "OpenClawClient",
    "OpenClawPluginAdapter",
    "package",
    "package_sha256",
    "plugin",
]
