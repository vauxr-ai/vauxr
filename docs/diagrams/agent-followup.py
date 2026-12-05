"""Regenerate the sibling agent-followup.svg with Python 3 (stdlib only)."""

from html import escape
from pathlib import Path

nodes = [
    (24, 88, 218, "Admit follow-up", "Current agent and exact", "enrolled device socket"),
    (280, 88, 218, "Wait if busy", "Up to 30 seconds;", "then play only if idle"),
    (536, 88, 346, "Standard or legacy Realtime", "WebSocket PCM (0x02)", "End with follow-up listening"),
    (536, 220, 346, "Realtime + hello capability", "Cold: offer · Warm: reuse peer", "Ready → WebRTC speech → drain"),
    (24, 220, 474, "Stop instead of rerouting", "Lost route/socket, new prompt during listening hold,", "or hold expiry. No PCM retry after native failure."),
]
parts = [
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 906 340" role="img" aria-labelledby="title desc">',
    '  <title id="title">Asynchronous voice follow-up</title>',
    '  <desc id="desc">The current agent addresses one enrolled device. The server holds a busy device for up to 30 seconds. Standard and legacy Realtime use WebSocket PCM. Capable Realtime prepares a new or existing peer, waits for readiness, then speaks through WebRTC and waits for drain. Native failures do not retry through WebSocket PCM.</desc>',
    '  <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0L10 5L0 10Z" fill="#3656a3"/></marker></defs>',
    '  <rect width="906" height="340" rx="16" fill="#f3f5fc"/>',
    '  <g fill="none" stroke="#3656a3" stroke-width="2" marker-end="url(#arrow)">',
]
for path in ("M242 138H280", "M498 138H536", "M498 138H516V270H536", "M389 188V220"):
    parts.append(f'    <path d="{path}"/>')
parts += [
    '  </g>',
    '  <g font-family="system-ui, sans-serif" fill="#172342" font-size="15">',
    '    <text x="24" y="44" font-size="24" font-weight="700">A voice follow-up stays on the addressed device</text>',
]
for x, y, width, heading, *lines in nodes:
    parts.append(f'    <rect x="{x}" y="{y}" width="{width}" height="100" rx="8" fill="white" stroke="#7b8ab0"/>')
    parts.append(f'    <text x="{x + 24}" y="{y + 30}" font-weight="700">{escape(heading)}</text>')
    for index, line in enumerate(lines):
        parts.append(f'    <text x="{x + 24}" y="{y + 55 + 21 * index}">{escape(line)}</text>')
parts += ["  </g>", "</svg>"]
Path(__file__).with_suffix(".svg").write_text("\n".join(parts) + "\n", encoding="utf-8")
