"""Hatchling build hook to bundle prebuilt web-client/dist into wheels."""

from __future__ import annotations

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class WebClientBuildHook(BuildHookInterface):
    """Include web-client/dist as vauxr/_web_dist when already built."""

    def initialize(self, version: str, build_data: dict[str, object]) -> None:
        if self.target_name not in {"sdist", "wheel"}:
            return
        dist_dir = Path(self.root) / "web-client" / "dist"
        if not (dist_dir.is_dir() and (dist_dir / "index.html").is_file()):
            return
        force_include = build_data.setdefault("force_include", {})
        if isinstance(force_include, dict):
            # The release wheel is built from the sdist, not the checkout.
            destination = "web-client/dist" if self.target_name == "sdist" else "vauxr/_web_dist"
            force_include[str(dist_dir)] = destination
