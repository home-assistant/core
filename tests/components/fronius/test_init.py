"""Test the Fronius integration."""

import asyncio
from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from fronius_solarapi import FroniusError
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.fronius.const import DOMAIN, SOLAR_NET_RESCAN_TIMER
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from . import mock_responses, setup_fronius_integration


async def test_unload_config_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test that configuration entry supports unloading."""
    mock_responses(aioclient_mock)
    await setup_fronius_integration(hass)

    fronius_entries = hass.config_entries.async_entries(DOMAIN)
    assert len(fronius_entries) == 1

    test_entry = fronius_entries[0]
    assert test_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(test_entry.entry_id)
    await hass.async_block_till_done()

    assert test_entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)


async def test_migrate_config_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test migration adds the Modbus settings to old config entries."""
    mock_responses(aioclient_mock)
    entry = await setup_fronius_integration(hass)

    assert entry.version == 1
    assert entry.minor_version == 3
    assert entry.data["modbus_port"] == 502
    assert entry.data["auto_revert_power_limit"] is False


async def test_logger_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test setup when logger reports an error."""
    # gen24 dataset will raise FroniusError when logger is called
    mock_responses(aioclient_mock, fixture_set="gen24")
    config_entry = await setup_fronius_integration(hass, is_logger=True)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_inverter_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test setup when inverter_info reports an error."""
    mock_responses(aioclient_mock)
    with patch(
        "fronius_solarapi.FroniusSolarApi.inverter_info",
        side_effect=FroniusError,
    ):
        config_entry = await setup_fronius_integration(hass)
        assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_inverter_night_rescan(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test adding inverter discovered after HA reboot at night."""
    mock_responses(aioclient_mock, fixture_set="igplus_v2", night=True)
    config_entry = await setup_fronius_integration(hass, is_logger=True)
    assert config_entry.state is ConfigEntryState.LOADED

    # Only expect logger during the night
    fronius_entries = hass.config_entries.async_entries(DOMAIN)
    assert len(fronius_entries) == 1

    # Switch to daytime
    mock_responses(aioclient_mock, fixture_set="igplus_v2", night=False)
    freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # We expect our inverter to be present now
    inverter_1 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "203200"), config_entry.entry_id
    )
    assert inverter_1.manufacturer == "Fronius"

    # After another re-scan we still only expect this inverter
    freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    inverter_1 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "203200"), config_entry.entry_id
    )
    assert inverter_1.manufacturer == "Fronius"


async def test_inverter_rescan_interruption(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test interruption of re-scan during runtime to process further."""
    mock_responses(aioclient_mock, fixture_set="igplus_v2", night=True)
    config_entry = await setup_fronius_integration(hass, is_logger=True)
    assert config_entry.state is ConfigEntryState.LOADED
    # Expect 1 devices during the night, logger
    assert (
        len(dr.async_entries_for_config_entry(device_registry, config_entry.entry_id))
        == 1
    )

    with patch(
        "fronius_solarapi.FroniusSolarApi.inverter_info",
        side_effect=FroniusError,
    ):
        freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        # No increase of devices expected because of a FroniusError
        assert (
            len(
                dr.async_entries_for_config_entry(
                    device_registry, config_entry.entry_id
                )
            )
            == 1
        )

    # Next re-scan will pick up the new inverter. Expect 2 devices now.
    mock_responses(aioclient_mock, fixture_set="igplus_v2", night=False)
    freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        len(dr.async_entries_for_config_entry(device_registry, config_entry.entry_id))
        == 2
    )


async def test_meter_offline_at_startup_rescan(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test adding a meter that was offline while setting up.

    A meter powered from behind the grid disconnector is offline after a power
    outage until the grid is back, while the inverter and Home Assistant may
    already be running on backup power.
    """
    mock_responses(
        aioclient_mock,
        override_data={"symo/GetMeterRealtimeData.json": [(["Body", "Data"], {})]},
    )
    config_entry = await setup_fronius_integration(hass)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.smart_meter_63a_real_power") is None

    # the meter is back
    mock_responses(aioclient_mock)
    freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("sensor.smart_meter_63a_real_power")
    assert state
    assert state.state == "5592.57"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_power_flow_unavailable_at_startup_rescan(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test adding power flow sensors and binary sensors found on a re-scan."""
    mock_responses(aioclient_mock, fixture_set="gen24")
    with patch(
        "fronius_solarapi.FroniusSolarApi.power_flow",
        side_effect=FroniusError,
    ):
        config_entry = await setup_fronius_integration(hass, is_logger=False)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.solarnet_power_grid") is None
    assert hass.states.get("binary_sensor.solarnet_backup_mode") is None

    freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("sensor.solarnet_power_grid")
    assert hass.states.get("binary_sensor.solarnet_backup_mode")


async def test_rescan_host_unreachable(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a re-scan skips optional devices while the host is unreachable."""
    mock_responses(
        aioclient_mock,
        override_data={"symo/GetMeterRealtimeData.json": [(["Body", "Data"], {})]},
    )
    config_entry = await setup_fronius_integration(hass)
    assert config_entry.state is ConfigEntryState.LOADED
    solar_net = config_entry.runtime_data
    # only the re-scan is of interest, not the updates of the devices found
    for coordinator in solar_net.coordinators:
        await coordinator.async_shutdown()

    caplog.clear()
    with (
        patch(
            "fronius_solarapi.FroniusSolarApi.inverter_info", side_effect=FroniusError
        ),
        patch(
            "fronius_solarapi.FroniusSolarApi.system_meter_data",
            side_effect=FroniusError,
        ) as mock_meter,
        patch(
            "fronius_solarapi.FroniusSolarApi.system_ohmpilot_data",
            side_effect=FroniusError,
        ),
        patch(
            "fronius_solarapi.FroniusSolarApi.system_storage_data",
            side_effect=FroniusError,
        ),
    ):
        freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    mock_meter.assert_not_called()

    # the host and the meter are back
    mock_responses(aioclient_mock)
    freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.smart_meter_63a_real_power")


async def test_rescan_cancelled_on_unload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a re-scan in progress is cancelled when the config entry unloads."""
    # no meter found, so a re-scan has an optional device left to look for
    mock_responses(
        aioclient_mock,
        override_data={"symo/GetMeterRealtimeData.json": [(["Body", "Data"], {})]},
    )
    config_entry = await setup_fronius_integration(hass)
    assert config_entry.state is ConfigEntryState.LOADED

    rescan_started = asyncio.Event()
    rescan_cancelled = asyncio.Event()

    async def inverter_info_pending() -> None:
        """Keep the re-scan waiting for a response."""
        rescan_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            rescan_cancelled.set()
            raise

    with patch(
        "fronius_solarapi.FroniusSolarApi.inverter_info",
        side_effect=inverter_info_pending,
    ):
        freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER))
        async_fire_time_changed(hass)
        async with asyncio.timeout(1):
            await rescan_started.wait()

        assert await hass.config_entries.async_unload(config_entry.entry_id)

    assert rescan_cancelled.is_set()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_device_remove_devices(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test we can remove a device."""
    assert await async_setup_component(hass, "config", {})

    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    config_entry = await setup_fronius_integration(
        hass, is_logger=False, unique_id="12345678"
    )

    inverter_1 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12345678"), config_entry.entry_id
    )
    assert device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "12345678-mppt-1"), config_entry.entry_id
    )
    client = await hass_ws_client(hass)
    response = await client.remove_device(inverter_1.id)
    assert response["success"]

    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, "12345678"), config_entry.entry_id
    )
    # the MPPT child devices go with their inverter
    assert not device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "12345678-mppt-1"), config_entry.entry_id
    )
