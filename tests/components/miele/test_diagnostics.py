"""Tests for the diagnostics data provided by the miele integration."""

from collections.abc import Generator
from unittest.mock import MagicMock

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
    get_diagnostics_for_device,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import paths

from homeassistant.components.diagnostics import REDACTED
from homeassistant.components.miele.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceRegistry

from . import setup_integration


async def test_diagnostics_config_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_miele_client: Generator[MagicMock],
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test diagnostics for config entry."""

    await setup_integration(hass, mock_config_entry)
    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result == snapshot(
        exclude=paths(
            "config_entry_data.token.expires_at",
            "miele_test.entry_id",
        )
    )


async def test_redact_id_token(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_miele_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Do not include OpenID identity tokens in diagnostics."""
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            "token": {**mock_config_entry.data["token"], "id_token": "mock-id-token"},
        },
    )
    await setup_integration(hass, mock_config_entry)
    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert result["config_entry_data"]["token"]["id_token"] == REDACTED


async def test_diagnostics_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    device_registry: DeviceRegistry,
    mock_miele_client: Generator[MagicMock],
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test diagnostics for device."""

    TEST_DEVICE = "Dummy_Appliance_1"

    await setup_integration(hass, mock_config_entry)
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE), mock_config_entry.entry_id
    )
    assert device_entry is not None

    result = await get_diagnostics_for_device(
        hass, hass_client, mock_config_entry, device_entry
    )
    assert result == snapshot(
        exclude=paths(
            "data.token.expires_at",
            "miele_test.entry_id",
        )
    )


async def test_diagnostics_without_filling_levels(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    device_registry: DeviceRegistry,
    mock_miele_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test diagnostics when filling levels could not be fetched at setup."""
    mock_miele_client.get_filling_levels.side_effect = TimeoutError
    await setup_integration(hass, mock_config_entry)
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Dummy_Appliance_1"), mock_config_entry.entry_id
    )
    assert device_entry is not None

    entry_result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    device_result = await get_diagnostics_for_device(
        hass, hass_client, mock_config_entry, device_entry
    )

    assert entry_result["miele_data"]["filling_levels"] == {}
    assert device_result["miele_data"]["filling_levels"] == {}


async def test_diagnostics_unshared_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    device_registry: DeviceRegistry,
    mock_miele_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A device can remain registered after the user stops sharing it."""
    await setup_integration(hass, mock_config_entry)
    device_id = "Dummy_Appliance_1"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, device_id), mock_config_entry.entry_id
    )
    assert device is not None

    del mock_miele_client.get_devices.return_value[device_id]
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    result = await get_diagnostics_for_device(
        hass, hass_client, mock_config_entry, device
    )
    assert result["miele_data"] == {}
