# Start with Vauxr

Vauxr is an open-source, self-hosted voice gateway that connects microphones, speakers, and browsers to your agents and speech services.

## macOS & Linux (Recommended)

Install Vauxr into an isolated Python 3.12+ environment (no `sudo` or Node.js required) and start it in the background:

```sh
curl -fsSL https://vauxr.ai/install.sh | sh
vauxr up
```

Useful installer flags:

- `--lite` — install core Vauxr (WebSocket-only, skips WebRTC extras).
- `--python /path/to/python3` — use a specific Python 3.12+ interpreter.
- `--uninstall` — stop Vauxr and remove the binary and virtual environment while keeping your config and data.

## Windows

Native Windows service support is not built yet. Use one of these options instead:

- **WSL2 (recommended):** open an Ubuntu or Debian WSL2 terminal and run the same macOS & Linux `install.sh` one-liner above, then `vauxr up`.
- **Docker Desktop:** run the Docker command below.

## `uv` / `pipx`

If you already manage Python CLI tools with `uv` or `pipx`:

```sh
# With uv
uv tool install 'vauxr[realtime]'
vauxr up

# Or with pipx
pipx install 'vauxr[realtime]'
vauxr up
```

Drop `[realtime]` for a lighter WebSocket-only install.

## Docker

Run Vauxr in a container with persistent volumes for configuration and state:

```sh
docker run -d --name vauxr \
  -p 127.0.0.1:8080:8080 -p 127.0.0.1:8765:8765 \
  -e REALTIME_ENABLED=0 -e VAUXR_CONFIG_DIR=/config \
  -v vauxr-config:/config -v vauxr-data:/data \
  vauxr/vauxr:latest
```

Then claim owner access inside the container with `docker exec -it vauxr vauxr owner claim`.

## Next steps

1. Check service health and live logs:

```sh
vauxr status
vauxr logs -f
```

2. Open [`http://localhost:8080`](http://localhost:8080) and run `vauxr owner claim` in your terminal to complete first-time owner setup (or generate an `OPERATOR_TOKEN` with `vauxr owner generate-token`).
3. Explore the guides:
   - [Build your first custom agent](tutorial.md)
   - [Connect an OpenClaw agent](/openclaw/docs/connect)
   - [Agent concepts](concepts.md)
   - [Build a browser voice client](browser-client.md)
   - [HTTP API example](api.md)

## Privacy & telemetry

Anonymous usage reporting is enabled by default. You can turn it off anytime in **Settings → Privacy & telemetry**, or by setting `telemetry.enabled: false` in `config.json` or `VAUXR_TELEMETRY_ENABLED=false`.
