# Vauxr

![Open Protocol](https://img.shields.io/badge/protocol-Vauxr_1.0-8B5CF6?style=flat-square)
![PyPI](https://img.shields.io/pypi/v/vauxr?style=flat-square&color=8B5CF6)
![Docker Build](https://img.shields.io/github/actions/workflow/status/vauxr-ai/vauxr/publish.yml?branch=main&style=flat-square&label=docker%20build&color=8B5CF6)
![Docker Pulls](https://img.shields.io/docker/pulls/vauxr/vauxr?style=flat-square&logo=docker&color=8B5CF6)
![Latest Release](https://img.shields.io/github/v/release/vauxr-ai/vauxr?style=flat-square&include_prereleases&color=8B5CF6)

**An open-source, self-hosted voice gateway.** Connect browsers, ESP32 hardware, and custom clients to your AI agents over Pipeline (Wyoming STT/TTS) or Live WebRTC voice.


---

## Quick Start

Install Vauxr in an isolated Python 3.12+ environment (no `sudo` or Node.js required) and start the gateway:

```bash
curl -fsSL https://vauxr.ai/install.sh | sh
vauxr up
```

Open the built-in portal at `http://localhost:8080` and claim ownership with `vauxr owner claim`.

### Alternatives

**`uv` tool install:**

```bash
uv tool install 'vauxr[realtime]'
vauxr up
```

*(Use `uv tool install vauxr` for a lighter install without WebRTC extras.)*

**Docker:**

```bash
docker run -d --name vauxr \
  -p 127.0.0.1:8080:8080 -p 127.0.0.1:8765:8765 \
  -e REALTIME_ENABLED=0 \
  -v vauxr-config:/config -v vauxr-data:/data \
  vauxr/vauxr:latest
docker exec -it vauxr vauxr owner claim
```

*(Set `REALTIME_ENABLED=0` under bridge networking; use host networking when running WebRTC/ICE.)*

---

## CLI Reference

| Command | Purpose |
| --- | --- |
| `vauxr up [--log-level LEVEL]` | Install/start the background service (systemd / launchd) and wait for readiness |
| `vauxr down` | Stop the background service |
| `vauxr status` | Show service health, portal URL, registered devices, and active agent |
| `vauxr logs [-f] [--level LEVEL]` | Show or stream gateway logs, optionally filtered by minimum level |
| `vauxr serve [--log-level LEVEL]` | Run the gateway in the foreground |
| `vauxr update` | Upgrade to the latest release and restart the service |
| `vauxr owner` | Manage owner claim/authentication (`vauxr owner claim`) |

---

## Features

- **Pipeline & Live WebRTC:** Classic turn-based Wyoming STT/TTS over WebSocket or WebRTC, plus low-latency Live WebRTC sessions via Pipecat.
- **Multi-Agent Devices:** Route microphones and speakers across multiple agents with per-device overrides, enrollment, and role-based access.
- **Humans Voiceprint Recognition:** In-process ONNX speaker identification to recognize enrolled speakers and personalize agent context.
- **Built-In Web Portal:** Bundled management UI and browser Voice Assistant served directly on port `8080` with one-time owner claim and passkey/token auth.
- **OpenClaw & LangChain Agents:** Native integration with [OpenClaw](https://github.com/vauxr-ai/vauxr-openclaw), LangChain-compatible agents, or custom backends implementing the [Agent WebSocket Protocol](https://github.com/vauxr-ai/vauxr/blob/main/docs/site/api-transports.md#integration-websocket-agent).
- **Browser & Hardware SDKs:** Build web voice clients with [`@vauxr/sdk`](https://github.com/vauxr-ai/vauxr/blob/main/docs/site/browser-client.md) or flash ESP32 devices with `vauxr_client`.

---

## Documentation

- **Website & Guides:** [https://vauxr.ai](https://vauxr.ai)
- **Tutorial:** [First Control-Plane Success](https://github.com/vauxr-ai/vauxr/blob/main/docs/tutorial.md)
- **How-To Guides:** [Setup, Integration & Recovery](https://github.com/vauxr-ai/vauxr/blob/main/docs/how-to.md)
- **Configuration:** [Server & Speech Settings](https://github.com/vauxr-ai/vauxr/blob/main/docs/configuration.md)
- **API & Transports:** [HTTP API](https://github.com/vauxr-ai/vauxr/blob/main/docs/http-api.md) · [Interface Reference](https://github.com/vauxr-ai/vauxr/blob/main/docs/reference.md) · [Architecture](https://github.com/vauxr-ai/vauxr/blob/main/docs/site/architecture.md)
- **Full Documentation Index:** [Documentation Library](https://github.com/vauxr-ai/vauxr/blob/main/docs/README.md)

---

## License

Licensed under [AGPL-3.0](https://github.com/vauxr-ai/vauxr/blob/main/LICENSE). If you run a modified version as a network service, make its source available under the same license.
