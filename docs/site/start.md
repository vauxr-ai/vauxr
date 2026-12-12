# Start with Vauxr

Vauxr is an open-source, self-hosted voice gateway that connects microphones, speakers, and browsers to your agents and speech services.

| Platform / Tool | Recommended path | WebRTC |
| --- | --- | --- |
| **macOS & Linux** | [`install.sh`](#macos--linux-recommended) one-liner | Included (`--lite` for WS-only) |
| **Windows** | [WSL2](#windows) (`install.sh`) or [Docker Desktop](#docker) | WSL2 / host networking |
| **Python CLI tools** | [`uv` / `pipx`](#uv--pipx) | Optional `[realtime]` extra |
| **Containers** | [Docker](#docker) | Bridge mode uses WS (`REALTIME_ENABLED=0`) |

## macOS & Linux (Recommended)

Install Vauxr into an isolated Python 3.12+ environment (no `sudo` or Node.js required) and start the background service:

```sh title="Terminal"
curl -fsSL https://vauxr.ai/install.sh | sh
vauxr up
```

:::tip[Installer options]
- `--lite` — install core Vauxr (WebSocket-only, skips WebRTC extras).
- `--python /path/to/python3` — use a specific Python 3.12+ interpreter.
- `--start` — run `vauxr up` automatically right after install.
- `--uninstall` — stop Vauxr and remove the binary and venv while preserving your config and data.
:::

## Windows

:::note[Native Windows support]
Native Windows background service support is not built yet. Use **WSL2** (recommended) or **Docker Desktop** below.
:::

Open an Ubuntu or Debian **WSL2** terminal and run the same one-liner:

```sh title="WSL2"
curl -fsSL https://vauxr.ai/install.sh | sh
vauxr up
```

## `uv` / `pipx`

Already manage Python CLI tools with `uv` or `pipx`? Drop `[realtime]` for a lighter WebSocket-only install.

```sh title="uv"
uv tool install 'vauxr[realtime]'
vauxr up
```

```sh title="pipx"
pipx install 'vauxr[realtime]'
vauxr up
```

## Docker

Run Vauxr in a container with persistent volumes for `/config` and `/data`:

```sh title="Docker"
docker run -d --name vauxr \
  -p 127.0.0.1:8080:8080 -p 127.0.0.1:8765:8765 \
  -e REALTIME_ENABLED=0 -e VAUXR_CONFIG_DIR=/config \
  -v vauxr-config:/config -v vauxr-data:/data \
  vauxr/vauxr:latest
```

Claim owner access inside the container with `docker exec -it vauxr vauxr owner claim`.

## Next steps

1. **Check status and logs**

```sh title="Terminal"
vauxr status
vauxr logs -f
```

2. **Open the owner portal & claim access**

   Open [`http://localhost:8080`](http://localhost:8080) and run `vauxr owner claim` in your terminal to complete first-time setup (or mint an `OPERATOR_TOKEN` with `vauxr owner generate-token`).

3. **Pick your next guide**

| Goal | Guide |
| --- | --- |
| Build a custom voice agent | [Build your first custom agent](tutorial.md) |
| Connect OpenClaw | [OpenClaw connection guide](/openclaw/docs/connect) |
| Understand agents & routing | [Agent concepts](concepts.md) |
| Add voice to a web app | [Build a browser voice client](browser-client.md) |
| Automate via HTTP | [HTTP API example](api.md) |

:::note[Privacy & telemetry]
Anonymous usage reporting is enabled by default. Turn it off anytime in **Settings → Privacy & telemetry**, or set `telemetry.enabled: false` in `config.json` (or `VAUXR_TELEMETRY_ENABLED=false`).
:::
