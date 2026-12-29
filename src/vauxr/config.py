"""Server settings from config.json; environment values bootstrap absent settings."""

from __future__ import annotations

import ipaddress
import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TypeVar, cast
from urllib.parse import urlsplit

from vauxr.config_files import invalid, read_json
from vauxr.devices.settings import (
    _BARGE_IN_VAD_CONFIDENCE,
    _BARGE_IN_VAD_MIN_VOLUME,
    _BARGE_IN_VAD_START_SECS,
    _DEFAULT_BROWSER_VAD_STOP_SECS,
    _DEFAULT_T_IDLE1_MS,
    _DEFAULT_T_IDLE2_MS,
    _DEFAULT_VAD_CONFIDENCE,
    _DEFAULT_VAD_MIN_VOLUME,
    _DEFAULT_VAD_START_SECS,
    _DEFAULT_VAD_STOP_SECS,
)
from vauxr.tls import TLSConfig


class EnvVars(StrEnum):
    """Process environment names supported by the server configuration."""

    VAUXR_CONFIG_FILE = "VAUXR_CONFIG_FILE"
    VAUXR_CONFIG_DIR = "VAUXR_CONFIG_DIR"
    VAUXR_DATA_DIR = "VAUXR_DATA_DIR"
    OPENCLAW_URL = "OPENCLAW_URL"
    OPENCLAW_TOKEN = "OPENCLAW_TOKEN"
    DEVICE_TOKEN = "DEVICE_TOKEN"
    WS_PORT = "WS_PORT"
    HTTP_PORT = "HTTP_PORT"
    LOG_LEVEL = "LOG_LEVEL"
    STREAMING_TTS_IDLE_PAUSE_MS = "STREAMING_TTS_IDLE_PAUSE_MS"
    DEVICE_ID_LENGTH = "DEVICE_ID_LENGTH"
    REALTIME_ENABLED = "REALTIME_ENABLED"
    REALTIME_ESP32 = "REALTIME_ESP32"
    REALTIME_HOST = "REALTIME_HOST"
    REALTIME_STUN_URL = "REALTIME_STUN_URL"
    REALTIME_OFFER_PATH = "REALTIME_OFFER_PATH"
    REALTIME_OUTPUT_GAIN_DB = "REALTIME_OUTPUT_GAIN_DB"
    REALTIME_AUDIO_DIAGNOSTICS = "REALTIME_AUDIO_DIAGNOSTICS"
    VAUXR_RECORD_DIR = "VAUXR_RECORD_DIR"
    STT_URL = "STT_URL"
    TTS_URL = "TTS_URL"
    TTS_VOICE = "TTS_VOICE"
    WHISPER_URL = "WHISPER_URL"
    PIPER_URL = "PIPER_URL"
    PIPER_VOICE = "PIPER_VOICE"
    HTTPS_ENABLED = "HTTPS_ENABLED"
    HTTPS_PORT = "HTTPS_PORT"
    HTTPS_CERT_FILE = "HTTPS_CERT_FILE"
    HTTPS_KEY_FILE = "HTTPS_KEY_FILE"
    ACME_ROUTE53_ENABLED = "ACME_ROUTE53_ENABLED"
    ACME_DOMAIN = "ACME_DOMAIN"
    ACME_EMAIL = "ACME_EMAIL"
    ACME_ACCEPT_TOS = "ACME_ACCEPT_TOS"
    ACME_STAGING = "ACME_STAGING"
    OWNER_HTTP_ORIGIN = "OWNER_HTTP_ORIGIN"
    OWNER_HTTPS_ORIGIN = "OWNER_HTTPS_ORIGIN"
    OWNER_TRUSTED_PROXIES = "OWNER_TRUSTED_PROXIES"
    OPERATOR_TOKEN = "OPERATOR_TOKEN"
    OPENAI_API_KEY = "OPENAI_API_KEY"
    VAUXR_TELEMETRY_ENABLED = "VAUXR_TELEMETRY_ENABLED"

    def read(self) -> str | None:
        """Preserve explicit empties for security-sensitive settings."""
        return os.environ.get(self)

    def fallback(self, default: str = "") -> str:
        return self.read() or default

    @classmethod
    def telemetry_disabled(cls) -> bool:
        # A release privacy opt-out is authoritative even with JSON present.
        return cls.VAUXR_TELEMETRY_ENABLED.fallback().lower() == "false"


@dataclass(frozen=True)
class OwnerConfig:
    origin: str = "http://localhost:8080"
    trusted_proxies: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()


@dataclass(frozen=True)
class WyomingEndpoint:
    host: str
    port: int


@dataclass(frozen=True)
class OpenClawConfig:
    url: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class AgentConfig:
    ws_path: str


@dataclass(frozen=True)
class DeviceConfigSection:
    token: str = field(repr=False)


@dataclass(frozen=True)
class WyomingTTSConfig:
    host: str
    port: int
    voice: str


@dataclass(frozen=True)
class PortConfig:
    port: int


@dataclass(frozen=True)
class StreamingTtsConfig:
    idle_pause_ms: int


@dataclass(frozen=True)
class RealtimeTaperConfig:
    t_idle1_ms: int = _DEFAULT_T_IDLE1_MS
    t_idle2_ms: int = _DEFAULT_T_IDLE2_MS


@dataclass(frozen=True)
class RealtimeVadConfig:
    confidence: float = _DEFAULT_VAD_CONFIDENCE
    start_secs: float = _DEFAULT_VAD_START_SECS
    stop_secs: float = _DEFAULT_VAD_STOP_SECS
    browser_stop_secs: float = _DEFAULT_BROWSER_VAD_STOP_SECS
    min_volume: float = _DEFAULT_VAD_MIN_VOLUME


@dataclass(frozen=True)
class RealtimeVadBargeInConfig:
    confidence: float = _BARGE_IN_VAD_CONFIDENCE
    start_secs: float = _BARGE_IN_VAD_START_SECS
    stop_secs: float | None = None
    min_volume: float = _BARGE_IN_VAD_MIN_VOLUME


@dataclass(frozen=True)
class RealtimeConfig:
    """WebRTC realtime (Pipecat) transport settings.

    Enabled by default. Install the realtime extra for a native deployment;
    explicit opt-out keeps the control plane available without media dependencies.
    """

    enabled: bool
    esp32_mode: bool
    host: str
    stun_url: str
    offer_path: str
    # dB applied to GPT-Live spoken audio so it matches Pipeline-mode TTS loudness.
    output_gain_db: float
    audio_diagnostics: bool = False
    record_dir: str = ""
    taper: RealtimeTaperConfig = field(default_factory=RealtimeTaperConfig)
    vad: RealtimeVadConfig = field(default_factory=RealtimeVadConfig)
    vad_barge_in: RealtimeVadBargeInConfig = field(default_factory=RealtimeVadBargeInConfig)


@dataclass(frozen=True)
class Config:
    openclaw: OpenClawConfig
    agent: AgentConfig
    device: DeviceConfigSection
    data_dir: str
    config_dir: str
    stt: WyomingEndpoint
    tts: WyomingTTSConfig
    ws: PortConfig
    http: PortConfig
    streaming_tts: StreamingTtsConfig
    realtime: RealtimeConfig
    log_level: str
    tls: TLSConfig = field(default_factory=TLSConfig)
    device_id_length: int = 16
    owner: OwnerConfig = field(default_factory=OwnerConfig)
    telemetry_enabled: bool = True


Setting = TypeVar("Setting")


def _finite(value: float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _flag(value: str) -> bool:
    if value.lower() not in ("1", "true", "yes", "0", "false", "no"):
        raise ValueError("expected boolean")
    return value.lower() in ("1", "true", "yes")


class _Settings:
    """Resolve each key once from JSON, then the environment, then its default."""

    def __init__(self, path: Path, data: dict[str, object]) -> None:
        self.path = path
        self.data = data

    def section(self, name: str, keys: str) -> dict[str, object]:
        section = self.data.get(name, {})
        if not isinstance(section, dict):
            raise invalid(self.path, name, "expected an object")
        if section.keys() - set(keys.split()):
            raise invalid(self.path, name, "unknown setting; see docs/configuration.md")
        return section

    def value(
        self, section: str, key: str, env: EnvVars, default: Setting,
        convert: Callable[[str], Setting], *,
        legacy: EnvVars | None = None, preserve_empty: bool = False,
    ) -> Setting:
        values = self.data.get(section, {})
        assert isinstance(values, dict)
        if key in values:
            value = values[key]
            expected = type(default)
            if type(value) is expected or (expected is float and type(value) is int):
                return cast(Setting, value)
            raise invalid(self.path, f"{section}.{key}", f"expected {expected.__name__}")
        raw = env.read()
        if not raw and legacy is not None:
            raw = legacy.read()
        if raw is None or (not raw and not preserve_empty):
            return default
        try:
            return convert(raw)
        except (ValueError, OverflowError):
            requirement = (
                "expected an integer from 1 to 64" if env == EnvVars.DEVICE_ID_LENGTH
                else "invalid environment setting; see docs/configuration.md"
            )
            raise invalid(self.path, env, requirement) from None


def _read_settings(config_dir: str, config_file: Path | None = None) -> _Settings:
    path = config_file if config_file is not None else Path(config_dir) / "config.json"
    data = read_json(path) if path.exists() or path.is_symlink() else {}
    if not isinstance(data, dict) or data.keys() - {
        "server", "pairing", "openclaw", "realtime", "owner", "tls", "speech", "telemetry",
    }:
        raise invalid(path, "$", "unknown or invalid configuration section; see docs/configuration.md")
    return _Settings(path, data)


def _owner(settings: _Settings) -> OwnerConfig:
    from vauxr.auth.owner import trusted_origin

    section = settings.section("owner", "origin trusted_proxies")
    raw_proxies = EnvVars.OWNER_TRUSTED_PROXIES.read()
    proxies = section.get("trusted_proxies", raw_proxies.split(",") if raw_proxies is not None else [])
    if not isinstance(proxies, list) or not all(isinstance(value, str) for value in proxies):
        raise invalid(settings.path, "owner.trusted_proxies", "expected an array of proxy CIDR strings")
    if "origin" in section:
        origin = settings.value("owner", "origin", EnvVars.OWNER_HTTP_ORIGIN, "", str)
        scheme = "https" if origin.startswith("https://") else "http"
    elif EnvVars.OWNER_HTTPS_ORIGIN.read() is not None or proxies:
        scheme, origin = "https", EnvVars.OWNER_HTTPS_ORIGIN.fallback()
    else:
        scheme, origin = "http", EnvVars.OWNER_HTTP_ORIGIN.read()
        if origin is None:
            origin = "http://localhost:8080"
    try:
        origin = trusted_origin(origin, scheme)
    except ValueError:
        requirement = f"expected an exact canonical {scheme.upper()} origin"
        raise invalid(settings.path, "owner.origin", requirement) from None
    try:
        networks = tuple(ipaddress.ip_network(value.strip()) for value in proxies)
        if networks and scheme != "https":
            raise ValueError
    except ValueError:
        raise invalid(settings.path, "owner.trusted_proxies", "use valid proxy CIDRs for HTTPS") from None
    return OwnerConfig(origin, networks)


def _tls(settings: _Settings, data_dir: str, owner: OwnerConfig) -> TLSConfig:
    section = settings.section(
        "tls", "enabled port cert_file key_file acme_route53_enabled acme_domain acme_email "
        "acme_accept_tos acme_staging",
    )
    value = settings.value
    env = EnvVars
    enabled = value("tls", "enabled", env.HTTPS_ENABLED, False, _flag, preserve_empty=True)
    acme = value("tls", "acme_route53_enabled", env.ACME_ROUTE53_ENABLED, False, _flag, preserve_empty=True)
    staging = value("tls", "acme_staging", env.ACME_STAGING, False, _flag, preserve_empty=True)
    tos = value("tls", "acme_accept_tos", env.ACME_ACCEPT_TOS, False, _flag, preserve_empty=True)
    cert = value("tls", "cert_file", env.HTTPS_CERT_FILE, "", str)
    key = value("tls", "key_file", env.HTTPS_KEY_FILE, "", str)
    domain = value("tls", "acme_domain", env.ACME_DOMAIN, "", str)
    email = value("tls", "acme_email", env.ACME_EMAIL, "", str)
    if not enabled:
        if (
            acme or cert or key or domain or email or staging or tos
            or "port" in section or env.HTTPS_PORT.read()
        ):
            raise ValueError("TLS settings require tls.enabled / HTTPS_ENABLED=1")
        return TLSConfig()
    if not owner.origin.startswith("https://") or owner.trusted_proxies:
        raise ValueError("Native TLS requires an HTTPS owner origin and no trusted proxies")
    port = value("tls", "port", env.HTTPS_PORT, 8443, int, preserve_empty=True)
    if not 1 <= port <= 65535:
        raise ValueError("tls.port / HTTPS_PORT must be between 1 and 65535")
    hostname = urlsplit(owner.origin).hostname or ""
    state = str(Path(data_dir) / "acme" / ("staging" if staging else "production"))
    if acme:
        if cert or key:
            raise ValueError("Choose either certificate files or Route53 automation")
        if (not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
                             r"[a-z]{2,63}", domain) or hostname != domain):
            raise ValueError("ACME_DOMAIN must be a DNS name matching the HTTPS owner origin")
        if not tos or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) or email.startswith("-"):
            raise ValueError("Route53 automation requires ACME_EMAIL and ACME_ACCEPT_TOS=1")
        live = Path(state) / "config" / "live" / domain
        cert, key = str(live / "fullchain.pem"), str(live / "privkey.pem")
    elif not cert or not key or domain or email or staging or tos:
        raise ValueError("Manual HTTPS requires both certificate files and no ACME settings")
    return TLSConfig(True, port, cert, key, hostname, acme, domain, email, staging, state)


def _wyoming(path: Path, key: str, raw: str) -> WyomingEndpoint:
    try:
        url = urlsplit(raw if "://" in raw else "tcp://" + raw)
        if (
            url.scheme == "tcp" and url.hostname and url.port and not url.path
            and not (url.username is not None or url.password is not None or url.query or url.fragment)
        ):
            return WyomingEndpoint(url.hostname, url.port)
    except ValueError:
        pass
    raise invalid(path, "speech." + key, "expected tcp://host:port without credentials")


def _realtime_subtable(
    path: Path, realtime_section: dict[str, object], name: str, keys: str,
) -> dict[str, object]:
    sub = realtime_section.get(name, {})
    if not isinstance(sub, dict):
        raise invalid(path, f"realtime.{name}", "expected an object")
    if sub.keys() - set(keys.split()):
        raise invalid(path, f"realtime.{name}", "unknown setting; see docs/configuration.md")
    return sub


def _float_in_range(
    path: Path, dotted: str, values: dict[str, object], key: str, default: float,
    *, min_val: float, max_val: float | None = None, min_inclusive: bool = True,
) -> float:
    if key not in values:
        return default
    raw = values[key]
    if type(raw) not in (int, float):
        raise invalid(path, f"{dotted}.{key}", "expected float")
    val = float(raw)
    too_low = val < min_val if min_inclusive else val <= min_val
    too_high = max_val is not None and val > max_val
    if not _finite(val) or too_low or too_high:
        bound = f"{'[' if min_inclusive else '('}{min_val}, {max_val if max_val is not None else 'inf'}]"
        raise invalid(path, f"{dotted}.{key}", f"expected a finite number in {bound}")
    return val


def _positive_int(
    path: Path, dotted: str, values: dict[str, object], key: str, default: int,
) -> int:
    if key not in values:
        return default
    raw = values[key]
    if type(raw) is not int or raw <= 0:
        raise invalid(path, f"{dotted}.{key}", "expected a positive integer")
    return raw


def _realtime_tuning(
    path: Path, realtime_section: dict[str, object],
) -> tuple[RealtimeTaperConfig, RealtimeVadConfig, RealtimeVadBargeInConfig]:
    taper_raw = _realtime_subtable(path, realtime_section, "taper", "t_idle1_ms t_idle2_ms")
    taper = RealtimeTaperConfig(
        t_idle1_ms=_positive_int(path, "realtime.taper", taper_raw, "t_idle1_ms", _DEFAULT_T_IDLE1_MS),
        t_idle2_ms=_positive_int(path, "realtime.taper", taper_raw, "t_idle2_ms", _DEFAULT_T_IDLE2_MS),
    )

    vad_raw = _realtime_subtable(
        path, realtime_section, "vad", "confidence start_secs stop_secs browser_stop_secs min_volume",
    )
    vad = RealtimeVadConfig(
        confidence=_float_in_range(
            path, "realtime.vad", vad_raw, "confidence", _DEFAULT_VAD_CONFIDENCE,
            min_val=0.0, max_val=1.0, min_inclusive=False,
        ),
        start_secs=_float_in_range(
            path, "realtime.vad", vad_raw, "start_secs", _DEFAULT_VAD_START_SECS,
            min_val=0.0, min_inclusive=False,
        ),
        stop_secs=_float_in_range(
            path, "realtime.vad", vad_raw, "stop_secs", _DEFAULT_VAD_STOP_SECS,
            min_val=0.0, min_inclusive=False,
        ),
        browser_stop_secs=_float_in_range(
            path, "realtime.vad", vad_raw, "browser_stop_secs", _DEFAULT_BROWSER_VAD_STOP_SECS,
            min_val=0.0, min_inclusive=False,
        ),
        min_volume=_float_in_range(
            path, "realtime.vad", vad_raw, "min_volume", _DEFAULT_VAD_MIN_VOLUME,
            min_val=0.0, max_val=1.0, min_inclusive=True,
        ),
    )

    bi_raw = _realtime_subtable(
        path, realtime_section, "vad_barge_in", "confidence start_secs stop_secs min_volume",
    )
    bi_stop: float | None = None
    if "stop_secs" in bi_raw:
        bi_stop = _float_in_range(
            path, "realtime.vad_barge_in", bi_raw, "stop_secs", _DEFAULT_VAD_STOP_SECS,
            min_val=0.0, min_inclusive=False,
        )
    vad_barge_in = RealtimeVadBargeInConfig(
        confidence=_float_in_range(
            path, "realtime.vad_barge_in", bi_raw, "confidence", _BARGE_IN_VAD_CONFIDENCE,
            min_val=0.0, max_val=1.0, min_inclusive=False,
        ),
        start_secs=_float_in_range(
            path, "realtime.vad_barge_in", bi_raw, "start_secs", _BARGE_IN_VAD_START_SECS,
            min_val=0.0, min_inclusive=False,
        ),
        stop_secs=bi_stop,
        min_volume=_float_in_range(
            path, "realtime.vad_barge_in", bi_raw, "min_volume", _BARGE_IN_VAD_MIN_VOLUME,
            min_val=0.0, max_val=1.0, min_inclusive=True,
        ),
    )
    return taper, vad, vad_barge_in


def load_config(data_dir: str | None = None, *, config_dir: str | None = None) -> Config:
    if data_dir is None:
        data_dir = EnvVars.VAUXR_DATA_DIR.fallback("./data")
    config_file: Path | None = None
    if config_dir is None:
        raw_file = EnvVars.VAUXR_CONFIG_FILE.read()
        if raw_file:
            config_file = Path(raw_file).expanduser()
            config_dir = str(config_file.parent)
        else:
            config_dir = EnvVars.VAUXR_CONFIG_DIR.fallback(".")
    settings = _read_settings(config_dir, config_file)
    path, env, value = settings.path, EnvVars, settings.value
    settings.section("server", "ws_port http_port log_level streaming_tts_idle_pause_ms device_id_length")
    settings.section("openclaw", "url")
    realtime_section = settings.section(
        "realtime",
        "enabled esp32_mode host stun_url offer_path output_gain_db "
        "audio_diagnostics record_dir taper vad vad_barge_in",
    )
    rt_taper, rt_vad, rt_vad_barge_in = _realtime_tuning(path, realtime_section)
    settings.section("speech", "stt_url tts_url tts_voice")
    telemetry = settings.section("telemetry", "enabled")
    telemetry_enabled = telemetry.get("enabled", True)
    if type(telemetry_enabled) is not bool:
        raise invalid(path, "telemetry.enabled", "expected bool")
    owner = _owner(settings)
    length = value("server", "device_id_length", env.DEVICE_ID_LENGTH, 16, int)
    if not 1 <= length <= 64:
        raise invalid(path, "server.device_id_length / DEVICE_ID_LENGTH", "expected an integer from 1 to 64")
    pairing = settings.section("pairing", "prompts")
    from vauxr.provisioning.pairing_audio import DEFAULT_PROMPTS, validate_prompts

    try:
        validate_prompts(pairing.get("prompts", DEFAULT_PROMPTS.copy()))
    except ValueError:
        raise invalid(
            path,
            "pairing.prompts",
            "requires valid intro and code strings, with {code} exactly once in code only",
        ) from None
    stt = _wyoming(path, "stt_url", value(
        "speech", "stt_url", env.STT_URL, "tcp://127.0.0.1:10300", str, legacy=env.WHISPER_URL,
    ))
    tts = _wyoming(path, "tts_url", value(
        "speech", "tts_url", env.TTS_URL, "tcp://127.0.0.1:10200", str, legacy=env.PIPER_URL,
    ))
    voice = value(
        "speech", "tts_voice", env.TTS_VOICE, "en_US-libritts_r-medium", str, legacy=env.PIPER_VOICE,
    )
    if not voice:
        raise invalid(path, "speech.tts_voice", "expected a nonempty voice name")

    # Precedence for log_level: CLI (--log-level sets LOG_LEVEL) > LOG_LEVEL env > config.json > default ("info").
    raw_env_log_level = env.LOG_LEVEL.read()
    server_section = settings.data.get("server", {})
    assert isinstance(server_section, dict)
    if raw_env_log_level is not None and raw_env_log_level.strip():
        resolved_log_level = raw_env_log_level.strip().lower()
    elif "log_level" in server_section:
        raw_cfg_log_level = server_section["log_level"]
        if not isinstance(raw_cfg_log_level, str):
            raise invalid(path, "server.log_level", "expected str")
        resolved_log_level = raw_cfg_log_level.strip().lower()
    else:
        resolved_log_level = "info"

    cfg = Config(
        openclaw=OpenClawConfig(
            value("openclaw", "url", env.OPENCLAW_URL, "", str), env.OPENCLAW_TOKEN.fallback(),
        ),
        agent=AgentConfig(ws_path="/agent"),
        device=DeviceConfigSection(token=env.DEVICE_TOKEN.fallback()),
        data_dir=data_dir,
        config_dir=config_dir,
        stt=stt,
        tts=WyomingTTSConfig(tts.host, tts.port, voice),
        ws=PortConfig(value("server", "ws_port", env.WS_PORT, 8765, int)),
        http=PortConfig(value("server", "http_port", env.HTTP_PORT, 8080, int)),
        streaming_tts=StreamingTtsConfig(
            value("server", "streaming_tts_idle_pause_ms", env.STREAMING_TTS_IDLE_PAUSE_MS, 1000, int),
        ),
        realtime=RealtimeConfig(
            enabled=value("realtime", "enabled", env.REALTIME_ENABLED, True, _flag),
            esp32_mode=value("realtime", "esp32_mode", env.REALTIME_ESP32, True, _flag),
            host=value("realtime", "host", env.REALTIME_HOST, "", str),
            stun_url=value("realtime", "stun_url", env.REALTIME_STUN_URL, "", str),
            offer_path=value("realtime", "offer_path", env.REALTIME_OFFER_PATH, "/device/webrtc/offer", str),
            output_gain_db=value("realtime", "output_gain_db", env.REALTIME_OUTPUT_GAIN_DB, 6.0, float),
            audio_diagnostics=value("realtime", "audio_diagnostics", env.REALTIME_AUDIO_DIAGNOSTICS, False,
                                    lambda raw: raw == "1"),
            record_dir=value("realtime", "record_dir", env.VAUXR_RECORD_DIR, "", str),
            taper=rt_taper,
            vad=rt_vad,
            vad_barge_in=rt_vad_barge_in,
        ),
        log_level=resolved_log_level,
        device_id_length=length,
        tls=_tls(settings, data_dir, owner),
        owner=owner,
        telemetry_enabled=telemetry_enabled,
    )
    if not 1 <= cfg.ws.port <= 65535 or not 1 <= cfg.http.port <= 65535:
        raise invalid(path, "server.ws_port/http_port", "ports must be from 1 to 65535")
    if cfg.ws.port == cfg.http.port or (cfg.tls.enabled and cfg.tls.port in (cfg.ws.port, cfg.http.port)):
        raise invalid(path, "server.ws_port/http_port", "listener ports must be distinct")
    if cfg.openclaw.url:
        try:
            endpoint = urlsplit(cfg.openclaw.url)
        except ValueError:
            raise invalid(path, "openclaw.url", "expected a valid WebSocket endpoint URL") from None
        if (
            endpoint.scheme not in ("ws", "wss", "http", "https")
            or not endpoint.hostname
            or endpoint.username is not None
            or endpoint.password is not None
        ):
            raise invalid(
                path, "openclaw.url", "expected ws/wss/http/https with a host and no embedded credentials"
            )
    if cfg.streaming_tts.idle_pause_ms < 0 or not _finite(cfg.realtime.output_gain_db):
        raise invalid(path, "server/realtime", "idle pause must be nonnegative and gain must be finite")
    if cfg.log_level not in ("debug", "info", "warning", "error", "critical"):
        raise invalid(path, "server.log_level", "expected debug, info, warning, error or critical")
    return cfg


def initialize_config() -> None:
    cfg = get_config()
    Path(cfg.data_dir).mkdir(parents=True, exist_ok=True)
    raw_file = EnvVars.VAUXR_CONFIG_FILE.read()
    path = Path(raw_file).expanduser() if raw_file else Path(cfg.config_dir) / "config.json"
    if path.exists() or path.is_symlink():
        return  # An existing config may be mounted read-only, including its directory.

    from vauxr.config_files import seed_json
    from vauxr.provisioning.pairing_audio import DEFAULT_PROMPTS

    # Do not snapshot environment fallbacks: they must still work on restart.
    seed_json(path, {"pairing": {"prompts": DEFAULT_PROMPTS.copy()}})


_config: Config | None = None


def get_config() -> Config:
    global _config
    if _config is None:
        _config = load_config()
    return _config


def reset_config() -> None:
    global _config
    _config = None
