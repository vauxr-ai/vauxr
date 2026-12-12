"""Optional native TLS and opt-in Certbot Route53 lifecycle; no custom ACME."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import ssl
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm

log = logging.getLogger("vauxr.tls")
CERTIFICATE_ERRORS = (OSError, ValueError, x509.ExtensionNotFound, x509.DuplicateExtension, UnsupportedAlgorithm)


@dataclass(frozen=True)
class TLSConfig:
    enabled: bool = False
    port: int = 8443
    cert: str = ""
    key: str = ""
    hostname: str = ""
    acme: bool = False
    domain: str = ""
    email: str = ""
    staging: bool = False
    state_dir: str = ""


def load_tls_config(data_dir: str) -> TLSConfig:
    """Read TLS configuration with the same listener checks as server startup."""
    from vauxr.config import load_config

    return load_config(data_dir).tls


def _matches(cert: x509.Certificate, hostname: str) -> bool:
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        host = hostname.lower()
        for name in san.get_values_for_type(x509.DNSName):
            name = name.lower()
            if name == host or (name.startswith("*.") and host.count(".") == name.count(".")
                                and host.endswith(name[1:])):
                return True
        return False
    return address in san.get_values_for_type(x509.IPAddress)


class CertificateContext:
    """Publish complete immutable contexts; never mutate the active certificate chain."""

    def __init__(self, config: TLSConfig) -> None:
        self.config = config
        self.active: ssl.SSLContext | None = None
        self.expires: datetime | None = None
        self.snapshot: tuple[bytes, bytes] | None = None
        self.listener = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.listener.minimum_version = ssl.TLSVersion.TLSv1_2
        self.listener.num_tickets = 0
        self.listener.options |= ssl.OP_NO_COMPRESSION | ssl.OP_NO_TICKET
        self.listener.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")
        self.listener.sni_callback = self._select

    def _select(self, socket: ssl.SSLSocket | ssl.SSLObject, _name: str | None,
                _context: ssl.SSLContext) -> int | None:
        if self.active is None or self.expires is None or datetime.now(UTC) >= self.expires:
            return ssl.ALERT_DESCRIPTION_INTERNAL_ERROR
        socket.context = self.active
        return None

    def reload(self) -> bool:
        snapshot = (Path(self.config.cert).read_bytes(), Path(self.config.key).read_bytes())
        if snapshot == self.snapshot:
            return False
        chain = x509.load_pem_x509_certificates(snapshot[0])
        now = datetime.now(UTC)
        if not chain or any(not (cert.not_valid_before_utc <= now < cert.not_valid_after_utc)
                            for cert in chain):
            raise ValueError("TLS certificate outside validity period")
        if not _matches(chain[0], self.config.hostname):
            raise ValueError("TLS certificate SAN does not match owner hostname")
        candidate = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        candidate.minimum_version = ssl.TLSVersion.TLSv1_2
        candidate.num_tickets = 0
        candidate.options |= ssl.OP_NO_COMPRESSION | ssl.OP_NO_TICKET
        candidate.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")
        candidate.set_alpn_protocols(["http/1.1"])
        # Snapshot both files once, then load those exact bytes to avoid renewal races.
        # TemporaryDirectory is private; no key material enters logs or subprocess args.
        with tempfile.TemporaryDirectory(prefix="vauxr-tls-") as directory:
            cert_path, key_path = Path(directory) / "chain", Path(directory) / "key"
            cert_path.write_bytes(snapshot[0])
            key_path.write_bytes(snapshot[1])
            candidate.load_cert_chain(cert_path, key_path, password=lambda: "")
        self.active = candidate
        self.expires = min(cert.not_valid_after_utc for cert in chain)
        self.snapshot = snapshot
        return True


async def run_certbot(config: TLSConfig, timeout: float = 300) -> None:
    """Bound output, runtime and cancellation; never log Certbot/AWS output."""
    root = Path(config.state_dir)
    for name in ("config", "work", "logs"):
        (root / name).mkdir(parents=True, exist_ok=True, mode=0o700)
    args = [sys.executable, "-c", "from certbot.main import main; raise SystemExit(main())",
            "certonly", "--non-interactive", "--agree-tos",
            "--dns-route53", "--preferred-challenges", "dns", "--keep-until-expiring",
            "--cert-name", config.domain, "--domains", config.domain, "--email", config.email,
            "--config-dir", str(root / "config"), "--work-dir", str(root / "work"),
            "--logs-dir", str(root / "logs"), "--config", os.devnull,
            "--server", "https://acme-staging-v02.api.letsencrypt.org/directory" if config.staging
            else "https://acme-v02.api.letsencrypt.org/directory"]
    process = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(timeout):
            code = await process.wait()
        if code:
            raise RuntimeError("Certbot failed; inspect protected Certbot logs")
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()


class TLSService:
    """One supervised worker per listener, with a cross-process automation lock."""

    def __init__(self, config: TLSConfig, reload_interval: float = 30,
                 renewal_interval: float = 12 * 3600) -> None:
        self.config = config
        self.context = CertificateContext(config)
        self.reload_interval = reload_interval
        self.renewal_interval = renewal_interval
        self.task: asyncio.Task[None] | None = None
        self.lock: BinaryIO | None = None

    async def prepare(self) -> None:
        if self.config.acme and self.lock is None:
            import fcntl

            root = Path(self.config.state_dir)
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            lock = (root / "vauxr.lock").open("a+b")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                lock.close()
                raise RuntimeError("Route53 worker already owns this state directory") from None
            self.lock = lock
        try:
            self.context.reload()
        except CERTIFICATE_ERRORS:
            if not self.config.acme:
                raise ValueError("Invalid TLS certificate/key configuration") from None
            await run_certbot(self.config)
            self.context.reload()  # Must succeed before any listener opens.

    def start(self) -> None:
        if self.context.active is None:
            raise RuntimeError("TLS certificate is not ready")
        if self.task is None:
            self.task = asyncio.create_task(self._worker(), name="vauxr-tls")

    async def _worker(self) -> None:
        next_renewal = 0.0
        while True:
            if self.config.acme and asyncio.get_running_loop().time() >= next_renewal:
                try:
                    await run_certbot(self.config)
                except (OSError, RuntimeError, TimeoutError):
                    log.error("Certificate renewal failed; retaining current TLS context")
                next_renewal = asyncio.get_running_loop().time() + self.renewal_interval
            try:
                if self.context.reload():
                    log.info("TLS certificate reloaded")
            except CERTIFICATE_ERRORS:
                log.error("Certificate reload rejected; retaining current TLS context")
            await asyncio.sleep(self.reload_interval)

    async def close(self) -> None:
        try:
            if self.task is not None:
                self.task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self.task
        finally:
            self.task = None
            if self.lock is not None:
                self.lock.close()
                self.lock = None
