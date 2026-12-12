# Vauxr

![Open Protocol](https://img.shields.io/badge/protocol-Vauxr_1.0-8B5CF6?style=flat-square)
![Docker Build](https://img.shields.io/github/actions/workflow/status/vauxr-ai/vauxr/publish.yml?branch=main&style=flat-square&label=docker%20build&color=8B5CF6)
![Docker Pulls](https://img.shields.io/docker/pulls/vauxr/vauxr?style=flat-square&logo=docker&color=8B5CF6)
![Latest Release](https://img.shields.io/github/v/release/vauxr-ai/vauxr?style=flat-square&include_prereleases&color=8B5CF6)
![Last Commit](https://img.shields.io/github/last-commit/vauxr-ai/vauxr/develop?style=flat-square&color=8B5CF6)

**An open-source, self-hosted voice assistant platform.** Connect microphones and
speakers to your agent. Connect your own Wyoming speech recognition and speech
synthesis services for Pipeline voice. OpenClaw is supported through the
[vauxr-openclaw plugin](https://github.com/vauxr-ai/vauxr-openclaw).

`Microphone → Vauxr → speech recognition → agent → speech synthesis → speaker`

## Documentation

| I want to… | Start here |
| --- | --- |
| Learn the system | [First control-plane success](docs/tutorial.md) |
| Complete a task | [Setup, integration and recovery guides](docs/how-to.md) |
| Look up a contract | [HTTP API](docs/http-api.md), [interface reference](docs/reference.md), [configuration](docs/configuration.md) |
| Understand design decisions | [Architecture](docs/site/architecture.md) |

Building a browser voice device with `@vauxr/sdk`? Start with the [browser client guide](docs/site/browser-client.md).

Browse the [documentation library](docs/README.md) for all paths.

## Quick Start

Install Vauxr with a single command (no `sudo` or Node.js required; installs into
an isolated Python 3.12+ environment at `~/.local/share/vauxr/venv`):

```bash
curl -fsSL https://vauxr.ai/install.sh | sh
vauxr up
```

Useful lifecycle commands: `vauxr status`, `vauxr logs -f`, `vauxr owner claim`,
`vauxr update`, and `vauxr down`. Pass `--lite` to `install.sh` to skip WebRTC
extras, or `--uninstall` to remove the binary and virtual environment while keeping
your config and data.

### From a source checkout (development)

**Before starting:** install Python 3.12, Node.js 22 and Git. Run commands from
the repository root. Ports 8080 and 8765 must be free. The native path needs no
Docker or environment file. It starts the gateway and owner portal; a voice turn also
needs your own STT/TTS services and an agent. See the [tutorial](docs/tutorial.md).

1. Clone the repo:

```bash
git clone https://github.com/vauxr-ai/vauxr.git
cd vauxr
```

2. Install the gateway with WebRTC support and build the owner portal:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[realtime]'
.venv/bin/python -m nltk.downloader punkt punkt_tab
npm ci
npm run build -w web-client
```

3. Start Vauxr in the foreground from the repository root:

```bash
.venv/bin/vauxr serve
```

4. Open [http://localhost:8080](http://localhost:8080). In another terminal,
   run the owner claim command from the repository root:

```bash
.venv/bin/vauxr owner claim
```

Enter the one-time code in the browser, save the generated operator token in a
password manager, acknowledge that save, and then log in. No auth token or
`.env` file is required to start Vauxr. Legacy `DEVICE_TOKEN` grants no access.

Vauxr enables WebRTC by default for capable clients. With no configuration, the
trusted origin is `http://localhost:8080`; its local IPv4 address is selected
for ICE. For a physical device or remote browser, set `owner.origin` in
[`config.json`](docs/configuration.md#server-settings-and-pairing) to the
exact reachable HTTP or HTTPS origin. If it resolves to a local IPv4 interface,
Vauxr uses that address for ICE. Otherwise set `realtime.host` explicitly; a native client can fall back to WebSocket when no usable ICE host is found.
In the browser Voice Assistant, choose Pipeline with WebSocket or WebRTC;
Live requires WebRTC. See [browser voice modes](docs/site/browser-client.md#in-the-voice-assistant).

### Speech and agents

No speech model is downloaded or started by the native install. Pipeline voice
uses Wyoming endpoints, initially `tcp://127.0.0.1:10300` for STT and
`tcp://127.0.0.1:10200` for TTS. Start compatible services yourself or configure
their actual endpoints and voices in the owner portal. A listed provider does
not mean that service is running. Then connect an agent such as OpenClaw; see
[speech configuration](docs/configuration.md#speech-providers-and-selections) and
[agent setup](docs/how-to.md#connecting-to-openclaw). This is a control-plane
quick start until those external services are connected.

### Optional Docker deployment

Build and run the gateway directly with Docker from the repository root.
The default image includes WebRTC (Pipecat/aiortc) and ACME. For bridge
networking, disable WebRTC: publishing the HTTP and WebSocket ports does not
publish aiortc's dynamic ICE UDP ports ([#128](https://github.com/vauxr-ai/vauxr/issues/128)).
For a smaller image without WebRTC, add `--build-arg VAUXR_EXTRAS=acme` to the build.

```bash
docker build -t vauxr:local .
docker run -d --name vauxr \
  -p 127.0.0.1:8080:8080 -p 127.0.0.1:8765:8765 \
  -e REALTIME_ENABLED=0 -e VAUXR_CONFIG_DIR=/config -v vauxr-config:/config -v vauxr-data:/data vauxr:local
docker exec -it vauxr vauxr owner claim
```

The named volumes keep configuration and state across container replacement. If you already have
`config.json`, set `realtime.enabled` to `false` for bridge networking;
the saved setting overrides the environment variable. See
[storage initialization](docs/how-to.md#automatic-storage-initialization) for
existing bind mounts. The image does not start speech services. Configure
Wyoming endpoints reachable **from the container**; container loopback is not
the Docker host. When switching back to native Python, stop the container
first, reuse or restore its configuration and data with permissions for your native user, and
update saved speech endpoints and `realtime.enabled` as needed.

For a browser on another machine, configure its [exact owner origin](docs/how-to.md#browser-on-another-machine-or-address)
first. See [HTTPS/proxy setup](docs/how-to.md#optional-https-and-proxy),
[OpenClaw enrollment](docs/how-to.md#connecting-to-openclaw), and
[persistent data and migration](docs/how-to.md#persistent-data) for those tasks.
Shared device/channel tokens grant no access; legacy configuration is not
migrated automatically. Verify compatible server, plugin and firmware revisions
before upgrading.

Other backends can implement the [agent protocol](docs/site/api-transports.md#integration-websocket-agent).

## License

Copyright © 2026 Lillian Mikus. Licensed under [AGPL-3.0](LICENSE).
If you run a modified version as a network service, make its source available
under the same license.
