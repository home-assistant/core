"""Tests for the diagnostics data provided by the Sonos integration."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
    get_diagnostics_for_device,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import paths

from homeassistant.components.sonos.const import DOMAIN
from homeassistant.components.sonos.diagnostics import TO_REDACT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryDisabler, DeviceRegistry

from .conftest import MockSoCo, SonosMockEvent


async def test_diagnostics_config_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    async_autosetup_sonos,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test diagnostics for config entry."""

    result = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)

    # Exclude items that are timing dependent.
    assert result == snapshot(
        exclude=paths(
            "current_timestamp",
            "discovered.RINCON_test.event_stats.soco:from_didl_string",
            "discovered.RINCON_test.sonos_group_entities",
        )
    )


async def test_diagnostics_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    device_registry: DeviceRegistry,
    async_autosetup_sonos,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test diagnostics for device."""

    TEST_DEVICE = "RINCON_test"

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE), config_entry.entry_id
    )
    assert device_entry is not None

    result = await get_diagnostics_for_device(
        hass, hass_client, config_entry, device_entry
    )

    assert result == snapshot(
        exclude=paths(
            "event_stats.soco:from_didl_string",
            "sonos_group_entities",
        )
    )


async def test_diagnostics_disabled_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    device_registry: DeviceRegistry,
    async_autosetup_sonos,
    config_entry: MockConfigEntry,
) -> None:
    """Test diagnostics for a disabled device without subscriptions."""
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "RINCON_test"), config_entry.entry_id
    )
    assert device_entry is not None

    device_registry.async_update_device(
        device_entry.id, disabled_by=DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)

    assert result["discovered"]["RINCON_test"]["subscription_address"] is None


@pytest.mark.usefixtures("async_autosetup_sonos")
@pytest.mark.parametrize("key", sorted(TO_REDACT))
async def test_diagnostics_redacts_keys(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    soco: MockSoCo,
    config_entry: MockConfigEntry,
    key: str,
) -> None:
    """Test sensitive keys are redacted at any level."""
    service = soco.zoneGroupTopology
    service.subscribe.return_value.callback(
        SonosMockEvent(
            soco,
            service,
            {
                key: "secret",
                "nested": [{key: "secret", "keep": 1}],
            },
        )
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)

    assert "secret" not in str(result)
    assert result["discovered"]["RINCON_test"]["_last_event_cache"][
        "ZoneGroupTopology"
    ] == {
        key: "**REDACTED**",
        "nested": [{key: "**REDACTED**", "keep": 1}],
    }


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_diagnostics_track_unavailable(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    soco: MockSoCo,
) -> None:
    """Keep diagnostics available when the speaker stops responding."""
    soco.avTransport.GetPositionInfo.side_effect = OSError("Connection lost")
    result = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
    assert (
        result["discovered"][soco.uid]["media"]["current_track_poll"]
        == "Error retrieving: Connection lost"
    )


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_diagnostics_undiscovered_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    device_registry: DeviceRegistry,
) -> None:
    """Return empty diagnostics for a previously registered speaker."""
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, "RINCON_missing")}
    )
    assert (
        await get_diagnostics_for_device(hass, hass_client, config_entry, device) == {}
    )


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_diagnostics_playing_track(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    soco: MockSoCo,
    media_event: SonosMockEvent,
) -> None:
    """Serialize the DIDL track received from the speaker."""
    soco.avTransport.subscribe.return_value.callback(media_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
    track = result["discovered"][soco.uid]["_last_event_cache"]["AVTransport"][
        "current_track_meta_data"
    ]
    assert track["title"] == "Something"
    assert track["album"] == "Abbey Road"
