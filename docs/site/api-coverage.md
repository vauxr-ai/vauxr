# Coverage and verification

The HTTP ledger records a route inventory of **56 registration calls, 60 expanded registrations, 59 unique method/path pairs**. The speech loop expands three paths; the static fallback is registered twice. GET implicitly supports HEAD unless explicitly disabled. Action multiplexers are expanded separately in the ledger: owner (6), enrollment (11), integration (8), lifecycle (7), companion (2).

| Classification | Expanded registrations | Reference |
| --- | ---: | --- |
| HTTP management and binary delivery | 51 | [Control](api-http-control.md), [authentication](api-http-auth.md), [settings](api-http-settings.md) |
| Reserved legacy handlers (501) | 2 | [Control](api-http-control.md) |
| Browser companion multiplexer | 1 | [Settings](api-http-settings.md) |
| WebSocket upgrades and conditional WebRTC signaling | 3 | [Transports](api-transports.md) |
| Static fallback | 2 | [API conventions](api.md#non-api-registrations) |
| OPTIONS preflight | 1 | [API conventions](api.md#non-api-registrations) |

Vauxr does not register an SSE or HTTP audio streaming endpoint. Binary pairing audio, preview WAV and artifact delivery are documented HTTP responses, not event streams. Optional WebRTC signaling is included even when disabled in a deployment. The reference labels browser-only contracts and unimplemented legacy endpoints.

Machine-readable evidence: [HTTP ledger](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/api-http-coverage.json), [transport ledger](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/api-transport-coverage.json). Each names inspected implementation, consumer and test paths. Run `python3 scripts/check_api_reference.py` from the source repository to reconcile registered routes against this ledger.

Scope excludes generated/vendor code, provider-internal Wyoming TCP, and unregistered dependency internals. Plugin tools are not additional HTTP listeners: [plugin reference](/openclaw/docs/api/) maps them to the server contracts.

Examples use placeholder values. Replace them with values from your own deployment before sending requests.
