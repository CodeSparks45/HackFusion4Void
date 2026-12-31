"""Delivery provider abstraction and honest mock provider for Phase 4.11 communications."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
import uuid

from fastapi import Depends

from app.ai.errors import sanitize_error_message
from app.config import Settings, settings as default_settings
from app.models.communication import CommunicationDeliveryStatus


@dataclass(frozen=True)
class DeliveryResult:
    """Outcome of a single communication dispatch attempt."""

    success: bool
    delivery_status: CommunicationDeliveryStatus
    provider_name: str
    reference_id: str | None = None
    error_sanitized: str | None = None


class CommunicationDeliveryProvider(ABC):
    """Contract for citizen communication delivery providers."""

    provider_name: str

    @abstractmethod
    def send_message(
        self,
        *,
        communication_id: str,
        grievance_id: str,
        language: str,
        message_content: str,
    ) -> DeliveryResult:
        """Attempt to deliver an approved citizen-facing message."""


class MockCommunicationDeliveryProvider(CommunicationDeliveryProvider):
    """Deterministic mock delivery provider for local demos and automated tests.

    Honesty rule: always returns MOCK_DELIVERED and never claims real SMS/WhatsApp/email delivery.
    """

    provider_name = "mock"

    def send_message(
        self,
        *,
        communication_id: str,
        grievance_id: str,
        language: str,
        message_content: str,
    ) -> DeliveryResult:
        if not message_content.strip():
            return DeliveryResult(
                success=False,
                delivery_status=CommunicationDeliveryStatus.FAILED,
                provider_name=self.provider_name,
                error_sanitized="Cannot deliver empty message.",
            )
        ref = f"mock-comm-{uuid.uuid5(uuid.NAMESPACE_DNS, f'{communication_id}:{grievance_id}:{language}').hex[:12]}"
        return DeliveryResult(
            success=True,
            delivery_status=CommunicationDeliveryStatus.MOCK_DELIVERED,
            provider_name=self.provider_name,
            reference_id=ref,
        )


def _current_settings() -> Settings:
    """Zero-argument dependency so FastAPI never treats Settings as a request body.

    A pydantic model with a default as a route/dependency parameter is exposed in the
    public OpenAPI schema together with that default (i.e. the live secrets).
    """
    return default_settings


def get_communication_delivery_provider(
    app_settings: Settings = Depends(_current_settings),
) -> CommunicationDeliveryProvider:
    """Resolve the configured delivery provider (no hardcoded external credentials)."""
    configured = app_settings.communication_delivery_provider.strip().lower()
    if configured == "mock":
        return MockCommunicationDeliveryProvider()
    raise RuntimeError(
        sanitize_error_message(
            f"Communication delivery provider '{configured}' is not configured in this environment."
        )
    )
