"""Regenerate the sibling agent-followup.svg with Python 3 (stdlib only)."""

from html import escape
from pathlib import Path

parts = [
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 464" role="img" aria-labelledby="title desc">',
    '  <title id="title">How a voice follow-up reaches one device</title>',
    '  <desc id="desc">The agent addresses one device. The server checks the route and waits if busy. '
    'Capable Realtime devices play over WebRTC after readiness; other devices play over WebSocket. '
    'Both paths stay on the original device. A failed native attempt is not retried over WebSocket.</desc>',
    '  <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" '
    'markerHeight="6" orient="auto"><path d="M0 0L10 5L0 10Z" fill="#3656a3"/></marker></defs>',
    '  <rect width="720" height="464" rx="16" fill="#f3f5fc"/>',
    '  <g fill="none" stroke="#3656a3" stroke-width="2" marker-end="url(#arrow)">',
]
for path in ("M360 132V152", "M360 236V250H182V270", "M360 236V250H538V270"):
    parts.append(f'    <path d="{path}"/>')
parts.extend([
    '  </g>',
    '  <g font-family="system-ui, sans-serif" text-anchor="middle" fill="#172342" font-size="17">',
    '    <text x="360" y="42" font-size="25" font-weight="700">How a voice follow-up reaches one device</text>',
])


def box(x: int, y: int, width: int, height: int, fill: str, heading: str, *lines: str) -> None:
    center = x + width // 2
    parts.append(
        f'    <rect x="{x}" y="{y}" width="{width}" height="{height}" rx="9" fill="{fill}" stroke="#7787ac"/>'
    )
    parts.append(f'    <text x="{center}" y="{y + 29}" font-weight="700">{escape(heading)}</text>')
    for index, line in enumerate(lines):
        parts.append(f'    <text x="{center}" y="{y + 54 + index * 23}">{escape(line)}</text>')


box(132, 64, 456, 68, "white", "Agent", "Sends a voice reply addressed to one device")
box(132, 152, 456, 84, "white", "Vauxr server", "Checks the route and waits briefly if the device is busy")
box(20, 270, 324, 114, "#e7efff", "Device · native Realtime", "New or existing peer; wait for ready", "Play over WebRTC, then drain audio")
box(376, 270, 324, 114, "white", "Device · compatibility path", "Standard or older Realtime", "Play audio over WebSocket")
parts.extend([
    '    <text x="360" y="420" font-weight="700">Both paths stay on the addressed device.</text>',
    '    <text x="360" y="445">If native playback fails, the server does not retry over WebSocket.</text>',
    '  </g>',
    '</svg>',
])
Path(__file__).with_suffix(".svg").write_text("\n".join(parts) + "\n", encoding="utf-8")
