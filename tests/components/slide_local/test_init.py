"""Tests for the Slide Local integration."""

from unittest.mock import AsyncMock

from goslideapi.goslideapi import ClientConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.slide_local.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_platform


@pytest.mark.parametrize(
    ("connections", "identifiers"),
    [
        pytest.param({("mac", "11:22:33:44:55:66")}, set(), id="stale"),
        pytest.param(
            {("mac", "11:22:33:44:55:66")},
            {(DOMAIN, "extra-id")},
            id="additional-identifier",
        ),
        pytest.param(
            {("bluetooth", "11:22:33:44:55:66")},
            set(),
            id="non-mac",
        ),
        pytest.param(set(), {(DOMAIN, "extra-id")}, id="no-connections"),
    ],
)
async def test_cleanup_stale_devices(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    connections: set[tuple[str, str]],
    identifiers: set[tuple[str, str]],
) -> None:
    """Remove devices without the configured MAC and without registered entities."""
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        connections=connections,
        identifiers=identifiers,
    )
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="11:22:33:44:55:66")
    other_entry.add_to_hass(hass)
    other_device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "11:22:33:44:55:66")},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(device.id) is None
    assert device_registry.async_get(other_device.id) is not None
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "12:34:56:78:90:ab"),
        mock_config_entry.entry_id,
    )


@pytest.mark.parametrize(
    "disabled_by",
    [
        pytest.param(None, id="enabled"),
        pytest.param(er.RegistryEntryDisabler.USER, id="disabled"),
    ],
)
async def test_cleanup_keeps_devices_with_entities(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Keep devices with enabled or disabled entities."""
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "11:22:33:44:55:66")},
    )
    entity = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "stale-entity",
        config_entry=mock_config_entry,
        device_id=device.id,
        disabled_by=disabled_by,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(device.id) is not None
    assert entity_registry.async_get(entity.entity_id) is not None


async def test_cleanup_when_wrong_slide_responds(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Remove a stale device even when another Slide responds at the saved IP."""
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "11:22:33:44:55:66")},
    )
    correct_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:78:90:ab")},
    )
    mock_slide_api.slide_info.return_value = {
        "mac": "11:22:33:44:55:66",
    }

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert device_registry.async_get(device.id) is None
    assert device_registry.async_get(correct_device.id) is not None


async def test_device_info(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device registry integration."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "1234567890ab"), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry == snapshot


async def test_raise_config_entry_not_ready_when_offline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_slide_api: AsyncMock,
) -> None:
    """Config entry state is SETUP_RETRY when slide is offline."""

    mock_slide_api.slide_info.side_effect = [ClientConnectionError, None]

    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    assert len(hass.config_entries.flow.async_progress()) == 0


async def test_raise_config_entry_not_ready_when_empty_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_slide_api: AsyncMock,
) -> None:
    """Config entry state is SETUP_RETRY when slide is offline."""

    mock_slide_api.slide_info.return_value = None

    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    assert len(hass.config_entries.flow.async_progress()) == 0
