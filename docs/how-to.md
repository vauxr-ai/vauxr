# Setup, operate and recover

For a fresh installation, start with the [README Quick Start](../README.md#quick-start)
or the [learning tutorial](tutorial.md). Run the gateway, owner CLI and Compose
commands from the repository root. Origin/TLS configuration comes before owner login; management tasks below
assume a running instance and an authenticated owner portal at its configured origin.
Refresh state before retrying a mutation whose response was lost: a network error
can occur after a durable write or an external action.

For a new assistant, see [How to create a custom agent](how-to-create-custom-agent.md).

## Turn off usage reporting

Usage reporting is enabled by default, even if no one opens Settings. Sign in
as the owner, open **Settings → Privacy & telemetry** (the last section), and
choose **Disable telemetry**. Disabling stops collection and sends, cancels
retries and clears queued reports and the monthly identifier. The choice
survives restarts and upgrades.

For a server-wide override, set `telemetry.enabled` to `false` in `config.json`
or set `VAUXR_TELEMETRY_ENABLED=false` in the server's environment and restart.
Either setting takes precedence over the saved choice.
When enabled, the server sends reports over HTTPS to
`https://telemetry.vauxr.ai/v1/reports`.

Use **Exact serialized payload** to inspect the JSON when a report is available.
An IP address is not a report field, but the AWS collector can see the source IP
address of a network request.

## Rename or remove an agent

In **Agents**, use the pencil beside the name to edit it (up to 200 characters).
Enter or the checkmark saves; Escape or Cancel discards the edit. Use **+ Add
Agent** in the page heading to create another instance or connect OpenClaw.

To remove an agent, first choose another default if necessary, then use
**Delete agent** and confirm. Vauxr Support is removable too: its removal survives
server restarts. Its type remains in the Add Agent catalog for creating a new
instance, not restoring the removed instance's identity or settings.

For integration enrollment, **Deny integration request** first asks for
confirmation. Cancel leaves the request pending. Within Add Agent, Escape closes
only this confirmation, not the outer dialog.

## Change speech without losing the working selection

1. Record the current agent, device assignment, mode, provider and voice. Ensure
   the intended speech service is running at a gateway-reachable endpoint. A
   provider entry does not install a model or start a service.
2. In speech settings, configure the deployment's real model and accepted voice
   IDs. Keep provider editing separate from choosing the active selection.
3. Connect this browser as an enrolled voice device, then preview a voice before changing an agent/device selection. A preview exercises
   synthesis, not STT, agent routing or device playback.
4. Select the intended mode and provider/voice for the agent or device. Only
   supported and enabled modes are usable; a chat-only agent cannot be made
   voice-enabled by a device override.
5. Start a **new** short turn. Standard turns hold immutable selections, so an
   already-running turn is not a valid check of the new setting.

**Expected outcome:** new turns use the selected deployment; unavailable speech
fails explicitly rather than choosing a fallback provider. If synthesis fails,
restore the recorded selection and check the service endpoint and voice ID.
If a change is rejected while active, stop the affected voice session, refresh,
and retry deliberately. To return a device field to inheritance, clear its
override (the API uses `null`); do not duplicate global defaults into every device.
See [configuration](configuration.md#speech-providers-and-selections) for lookup.

## Pair a physical device

1. Use compatible server and firmware revisions. The server-assigned ID is opaque;
   clients must retain it whole, not assume a fixed fingerprint length.
2. Put the device into its supported pairing flow. With guided audio, listen for
   the welcome and short-release the Action button to hear the four-digit code.
   Repeat the short press to hear the **same** code within the existing window.
3. Open **Pairing and access** in the owner portal. Enter the matching code and
   explicitly approve the request. Never approve a request you cannot identify.
4. Allow the device to redeem, save/read back, and acknowledge its credential.
   Approval alone is not the connected-device checkpoint.
5. Check the device inventory and then attempt a short voice turn.

**Expected outcome:** the enrolled identity reconnects using its own credential.
Expiry or denial requires a new request, not repeated approval of the old code.
Audio synthesis failure can fall back to the local USB-console code flow; it does
not waive proof or approval. Avoid rapid polling/retries: provisioning shares a
60-request/minute server budget. See [wire and enrollment reference](reference.md).
The review records [a plugin fixed-length-ID incompatibility](maintainer-review-2026-11-09.md#current-peer-contract-execution-supersedes-historical-fixture-gap);
matching versions must be verified before treating plugin-assisted pairing as accepted.

## Change pairing announcements

In **Pairing and access → Edit pairing messages**, edit the welcome and code
announcement, then save. The welcome must be 1–400 characters without `{code}`;
the code text must be 1–200 characters with `{code}` exactly once. Leading zeros
are spoken individually. New pairing requests use these server-owned prompts.

**Expected outcome:** the saved text remains after refresh. If validation fails,
correct the placeholder/length instead of editing enrollment proofs. If audio is
unavailable, inspect the selected global TTS deployment; do not publish pairing
codes or audio to a public URL. [Architecture](../ARCHITECTURE.md#guided-physical-device-pairing)
owns the audio envelope and synthesis limits.

## Recover an owner-origin mismatch

1. Record the exact URL used by the browser, including external port and scheme.
2. Compare it with `owner.origin` in the deployment's `config.json` (or its legacy environment fallback).
   For TLS termination, also verify the explicit trusted proxy configuration.
3. Correct the deployment environment and restart using the same persistent data.
   Follow [origin/TLS setup](#browser-on-another-machine-or-address).
4. Reopen that exact origin and complete the appropriate login/claim flow. Confirm
   inventory and a harmless settings read before attempting changes.

**Expected outcome:** owner requests authenticate at the configured authority.
A Host header, shared `DEVICE_TOKEN`, cross-origin Vite server, or turning off
certificate verification is not a recovery method. Do not delete `authz.json` to
resolve an origin mismatch; that changes authority rather than fixing the URL.

## Preserve state before a storage change

Stop all writers to the selected data first and take a private backup preserving
ownership/permissions. Include authorization, routing, speech, device and settings
stores together, plus the separate model/recording/firmware mounts you need.
Follow the [existing volume migration procedure](#migrating-existing-installations)
when moving from named volumes; ordinary image updates do not need that migration.

**Expected outcome:** settings, enrolled identities and routing survive restart.
If startup rejects malformed configuration, correct the named path/field offline
and restart. Do not restore a single credential record to undo revocation:
tombstones are independent. Restoring an entire old authority snapshot can restore
old authority; a backup is not a revocation-preserving merge. Keep the old storage
until both inventory and a real interaction have been checked.

## Diagnose one failed turn

| Last successful observation | Inspect next | Avoid assuming |
| --- | --- | --- |
| Portal login | Device enrollment/socket status | Owner cookie authorizes device transport |
| Device connected | Capture and STT endpoint | A healthy TCP port proves transcription |
| Transcript received | Selected/assigned agent and peer readiness | Agent metadata proves backend availability |
| Agent text received | TTS deployment/voice and output transport | Preview success proves physical playback |
| Audio sent | Device consumption/playback and follow-up state | A send receipt proves audible output |

For a physical WebRTC speaker, a reply can reopen the microphone for a short
follow-up window (eight seconds by default). With no new speech, it returns to
warm-quiet: the microphone pauses but the peer is still available for a warm
wake. After cutting in, the replacement reply determines whether the speaker
listens again. If the ring stays active, check the server's `audio.end` control
and look for `reason=listen_timeout` or `reason=interruption` in its logs.

Stop/abort before replacing a turn. Cancellation is cooperative and does not
necessarily cancel remote agent/tool work. Check external action status before
retrying an uncertain prompt. Persistent retry, bounded producer queues and
terminal `audio.end` on every STT failure are not universal guarantees; known
limits are collected in the [explanation](../ARCHITECTURE.md).

## Browser on another machine or address

The default owner origin is exactly `http://localhost:8080`, so it is intended
for a browser on the Vauxr host. If the browser instead uses a LAN IP,
hostname, or a different external port, merge this example into
`data/config.json`, substituting the exact browser URL:

```json
{"owner": {"origin": "http://192.168.1.20:8080"}}
```

For Compose, also publish the listeners on a reachable address, for example
with `VAUXR_BIND_ADDRESS=0.0.0.0 docker compose up -d`. No dotenv file is needed.

Restart the stack and run the claim command with the same deployment
environment after changing the origin. The server never learns a trusted origin
from a browser request, Host header, or DNS lookup. See
[owner boundary implementation](../src/vauxr/web/owner.py) for the exact-origin boundary.

## Optional HTTPS and proxy

LAN HTTP/WS is the simplest supported path. For browser-trusted HTTPS/WSS, set
`owner.origin` to the exact HTTPS browser origin. If TLS terminates at a reverse proxy,
list its exact address or network in `owner.trusted_proxies`; otherwise configure the
[`tls` section](configuration.md#server-settings-and-pairing) for native HTTPS. Establish a browser-trusted certificate first; malformed TLS/proxy
configuration fails closed and never downgrades to HTTP. The
[owner boundary](../src/vauxr/web/owner.py) implements exact Host/Origin and proxy checks.

Voice devices connect to `ws://localhost:8765/device` from the Docker host, or to the
corresponding reachable server authority when they are remote.

## Connecting to OpenClaw

The recommended path is the [vauxr-openclaw](https://github.com/vauxr-ai/vauxr-openclaw) channel plugin, installed from [ClaWHub](https://clawhub.ai):

```bash
openclaw plugins install clawhub:@vauxr/openclaw
```

The plugin wires OpenClaw to your Vauxr server and exposes device announcements and controls as agent tools. See the [vauxr-openclaw README](https://github.com/vauxr-ai/vauxr-openclaw) for configuration.

Integration clients use [integration enrollment v1](../src/vauxr/provisioning/integration_schema.py):
request access, have the owner approve the displayed code, then automatically
receive and durably save a one-time credential before acknowledging it. The
credential grants device listing, announcements, control, firmware update initiation,
physical-device pairing initiation/approval and its own channel voice responses.
It excludes owner and credential management. Rotation/revoke use the separate
[lifecycle v1](../src/vauxr/provisioning/lifecycle_schema.py) owner controls and leave device credentials
independent. Client UI and real plugin persistence acceptance are separate work.

## Persistent data

Native Vauxr defaults to `./data` in the working directory. Compose bind-mounts
`./data` beside the Compose file into `/data`. This directory
holds server settings and pairing prompts (`config.json`), the speech registry and
selections (`speech.json`), agent/integration routing and active selection
(`agents.json`), private authorization and enrollment proofs (`authz.json`), and
device records (`devices.json`). Webhooks (`webhooks.json`) and the private Direct
signing identity (`vauxr-identity.json`) have separate feature-specific stores.
See [configuration schemas and validation](configuration.md). Legacy
configuration is not migrated. This directory is ignored by Git and can contain
credentials and private keys.
Recordings and firmware retain their separate `./recordings` and `./firmware`
mounts. Whisper and Piper bind-mount `./data/whisper` and `./data/piper`,
respectively, into their own `/data` directories for model caches.

## Automatic storage initialization

From the repository root, follow [Optional Docker deployment](../README.md#optional-docker-deployment).
Compose runs the one-shot `storage-init` service before Vauxr, Piper and Whisper.
It creates missing storage roots and speech cache directories. Only `/data`,
`/data/recordings` and `/data/firmware` directory roots are assigned to the
server's UID 100/GID 101 and given owner access; their existing group/other
permissions remain. The server itself continues running as non-root.

**Expected outcome:** initialization exits successfully, Vauxr can persist its
settings and write recordings/firmware, and speech services use their separate
caches. Repeated startup leaves existing file contents, ownership and modes
unchanged. This is not a data migration or a recursive permissions repair.

If initialization fails, dependent services are not started. Inspect
`docker compose logs storage-init`, check that the three bind mounts are writable
and point to directories rather than files or symbolic links, fix the mount
permissions through your selected Docker daemon, then repeat your Compose
command with the same options. Do not delete existing data to repair permissions;
for inaccessible existing files, inspect their ownership separately. With rootless
Docker, container IDs are mapped: do not assume host `chown 100:101` is correct.

## Migrating existing installations

Migration is only needed when changing existing named volumes to the new bind mounts—not when updating the Docker image alone. Copy Vauxr's data into `./data/`, Piper's cache into `./data/piper/`, and Whisper's cache into `./data/whisper/`. Keep the old volumes and a backup until everything works; never use `docker compose down -v` during migration.

1. **Find the old volumes.** Inspect the services' `/data` mounts with `docker inspect vauxr piper whisper`. If containers were already recreated, use `docker volume ls` and your previous configuration to identify the sources; don't guess between `vauxr_*` and `vauxr-local_*`.
2. **Stop the services.** Run `docker compose stop vauxr piper whisper`, and stop any other containers sharing those volumes or data directories.
3. **Back up and copy.** Back up any existing `./data/`, then copy the selected sources into a fresh directory with the layout above, preserving ownership and permissions. Leave the separate `./firmware/` and `./recordings/` mounts unchanged. Check that settings and model files copied successfully before replacing `./data/` with the prepared directory.
4. **Restart and verify.** Run `docker compose --profile local-speech up -d --force-recreate vauxr piper whisper`, then check saved devices, agents, and a voice interaction. If anything fails, stop the services and restore the backup or previous volume mounts.
