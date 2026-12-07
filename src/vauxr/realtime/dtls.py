"""Task-local DTLS policy for the authenticated WebRTC offer."""

from contextvars import ContextVar

physical_device_offer: ContextVar[bool] = ContextVar("physical_device_offer", default=False)
