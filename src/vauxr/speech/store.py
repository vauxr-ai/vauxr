"""Server-owned speech registry and atomic, dynamically inherited selections.

Each backend ID identifies one configured model deployment. Endpoint/voice wire
mapping belongs to the Wyoming adapter; management clients only see opaque IDs.
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import TypedDict

from vauxr.config import Config, EnvVars, get_config
from vauxr.config_files import invalid, read_json, update_json
from vauxr.locality import classify_endpoint_locality
from vauxr.speech.catalog import (
    is_backend_enabled,
    load_backends,
    parse_backends,
    resolve_adapter,
    validate_backend,
    visible_backends,
)
from vauxr.speech.modes import canonical_mode, legacy_mode, translate_mode_fields, translate_speech_document
from vauxr.speech.models import Backend, Selection


LIVE_GAIN_KEY = "realtime_output_gain_db"
LIVE_GAIN_MIN_DB = -24
LIVE_GAIN_MAX_DB = 12


class Settings(TypedDict, total=False):
    stt_backend: str
    tts_backend: str
    voices: dict[str, str]
    mode: str | None
    realtime_backend: str
    realtime_voice: str


class VoiceConflict(ValueError):
    """A valid selection cannot run until its named conflict is resolved."""


class SpeechStore:
    def __init__(self, directory: Path, backends: tuple[Backend, ...]) -> None:
        self.path = directory / "speech.json"
        if self.path.exists():
            self._load(read_json(self.path))
            return
        for backend in backends:
            validate_backend(backend)
        initial = {
            kind: next((b.id for b in backends if b.kind == kind), None)
            for kind in ("stt", "tts", "realtime")
        }
        data = {
            "version": 1,
            "providers": [asdict(b) for b in backends],
            "defaults": {
                "mode": "pipeline",
                "stt_backend": initial["stt"],
                "tts_backend": initial["tts"],
                "voices": {b.id: b.voices[0] for b in backends if b.kind == "tts"},
            },
            "devices": {},
        }
        if initial["realtime"]:
            data["defaults"].update(
                realtime_backend=initial["realtime"],
                realtime_voice=next(b.voices[0] for b in backends if b.id == initial["realtime"]),
            )
        # JSON conversion normalizes dataclass tuples to the persisted array schema.
        data = json.loads(json.dumps(data))
        self._load(data)
        self._load(update_json(self.path, lambda existing: existing or translate_speech_document(data, legacy_mode)))

    def _load(self, data: object) -> None:
        if (
            not isinstance(data, dict)
            or not {"version", "providers", "defaults", "devices"} <= data.keys()
            or data.keys()
            - {"version", "providers", "defaults", "devices", "agents", "assignments", "capabilities", "available_agent_ids"}
            or type(data["version"]) is not int
            or data["version"] not in (1, 2)
        ):
            raise invalid(self.path, "$", "expected version 1 or 2, providers, defaults and devices")
        data = translate_speech_document(data, canonical_mode)
        self._file_backends = {b.id: b for b in parse_backends(data["providers"], self.path, allow_disabled=True)}
        self.defaults, self.devices = data["defaults"], data["devices"]
        self.agents = data.get("agents", {})
        self.assignments = data.get("assignments", {})
        self.capabilities = data.get("capabilities", {})
        self.available_agent_ids = data.get("available_agent_ids", {})
        if not isinstance(self.available_agent_ids, dict) or any(
            not self._valid_agent_list(ids) for ids in self.available_agent_ids.values()
        ):
            raise invalid(self.path, "available_agent_ids", "expected device IDs mapped to agent ID lists")
        if not all(isinstance(value, dict) for value in (self.agents, self.assignments, self.capabilities)):
            raise invalid(self.path, "agents/assignments/capabilities", "expected objects")
        for policy in self.agents.values():
            self._validate_policy(policy)
        if not all(
            isinstance(key, str) and isinstance(value, str) and value
            for key, value in self.assignments.items()
        ):
            raise invalid(self.path, "assignments", "expected device IDs mapped to agent IDs")
        if not all(
            isinstance(value, list) and all(cap in ("ws", "webrtc") for cap in value)
            for value in self.capabilities.values()
        ):
            raise invalid(self.path, "capabilities", "expected verified transport capabilities")
        if not isinstance(self.defaults, dict) or not isinstance(self.devices, dict):
            raise invalid(self.path, "defaults/devices", "expected objects")
        self._validate_settings(self.defaults, "defaults", False)
        for device_id, settings in self.devices.items():
            if isinstance(settings, dict) and LIVE_GAIN_KEY in settings:
                self._validate_gain(settings[LIVE_GAIN_KEY])
                settings = {key: value for key, value in settings.items() if key != LIVE_GAIN_KEY}
            self._validate_settings(settings, "devices.*", True)
            # Revocation/removal must not make otherwise valid stored overrides
            # unloadable. Missing routing authority is reported as a conflict.
            from vauxr.agents import registry

            if registry.get_by_id(self.agent_id(device_id)) is not None or not (
                self.agents or device_id in self.assignments
            ):
                self._validate_device_effective(device_id)

    @staticmethod
    def _validate_gain(value: object) -> None:
        # Exact numeric types exclude bool; the bounded comparison excludes NaN and infinity.
        if type(value) not in (int, float) or not LIVE_GAIN_MIN_DB <= value <= LIVE_GAIN_MAX_DB:
            raise ValueError(
                f"{LIVE_GAIN_KEY} must be a finite number from {LIVE_GAIN_MIN_DB} to {LIVE_GAIN_MAX_DB} dB, or null"
            )

    def realtime_output_gain_db(self, device_id: str) -> float:
        return self.devices.get(device_id, {}).get(LIVE_GAIN_KEY, get_config().realtime.output_gain_db)

    def _validate_settings(self, settings: object, field: str, override: bool) -> None:
        keys = {"stt_backend", "tts_backend", "voices", "mode", "realtime_backend", "realtime_voice"}
        if not isinstance(settings, dict) or settings.keys() - keys:
            raise invalid(self.path, field, "expected speech selection fields only")
        if not override and not {"stt_backend", "tts_backend", "voices", "mode"} <= settings.keys():
            raise invalid(self.path, field, "requires stt_backend, tts_backend, voices and mode")
        for key, kind in (("stt_backend", "stt"), ("tts_backend", "tts"), ("realtime_backend", "realtime")):
            if key in settings:
                value = settings[key]
                b = self.backends.get(value) if isinstance(value, str) else None
                if b is None or b.kind != kind:
                    raise invalid(
                        self.path, field + "." + key, "must reference a provider ID of the matching kind"
                    )
        if "mode" in settings and settings["mode"] not in ("pipeline", "live"):
            raise invalid(self.path, field + ".mode", "expected pipeline or live")
        voices = settings.get("voices", {})
        if not isinstance(voices, dict):
            raise invalid(self.path, field + ".voices", "expected a map of TTS provider IDs to voices")
        for provider, voice in voices.items():
            b = self.backends.get(provider)
            if b is None or b.kind != "tts" or not isinstance(voice, str) or voice not in b.voices:
                raise invalid(self.path, field + ".voices", "each voice must belong to its TTS provider")
        if "realtime_voice" in settings and not isinstance(settings["realtime_voice"], str):
            raise invalid(self.path, field + ".realtime_voice", "expected a voice string")
        if not override:
            self._validate_effective(settings, field)

    def _validate_effective(self, settings: dict, field: str) -> None:
        provider = settings.get("realtime_backend")
        if settings.get("mode") == "live" and not provider:
            raise invalid(
                self.path, field + ".realtime_backend", "realtime mode requires a registry provider ID"
            )
        if provider:
            b = self.backends[provider]
            if settings.get("realtime_voice") not in b.voices:
                raise invalid(
                    self.path, field + ".realtime_voice", "must belong to the selected realtime provider"
                )

    def _validate_policy(self, policy: object) -> None:
        if not isinstance(policy, dict) or set(policy) != {"enabled_modes", "default_mode", "selection"}:
            raise ValueError("Agent voice policy requires enabled_modes, default_mode and selection")
        modes = policy["enabled_modes"]
        if (
            not isinstance(modes, list)
            or any(not isinstance(mode, str) or mode not in ("pipeline", "live") for mode in modes)
            or len(set(modes)) != len(modes)
        ):
            raise ValueError("Choose supported voice modes, or disable both for chat-only")
        if (modes and policy["default_mode"] not in modes) or (not modes and policy["default_mode"] is not None):
            raise ValueError("Default mode must be enabled, or null for chat-only")
        self._validate_settings(policy["selection"], "agents.*.selection", True)
        if "mode" in policy["selection"]:
            raise ValueError("Use default_mode for agent voice policy")
        for mode in modes:
            try:
                settings = {**self.defaults, **policy["selection"], "mode": mode}
                if mode == "pipeline":
                    self._validate_settings(
                        {key: value for key, value in settings.items() if not key.startswith("realtime_")},
                        "agents.*.pipeline",
                        False,
                    )
                else:
                    self._validate_effective(settings, "agents.*.realtime")
            except (KeyError, ValueError) as error:
                label = "Live" if mode == "live" else "Pipeline"
                raise ValueError(
                    f"Configure a registered {label} provider and matching voice before enabling {label}. {error}"
                ) from error

        # Declared inactive-mode fields must remain internally valid as well;
        # retaining an unusable voice/provider pair would break later inheritance.
        self._validate_effective(
            {**self.defaults, **policy["selection"], "mode": policy["default_mode"]}, "agents.*"
        )

    @staticmethod
    def _valid_agent_list(ids: object) -> bool:
        return isinstance(ids, list) and all(isinstance(item, str) and item for item in ids)

    def available_agents(self, device_id: str) -> list[str]:
        ids = self.available_agent_ids.get(device_id, [])
        default = self.assignments.get(device_id)
        return list(dict.fromkeys([*ids, *([default] if default else [])]))

    def _set_available_agents(self, device_id: str, ids: list[str], default: str | None) -> None:
        if ids:
            self.available_agent_ids[device_id] = ids
            self.assignments[device_id] = default if default in ids else ids[0]
        else:
            self.available_agent_ids.pop(device_id, None)
            self.assignments.pop(device_id, None)

    def agent_id(self, device_id: str) -> str:
        from vauxr.agents import registry

        if device_id in self.assignments:
            return self.assignments[device_id]
        active = registry.get_active()
        return active.id if active else ""

    def integration_modes(self, agent_id: str) -> list[str]:
        from vauxr.agents import registry
        from vauxr.plugins.host import get_default_host

        agent = registry.get_by_id(agent_id)
        if agent is None:
            return ["pipeline"]
        owner = get_default_host().agent_type_owner(agent.type)
        modes_fn = getattr(owner, "supported_modes_for", None)
        if callable(modes_fn):
            return list(modes_fn(agent))
        if owner is not None and hasattr(owner, "capabilities"):
            return list(owner.capabilities.supported_modes)
        if owner is not None and getattr(owner, "supports_live_consult", False):
            return ["pipeline", "live"]
        return ["pipeline"]

    def chat_only_agent(self, agent_id: str) -> bool:
        return self.agents.get(agent_id, {}).get("enabled_modes") == []

    def chat_only(self, device_id: str) -> bool:
        return self.chat_only_agent(self.agent_id(device_id))

    @staticmethod
    def no_voice_message() -> str:
        return "Chat-only agent: no voice modes enabled. Browser text is available; choose a voice-enabled agent for physical voice devices."

    @staticmethod
    def _local_pipeline(agent_id: str) -> bool:
        from vauxr.agents import registry
        from vauxr.plugins.host import get_default_host

        agent = registry.get_by_id(agent_id)
        if agent is None:
            return False
        owner = get_default_host().agent_type_owner(agent.type)
        local_fn = getattr(owner, "is_local_pipeline", None)
        if callable(local_fn):
            return bool(local_fn(agent))
        return False

    def agent_defaults(self, agent_id: str) -> dict:
        policy = self.agents.get(agent_id)
        if not policy:
            return {**self.defaults, "mode": "pipeline"} if self._local_pipeline(agent_id) else dict(self.defaults)
        selection = policy["selection"]
        return {
            **self.defaults,
            **selection,
            "mode": policy["default_mode"],
            "voices": {**self.defaults["voices"], **selection.get("voices", {})},
        }

    def inherited(self, device_id: str) -> dict:
        return self.agent_defaults(self.agent_id(device_id)) if device_id else dict(self.defaults)

    def managed(self, device_id: str) -> bool:
        return (
            device_id in self.assignments
            or self._local_pipeline(self.agent_id(device_id))
            or self.agent_id(device_id) in self.agents
            or (bool(self.agents) and not self.agent_id(device_id))
        )

    def available_modes(self, device_id: str) -> list[str]:
        agent_id = self.agent_id(device_id)
        integration = self.integration_modes(agent_id)
        enabled = self.agents.get(agent_id, {}).get("enabled_modes", integration)
        supported = (
            ["pipeline", "live"] if "webrtc" in self.capabilities.get(device_id, []) else ["pipeline"]
        )
        return [mode for mode in integration if mode in enabled and mode in supported]

    def _validate_device_effective(self, device_id: str) -> None:
        if self.chat_only(device_id):
            return  # Stored overrides stay dormant; none can enable voice.
        inherited = self.inherited(device_id)
        override = self.devices.get(device_id, {})
        settings = {**inherited, **override, "voices": {**inherited["voices"], **override.get("voices", {})}}
        settings.pop(LIVE_GAIN_KEY, None)
        self._validate_settings(settings, f"devices.{device_id}", False)

    def conflict(self, device_id: str, *, transport: str | None = None) -> str | None:
        from vauxr.agents import registry

        agent_id = self.agent_id(device_id)
        if not agent_id or registry.get_by_id(agent_id) is None:
            return "Assigned agent unavailable. Choose an available agent."
        if self.chat_only(device_id):
            from vauxr.auth.service import get_store

            browser = get_store().lifecycle.get("bindings", {}).get(device_id, {}).get("kind") == "browser"
            return None if browser else self.no_voice_message()
        try:
            self._validate_device_effective(device_id)
        except (KeyError, ValueError):
            return "Provider/voice overrides are incompatible with this agent. Select a matching provider and voice or reset voice overrides."
        mode = self.voice_settings(device_id)["mode"]
        if mode not in self.available_modes(device_id):
            return (
                f"Selected {mode} mode is unavailable. Enable it on the agent, choose a supported "
                "device override, or reset overrides to a compatible agent default."
            )
        if transport is None:
            from vauxr.devices.config import load_device_configs

            transport = (
                load_device_configs(str(self.path.parent)).get(device_id, {}).get("transport_mode", "webrtc")
            )
        if mode == "live" and transport == "websocket":
            return "Live requires WebRTC. Select WebRTC transport or a Pipeline override."
        return None

    def policy_view(self, device_id: str | None, agent_id: str | None) -> dict:
        from vauxr.agents import registry

        from vauxr.agents.avatars import metadata

        active = registry.get_active()
        identity = agent_id or self.agent_id(device_id or "")
        integration = self.integration_modes(identity)
        policy = self.agents.get(identity, {})
        return {
            "agents": [{"id": agent.id, "name": agent.name, **metadata(agent.id)} for agent in registry.get_all()],
            "available_agent_ids": self.available_agents(device_id) if device_id else [],
            "fallback_agent": active.name if active else "none",
            "agent_id": identity,
            "assigned": (device_id or "") in self.assignments,
            "configured": bool(policy),
            "chat_only": self.chat_only_agent(identity),
            "integration_modes": integration,
            "enabled_modes": policy.get("enabled_modes", integration),
            "default_mode": policy.get("default_mode", self.agent_defaults(identity)["mode"]),
            "available_modes": self.available_modes(device_id) if device_id else [
                mode for mode in integration if mode in policy.get("enabled_modes", integration)
            ],
            "capabilities_known": (device_id or "") in self.capabilities,
            "conflict": self.conflict(device_id) if device_id and self.managed(device_id) else None,
        }

    def runtime_conflict(self, device_id: str, mode: str) -> str | None:
        if not self.managed(device_id):
            return None
        if self.chat_only(device_id):
            return self.no_voice_message()
        conflict = self.conflict(device_id)
        if conflict:
            return conflict
        if self.voice_settings(device_id)["mode"] != mode:
            return "Voice mode changed. Stop voice and reconnect using the selected mode."
        return None

    def _selection_signature(self, device_id: str) -> tuple:
        settings = self.voice_settings(device_id)
        selected = None if self.chat_only(device_id) else (
            settings if settings["mode"] == "live" else self.resolve(device_id)
        )
        return self.agent_id(device_id), settings["mode"], selected

    def _active_change(self, candidate: SpeechStore, device_id: str) -> str | None:
        if self._selection_signature(device_id) == candidate._selection_signature(device_id):
            return None
        from vauxr.devices import registry

        device = registry.get(device_id)
        module = sys.modules.get("vauxr.realtime.session")
        manager = getattr(module, "_manager", None)
        chat = sys.modules.get("vauxr.chat")
        if chat is not None and chat.is_active(device_id):
            return "A text request is active. Wait for its result before changing the conversation agent or modes."
        if (
            device and device.state not in ("idle", "offline")
        ) or (
            manager is not None and manager.has_live_session(device_id)
        ):
            return "Voice is active. Stop voice and disconnect its WebRTC session, then retry this change."
        return None

    def validate_fallback(self, agent_id: str) -> None:
        """Validate a route change before publishing it in the agent registry."""
        from vauxr.devices.config import load_device_configs

        candidate = object.__new__(SpeechStore)
        candidate.__dict__ = {**self.__dict__, "assignments": dict(self.assignments)}
        for device_id in (
            set(self.devices) | set(self.capabilities) | set(load_device_configs(str(self.path.parent)))
        ):
            if device_id in self.assignments:
                continue
            candidate.assignments[device_id] = agent_id
            try:
                candidate._validate_device_effective(device_id)
            except (KeyError, ValueError) as error:
                raise VoiceConflict(
                    f"{device_id}: Provider/voice overrides are incompatible with the new fallback agent. "
                    "Select a matching provider and voice or reset voice overrides before activating it."
                ) from error
            if not (self.managed(device_id) or agent_id in self.agents):
                continue
            conflict = candidate.conflict(device_id) or self._active_change(candidate, device_id)
            if conflict:
                raise VoiceConflict(f"{device_id}: {conflict}")

    def detach_agent(self, agent_id: str) -> None:
        """Remove the agent from device choices and promote the next compatible route."""
        def change(data: dict) -> dict:
            candidate = object.__new__(SpeechStore)
            candidate.path = self.path
            candidate._load(json.loads(json.dumps(data)))
            affected = [identity for identity, selected in candidate.assignments.items() if selected == agent_id]
            from vauxr.agents import registry

            selected_on = {identity for identity, ids in candidate.available_agent_ids.items() if agent_id in ids}
            for identity in selected_on | set(affected):
                ids = [item for item in candidate.available_agents(identity)
                       if item != agent_id and registry.get_by_id(item) is not None]
                candidate._set_available_agents(identity, ids, candidate.assignments.get(identity))
            for identity in affected:
                try:
                    candidate._validate_device_effective(identity)
                    conflict = candidate.conflict(identity)
                except (KeyError, ValueError):
                    conflict = "incompatible voice overrides"
                if conflict:
                    candidate.devices.pop(identity, None)
                active = self._active_change(candidate, identity)
                if active:
                    raise VoiceConflict(f"{identity}: {active}")
            candidate.agents.pop(agent_id, None)
            return translate_speech_document({
                **data, "version": 2, "assignments": candidate.assignments,
                "devices": candidate.devices, "agents": candidate.agents, "capabilities": candidate.capabilities,
                "available_agent_ids": candidate.available_agent_ids,
            }, legacy_mode)
        self._load(update_json(self.path, change))

    def record_capabilities(self, device_id: str, caps: list[str]) -> None:
        verified = sorted(set(caps) & {"ws", "webrtc"})
        if self.capabilities.get(device_id) == verified:
            return
        self._load(
            update_json(
                self.path,
                lambda data: {
                    **data,
                    "version": 2,
                    "capabilities": {**data.get("capabilities", {}), device_id: verified},
                },
            )
        )

    def resolve(self, device_id: str = "", agent_id: str | None = None) -> Selection:
        """Snapshot Pipeline deployments after agent/global then device inheritance.

        Device voices override only their selected provider's voice. This checks
        configured compatibility, not network readiness, and never falls back to
        another deployment when a service is unavailable.
        """
        if (agent_id and self.chat_only_agent(agent_id)) or (device_id and self.chat_only(device_id)):
            raise VoiceConflict(self.no_voice_message())
        settings = self.agent_defaults(agent_id) if agent_id else self.inherited(device_id)
        override = self.devices.get(device_id, {})
        stt = self.backends[override.get("stt_backend", settings["stt_backend"])]
        tts = self.backends[override.get("tts_backend", settings["tts_backend"])]
        if stt.kind != "stt" or tts.kind != "tts":
            raise ValueError("Selected backend has incompatible speech kind")
        voice = override.get("voices", {}).get(tts.id, settings["voices"].get(tts.id, tts.voices[0]))
        if voice not in tts.voices:
            raise ValueError("Selected voice is no longer configured")
        return Selection(stt, tts, voice)

    def voice_settings(self, device_id: str = "", agent_id: str | None = None) -> dict[str, str | None]:
        settings = {
            **(self.agent_defaults(agent_id) if agent_id else self.inherited(device_id)),
            **self.devices.get(device_id, {}),
        }
        if (agent_id and self.chat_only_agent(agent_id)) or (device_id and self.chat_only(device_id)):
            return {"mode": None, "realtime_backend": "", "realtime_model": "", "realtime_voice": ""}
        provider = self.backends.get(settings.get("realtime_backend", ""))
        return {
            "mode": settings["mode"],
            "realtime_backend": provider.id if provider else "",
            "realtime_model": provider.model if provider else "",
            "realtime_voice": settings.get("realtime_voice", ""),
        }

    def update(
        self,
        patch: object,
        device_id: str | None = None,
        agent_id: str | None = None,
        transport: str | None = None,
        *,
        inherit_if_incompatible: bool = False,
    ) -> None:
        if not isinstance(patch, dict):
            raise invalid(self.path, "selection", "expected a speech selection object")

        def change(data: dict) -> dict:
            # Build and validate a separate candidate, preserving the live snapshot on failure.
            candidate = object.__new__(SpeechStore)
            candidate.path = self.path
            candidate._load(json.loads(json.dumps(data)))
            managed_patch = translate_mode_fields(patch, canonical_mode)
            if "reset" in managed_patch and type(managed_patch["reset"]) is not bool:
                raise ValueError("reset must be a boolean")
            if agent_id is not None:
                from vauxr.agents import registry

                if registry.get_by_id(agent_id) is None:
                    raise ValueError("Agent unavailable; refresh agents")
                policy = candidate.agents.setdefault(
                    agent_id,
                    {
                        "enabled_modes": candidate.integration_modes(agent_id),
                        "default_mode": candidate.agent_defaults(agent_id)["mode"],
                        "selection": {},
                    },
                )
                for key in ("enabled_modes", "default_mode"):
                    if key in managed_patch:
                        policy[key] = managed_patch.pop(key)
                if policy["enabled_modes"] == [] and "default_mode" not in patch:
                    policy["default_mode"] = None
                target = policy["selection"]
            else:
                target = (
                    candidate.defaults if device_id is None else candidate.devices.setdefault(device_id, {})
                )
            if {"agent_id", "available_agent_ids"} & managed_patch.keys():
                from vauxr.agents import registry

                if device_id is None or agent_id is not None:
                    raise ValueError("Available agents can only be configured for a device")
                requested_default = "agent_id" in managed_patch
                assigned = managed_patch.pop("agent_id", candidate.assignments.get(device_id))
                if requested_default and assigned is not None and (
                    not isinstance(assigned, str) or registry.get_by_id(assigned) is None
                ):
                    raise ValueError("Choose an available agent for this device")
                if "available_agent_ids" in managed_patch:
                    ids = managed_patch.pop("available_agent_ids")
                    if not self._valid_agent_list(ids) or any(registry.get_by_id(item) is None for item in ids):
                        raise ValueError("Choose available agents for this device")
                    if requested_default and assigned is not None and assigned not in ids:
                        raise ValueError("The default must be one of the available agents")
                elif assigned is None:
                    # Legacy clients use null to return the device to the server default.
                    ids = []
                else:
                    ids = [item for item in candidate.available_agents(device_id)
                           if registry.get_by_id(item) is not None] + [assigned]
                candidate._set_available_agents(device_id, list(dict.fromkeys(ids)), assigned)
            if managed_patch.pop("reset", False):
                if device_id is None:
                    raise ValueError("Reset is only available for device overrides")
                target.clear()
            for key, value in managed_patch.items():
                if key == LIVE_GAIN_KEY:
                    if device_id is None or agent_id is not None:
                        raise ValueError(f"{LIVE_GAIN_KEY} is only available for device overrides")
                    if value is None:
                        target.pop(key, None)
                    else:
                        self._validate_gain(value)
                        target[key] = value
                    continue
                if key not in {
                    "stt_backend",
                    "tts_backend",
                    "voices",
                    "mode",
                    "realtime_backend",
                    "realtime_voice",
                }:
                    raise ValueError("Unknown speech selection field")
                if value is None and device_id is not None:
                    target.pop(key, None)
                elif key == "voices":
                    if not isinstance(value, dict):
                        raise ValueError("voices must map provider IDs to voice IDs")
                    voices = target.setdefault("voices", {})
                    for backend_id, voice in value.items():
                        if voice is None and device_id is not None:
                            voices.pop(backend_id, None)
                        else:
                            voices[backend_id] = voice
                else:
                    target[key] = value
            if device_id is not None and not target:
                candidate.devices.pop(device_id, None)
            result = {
                **data,
                "version": 2,
                "defaults": candidate.defaults,
                "devices": candidate.devices,
                "agents": candidate.agents,
                "assignments": candidate.assignments,
                "available_agent_ids": candidate.available_agent_ids,
                "capabilities": candidate.capabilities,
            }
            candidate._load(result)
            # Gain is snapshotted at Live startup and cannot change routing or an active session.
            if set(patch) == {LIVE_GAIN_KEY}:
                return result
            if device_id and candidate.chat_only(device_id) and (
                set(patch) - {"agent_id", "available_agent_ids", "reset"}
            ):
                raise VoiceConflict(candidate.no_voice_message())
            if agent_id:
                policy = candidate.agents[agent_id]
                if set(policy["enabled_modes"]) - set(candidate.integration_modes(agent_id)):
                    raise ValueError("This integration does not support the selected voice mode")
            from vauxr.devices.config import load_device_configs

            affected = (
                set(load_device_configs(str(self.path.parent)))
                | set(candidate.devices)
                | set(candidate.assignments)
                | set(candidate.capabilities)
            )
            if device_id:
                affected.add(device_id)
            conflicts = []
            for identity in sorted(affected):
                if device_id and identity != device_id:
                    continue
                if agent_id and candidate.agent_id(identity) != agent_id:
                    continue
                # Legacy unmanaged selections remain unchanged until explicitly configured.
                if not (
                    agent_id
                    or candidate.managed(identity)
                    or self.managed(identity)
                    or (identity == device_id and {"agent_id", "available_agent_ids"} & patch.keys())
                ):
                    continue
                conflict = candidate.conflict(
                    identity, transport=transport if identity == device_id else None
                )
                if conflict and identity == device_id and inherit_if_incompatible:
                    # Browser Play may inherit the new agent's voice, but must not
                    # discard gain or commit a route that still cannot run.
                    overrides = candidate.devices.get(identity, {})
                    inherited = {key: value for key, value in overrides.items() if key == LIVE_GAIN_KEY}
                    if inherited != overrides:
                        if inherited:
                            candidate.devices[identity] = inherited
                        else:
                            candidate.devices.pop(identity)
                        conflict = candidate.conflict(identity, transport=transport)
                        result["devices"] = candidate.devices
                conflict = conflict or self._active_change(candidate, identity)
                if conflict:
                    conflicts.append(f"{identity}: {conflict}")
            if conflicts:
                raise VoiceConflict("; ".join(conflicts))
            return translate_speech_document(result, legacy_mode)

        try:
            data = update_json(self.path, change)
        except OSError:
            self._load(read_json(self.path))
            raise
        self._load(data)

    def view(self, device_id: str | None = None, agent_id: str | None = None) -> dict[str, object]:
        try:
            selected = self.resolve(device_id or "", agent_id)
            effective = {
                "stt_backend": selected.stt.id,
                "tts_backend": selected.tts.id,
                "voice_id": selected.voice_id,
            }
            error = None
        except (KeyError, ValueError):
            effective = None
            chat_only = self.chat_only_agent(agent_id) if agent_id else (device_id and self.chat_only(device_id))
            error = None if chat_only else "Selected backend or voice is no longer configured"
        output_gain = {}
        if device_id is not None and agent_id is None:
            output_gain["output_gain"] = {
                "override_db": self.devices.get(device_id, {}).get(LIVE_GAIN_KEY),
                "effective_db": self.realtime_output_gain_db(device_id),
                "server_default_db": get_config().realtime.output_gain_db,
                "min_db": LIVE_GAIN_MIN_DB,
                "max_db": LIVE_GAIN_MAX_DB,
            }
        return {
            "voice": self.voice_settings(device_id or "", agent_id),
            "realtime": {
                **output_gain,
                "voices": list(
                    self.backends[self.voice_settings(device_id or "", agent_id)["realtime_backend"]].voices
                )
                if self.voice_settings(device_id or "", agent_id)["realtime_backend"]
                else [],
                "configured": self._realtime_configured(device_id, agent_id),
            },
            "defaults": self.agent_defaults(agent_id) if agent_id else self.inherited(device_id or ""),
            "overrides": self.devices.get(device_id, {}),
            "policy": self.policy_view(device_id, agent_id),
            "effective": effective,
            "error": error,
            "backends": [
                {
                    **{k: v for k, v in asdict(b).items() if k not in {"host", "port"}},
                    "locality": classify_endpoint_locality(b.host),
                    **self._provider_meta().get(b.id, {}),
                }
                for b in visible_backends(self.backends.values())
            ],
        }


    @property
    def backends(self) -> dict[str, Backend]:
        from vauxr.settings.providers import provider_speech_backends

        projected, _meta = provider_speech_backends(
            self.path.parent,
            existing_backends=self._file_backends,
        )
        if not projected:
            return self._file_backends
        return {**self._file_backends, **projected}  # type: ignore[dict-item]

    def _provider_meta(self) -> dict[str, dict[str, str]]:
        from vauxr.settings.providers import provider_speech_backends

        _projected, meta = provider_speech_backends(
            self.path.parent,
            existing_backends=self._file_backends,
        )
        return meta

    def _realtime_configured(self, device_id: str | None, agent_id: str | None) -> bool:
        if not get_config().realtime.enabled or self.policy_view(device_id, agent_id)["chat_only"]:
            return False
        rt_id = self.voice_settings(device_id or "", agent_id).get("realtime_backend") or ""
        rt_backend = self.backends.get(rt_id) if rt_id else None
        if rt_backend is None:
            return False
        resolved = resolve_adapter("realtime", rt_backend.adapter)
        if resolved is None:
            return False
        check = getattr(resolved[1], "is_realtime_configured", None)
        return bool(check(rt_backend)) if callable(check) else True


_store: SpeechStore | None = None
_store_config: Config | None = None


def get_store() -> SpeechStore:
    global _store, _store_config
    cfg = get_config()
    directory = Path(cfg.data_dir)
    if _store is None or _store_config is not cfg:
        _store = SpeechStore(directory, load_backends(cfg))
        _store_config = cfg
    return _store


def resolve(device_id: str = "") -> Selection:
    return get_store().resolve(device_id)


async def readiness(backend: Backend) -> str:
    """Bounded provider probe routed through PluginHost; not an inference benchmark."""
    resolved = resolve_adapter(backend.kind, backend.adapter)
    if resolved is None:
        return "unavailable"
    adapter = resolved[1]
    backend_probe = getattr(adapter, "readiness_for_backend", None)
    if callable(backend_probe):
        return str(await backend_probe(backend))
    status = await adapter.readiness()
    return str(getattr(status, "state", "unavailable"))
