"""Test the tesla_fleet switch platform."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.const import Seat
from tesla_fleet_api.exceptions import VehicleOffline

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import assert_entities, assert_entities_alt, setup_platform
from .const import COMMAND_OK, VEHICLE_DATA_ALT


async def test_switch(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the switch entities are correct."""

    await setup_platform(hass, normal_config_entry, [Platform.SWITCH])
    assert_entities(hass, normal_config_entry.entry_id, entity_registry, snapshot)


async def test_switch_alt(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_vehicle_data: AsyncMock,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the switch entities are correct."""

    mock_vehicle_data.return_value = VEHICLE_DATA_ALT
    await setup_platform(hass, normal_config_entry, [Platform.SWITCH])
    assert_entities_alt(hass, normal_config_entry.entry_id, entity_registry, snapshot)


async def test_switch_offline(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the switch entities are correct when offline."""

    mock_vehicle_data.side_effect = VehicleOffline
    await setup_platform(hass, normal_config_entry, [Platform.SWITCH])
    state = hass.states.get("switch.test_auto_seat_climate_left")
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("name", "on", "off"),
    [
        ("test_charge", "VehicleFleet.charge_start", "VehicleFleet.charge_stop"),
        (
            "test_auto_seat_climate_left",
            "VehicleFleet.remote_auto_seat_climate_request",
            "VehicleFleet.remote_auto_seat_climate_request",
        ),
        (
            "test_auto_seat_climate_right",
            "VehicleFleet.remote_auto_seat_climate_request",
            "VehicleFleet.remote_auto_seat_climate_request",
        ),
        (
            "test_auto_steering_wheel_heater",
            "VehicleFleet.remote_auto_steering_wheel_heat_climate_request",
            "VehicleFleet.remote_auto_steering_wheel_heat_climate_request",
        ),
        (
            "test_defrost",
            "VehicleFleet.set_preconditioning_max",
            "VehicleFleet.set_preconditioning_max",
        ),
        (
            "energy_site_storm_watch",
            "EnergySite.storm_mode",
            "EnergySite.storm_mode",
        ),
        (
            "energy_site_allow_charging_from_grid",
            "EnergySite.grid_import_export",
            "EnergySite.grid_import_export",
        ),
        (
            "test_sentry_mode",
            "VehicleFleet.set_sentry_mode",
            "VehicleFleet.set_sentry_mode",
        ),
    ],
)
async def test_switch_services(
    hass: HomeAssistant,
    name: str,
    on: str,
    off: str,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the switch service calls work."""

    await setup_platform(hass, normal_config_entry, [Platform.SWITCH])

    entity_id = f"switch.{name}"
    with patch(
        f"tesla_fleet_api.tesla.{on}",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == STATE_ON
        call.assert_called_once()

    with patch(
        f"tesla_fleet_api.tesla.{off}",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == STATE_OFF
        call.assert_called_once()


@pytest.mark.parametrize(
    ("entity_id", "service", "seat", "auto_climate_on"),
    [
        (
            "switch.test_auto_seat_climate_left",
            SwitchService.TURN_ON,
            Seat.FRONT_LEFT,
            True,
        ),
        (
            "switch.test_auto_seat_climate_left",
            SwitchService.TURN_OFF,
            Seat.FRONT_LEFT,
            False,
        ),
        (
            "switch.test_auto_seat_climate_right",
            SwitchService.TURN_ON,
            Seat.FRONT_RIGHT,
            True,
        ),
        (
            "switch.test_auto_seat_climate_right",
            SwitchService.TURN_OFF,
            Seat.FRONT_RIGHT,
            False,
        ),
    ],
)
async def test_switch_auto_seat_climate_seat_position(
    hass: HomeAssistant,
    normal_config_entry: MockConfigEntry,
    entity_id: str,
    service: SwitchService,
    seat: Seat,
    auto_climate_on: bool,
) -> None:
    """Tests that auto seat climate sends the Seat position."""

    await setup_platform(hass, normal_config_entry, [Platform.SWITCH])

    with patch(
        "tesla_fleet_api.tesla.VehicleFleet.remote_auto_seat_climate_request",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        call.assert_awaited_once_with(seat, auto_climate_on)
        assert call.call_args.args[0] is seat
        assert call.call_args.args[1] is auto_climate_on


async def test_switch_no_scope(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    readonly_config_entry: MockConfigEntry,
) -> None:
    """Tests that the switch entities are correct."""

    await setup_platform(hass, readonly_config_entry, [Platform.SWITCH])
    with pytest.raises(ServiceValidationError, match="Missing vehicle commands scope"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: "switch.test_auto_steering_wheel_heater"},
            blocking=True,
        )
