"""Shared synthetic OAuth helpers for NuHeat tests."""

import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from typing import Any
from urllib.parse import parse_qs, urlparse

from chemelex_nuheat import Thermostat, parse_thermostat
from chemelex_nuheat.client import with_schedule_details
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant import config_entries
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.nuheat.application_credentials import TOKEN_URL
from homeassistant.components.nuheat.const import DOMAIN
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)


def jwt_access_token(
    subject: str | None = "synthetic-account-subject", *, marker: str | None = None
) -> str:
    """Create a clearly synthetic unsigned JWT for identity-claim tests."""

    def encode(value: dict[str, str]) -> str:
        return (
            base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode())
            .decode()
            .rstrip("=")
        )

    payload: dict[str, str] = {}
    if subject is not None:
        payload["sub"] = subject
    if marker is not None:
        payload["test_marker"] = marker
    return f"{encode({'alg': 'none', 'typ': 'JWT'})}.{encode(payload)}.synthetic"


async def complete_oauth_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    result: config_entries.ConfigFlowResult,
    token: dict[str, Any],
) -> config_entries.ConfigFlowResult:
    """Complete the external OAuth step through the callback endpoint."""
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    assert result["step_id"] == "auth"
    state = parse_qs(urlparse(result["url"]).query)["state"][0]
    aioclient_mock.post(TOKEN_URL, json=token)
    client = await hass_client_no_auth()
    response = await client.get(
        "/auth/external/callback",
        params={"code": "synthetic-authorization-code", "state": state},
    )
    assert response.status == 200
    return await hass.config_entries.flow.async_configure(result["flow_id"])


def create_customized_registry_records(
    hass: HomeAssistant, entry: MockConfigEntry, serial_number: str
) -> tuple[er.RegistryEntry, str]:
    """Create realistic legacy entity and device records with custom metadata."""
    entity_area = ar.async_get(hass).async_create(f"Entity {serial_number}")
    device_area = ar.async_get(hass).async_create(f"Device {serial_number}")
    label = lr.async_get(hass).async_create(f"Label {serial_number}")

    device_registry = dr.async_get(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, serial_number)},
        manufacturer="NuHeat",
        model="nVent Signature",
        name=f"Legacy {serial_number}",
        serial_number=serial_number,
    )
    device_registry.async_update_device(
        device.id,
        area_id=device_area.id,
        name_by_user=f"Custom device {serial_number}",
    )

    entity_registry = er.async_get(hass)
    entity = entity_registry.async_get_or_create(
        CLIMATE_DOMAIN,
        DOMAIN,
        serial_number,
        config_entry=entry,
        device_id=device.id,
        suggested_object_id=f"legacy_{serial_number.lower()}",
    )
    entity = entity_registry.async_update_entity(
        entity.entity_id,
        area_id=entity_area.id,
        disabled_by=er.RegistryEntryDisabler.USER,
        icon="mdi:radiator",
        labels={label.label_id},
        name=f"Custom entity {serial_number}",
        new_entity_id=f"climate.custom_{serial_number.lower()}",
    )
    return entity, device.id


ACCOUNT_SUBJECT = "synthetic-account-subject"


def thermostat_sample(state: str) -> Thermostat:
    """Parse a synthetic wire example and its correlated detail, if present."""
    payload = load_json_object_fixture(f"synthetic_{state}.json", DOMAIN)
    return with_schedule_details(parse_thermostat(payload["v2"]), payload.get("v1"))


def thermostat(
    serial: str = "ABC123",
    *,
    mode: int = 2,
    raw_target_temperature: float | None = 2300,
    hold_until: datetime | None = datetime(2026, 7, 8, 1, tzinfo=UTC),
    heating: bool = True,
    online: bool = True,
) -> Thermostat:
    """Build a synthetic wire sample for tests that vary individual fields."""
    payload = load_json_object_fixture("synthetic_temporary_hold.json", DOMAIN)["v2"]
    payload.update(
        serialNumber=serial,
        name="Bathroom" if serial == "ABC123" else "Kitchen",
        setPointTemperature=raw_target_temperature,
        isHeating=heating,
        online=online,
        mode=mode,
        holdUntil=hold_until.isoformat() if hold_until is not None else None,
    )
    return parse_thermostat(payload)


def oauth_data(
    access_token: str | int | None = None, *, subject: str = ACCOUNT_SUBJECT
) -> dict[str, Any]:
    """Return synthetic OAuth config-entry data."""
    return {
        "auth_implementation": "test",
        CONF_TOKEN: {
            CONF_ACCESS_TOKEN: (
                jwt_access_token(subject) if access_token is None else access_token
            ),
            "refresh_token": "synthetic-refresh-token",
            "expires_in": 3600,
        },
    }


def permanent(*, target: int = 2300, operating: int | None = 1) -> Thermostat:
    """Build synthetic SDK results for command replies and boundary cases."""
    return replace(
        thermostat(
            mode=3,
            raw_target_temperature=target,
            hold_until=None,
        ),
        operating_mode=operating,
        schedule_mode=3,
    )


def scheduled() -> Thermostat:
    """Return a scheduled sample."""
    return thermostat_sample("scheduled")


async def advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Deliver scheduled callbacks using the synthetic clock."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
