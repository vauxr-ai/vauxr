# Start with Vauxr

Vauxr connects a conversation interface to an agent and speech services. You can
start with local text configuration before adding microphones or speakers.
An **agent type** is an implementation; an **instance** is a named assistant you
configure and select. OpenClaw is an optional external agent, not a prerequisite.

## Quick install

Install Vauxr without `sudo` or Node.js and start it as a background service:

```sh
curl -fsSL https://vauxr.ai/install.sh | sh
vauxr up
```

Then open `http://localhost:8080` and run `vauxr owner claim` to claim owner access.
Use `vauxr status`, `vauxr logs -f`, `vauxr update`, and `vauxr down` to manage
the service.

## Choose your next step

- Learn by making something: [Build your first custom agent](tutorial.md).
- Understand selection and ownership: [Agent concepts](concepts.md).
- Add device voice to a browser app: [Build a browser voice client](browser-client.md).
- Automate one management task: [HTTP API example](api.md).
- Connect an existing OpenClaw agent: [OpenClaw connection guide](/openclaw/docs/connect).

## Usage reporting

Usage reporting is on by default, without an owner login. To turn it off,
sign in and choose **Disable telemetry** in **Privacy & telemetry**, the last
section in Settings. Your choice survives restarts and upgrades. To start a
server with reporting forced off, set `telemetry.enabled` to `false` in
`config.json` or set `VAUXR_TELEMETRY_ENABLED=false` in its environment. When enabled, the server sends reports over HTTPS to
`https://telemetry.vauxr.ai/v1/reports`. Interval reports count Pipeline sessions under
`metrics.sessions.pipeline`. When a report is available, **Exact serialized payload**
shows its JSON. An IP address is not a report field, but the AWS collector can see
the source IP address of a network request.

## Test a device speaker

Open **Devices**, expand the device, and select **Test** beside **Output volume**.
Use the pencil next to **Test**, or open **Settings → Text to speech**, to edit and
save the announcement message. This browser uses the saved message for all
device speaker tests. Save a blank message to restore the default.

## Start a disposable development server

Use a fresh source checkout, Python 3.12+, Node.js with npm, and free ports 8080
and 8765. Run these commands from the checkout root on the browser's machine.
This is a development path, not an upgrade procedure for an existing installation.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e '.[dev]'
npm ci
npm run build -w web-client
VAUXR_CONFIG_DIR="$PWD/.tutorial-data/config" VAUXR_DATA_DIR="$PWD/.tutorial-data/data" python3 -m vauxr
```

Expected: the process stays running and serves the portal at
`http://localhost:8080`. Keep this terminal open. The data directory must be
writable. Speech services are not installed by these commands; text setup and
management do not need them.

In a second terminal, activate the same environment, stay at the checkout root,
and run the owner claim against the same data directory:

```sh
. .venv/bin/activate
VAUXR_CONFIG_DIR="$PWD/.tutorial-data/config" VAUXR_DATA_DIR="$PWD/.tutorial-data/data" vauxr owner claim
```

Open the portal, enter the one-time claim code, save the generated operator token
in a password manager, confirm the save, and log in. Expected: Agents and Settings
load. Keep the token private; it is a recovery/login credential, not plugin config.
Use the exact localhost origin above: changing scheme, hostname or port changes
the owner boundary. To change the trusted origin, set `owner.origin` in the
tutorial config directory’s `config.json` and restart. This local exercise does not configure remote owner access.

If startup fails, inspect the terminal error and directory permissions before
retrying; do not erase existing data. If login fails, check both terminals use the
same absolute config and data paths and that your browser uses the configured origin.

Stop with Ctrl-C; keep `.tutorial-data` to resume. Do not run this exercise over a
live server's data. Commands are checked against source entrypoints; this page
does not claim a live browser or speech acceptance run.
