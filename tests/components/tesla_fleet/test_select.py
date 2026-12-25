"""Test the Tesla Fleet select platform."""

from copy import deepcopy
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.const import EnergyExportMode, EnergyOperationMode
from tesla_fleet_api.exceptions import VehicleOffline

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.tesla_fleet.coordinator import ENERGY_INTERVAL
from homeassistant.components.tesla_fleet.select import HIGH, LOW, OFF
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import assert_entities, setup_platform
from .const import COMMAND_OK, SITE_INFO, VEHICLE_DATA_ALT

EXPORT_RULE_ENTITY_ID = "select.energy_site_allow_export"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_select(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the select entities are correct."""

    await setup_platform(hass, normal_config_entry, [Platform.SELECT])
    assert_entities(hass, normal_config_entry.entry_id, entity_registry, snapshot)


async def test_select_offline(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the select entities are correct when offline."""

    mock_vehicle_data.side_effect = VehicleOffline
    await setup_platform(hass, normal_config_entry, [Platform.SELECT])
    state = hass.states.get("select.test_seat_heater_front_left")
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("field", "entity_id", "value"),
    [
        pytest.param(
            "steering_wheel_heat_level",
            "select.test_steering_wheel_heater",
            3,
            id="steering_wheel_heater",
        ),
        pytest.param(
            "seat_heater_left",
            "select.test_seat_heater_front_left",
            4,
            id="seat_heater",
        ),
    ],
)
async def test_select_heat_level_out_of_range(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    normal_config_entry: MockConfigEntry,
    field: str,
    entity_id: str,
    value: int,
) -> None:
    """Tests that a heat level beyond the last modeled option clamps to it."""

    data = deepcopy(VEHICLE_DATA_ALT)
    data["response"]["climate_state"][field] = value
    mock_vehicle_data.return_value = data

    await setup_platform(hass, normal_config_entry, [Platform.SELECT])

    state = hass.states.get(entity_id)
    assert state.state == HIGH


async def test_select_services(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the select services work."""
    mock_vehicle_data.return_value = VEHICLE_DATA_ALT
    await setup_platform(hass, normal_config_entry, [Platform.SELECT])

    entity_id = "select.test_seat_heater_front_left"
    with (
        patch(
            "tesla_fleet_api.tesla.VehicleFleet.remote_seat_heater_request",
            return_value=COMMAND_OK,
        ) as remote_seat_heater_request,
        patch(
            "tesla_fleet_api.tesla.VehicleFleet.auto_conditioning_start",
            return_value=COMMAND_OK,
        ) as auto_conditioning_start,
    ):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: entity_id,
                SelectServiceArgument.OPTION: LOW,
            },
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == LOW
        auto_conditioning_start.assert_called_once()
        remote_seat_heater_request.assert_called_once()

    entity_id = "select.test_steering_wheel_heater"
    with (
        patch(
            "tesla_fleet_api.tesla.VehicleFleet.remote_steering_wheel_heat_level_request",
            return_value=COMMAND_OK,
        ) as remote_steering_wheel_heat_level_request,
        patch(
            "tesla_fleet_api.tesla.VehicleFleet.auto_conditioning_start",
            return_value=COMMAND_OK,
        ) as auto_conditioning_start,
    ):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: entity_id,
                SelectServiceArgument.OPTION: LOW,
            },
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == LOW
        auto_conditioning_start.assert_called_once()
        remote_steering_wheel_heat_level_request.assert_called_once()

    entity_id = "select.energy_site_operation_mode"
    with patch(
        "tesla_fleet_api.tesla.EnergySite.operation",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: entity_id,
                SelectServiceArgument.OPTION: EnergyOperationMode.AUTONOMOUS.value,
            },
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == EnergyOperationMode.AUTONOMOUS.value
        call.assert_called_once()

    entity_id = "select.energy_site_allow_export"
    with patch(
        "tesla_fleet_api.tesla.EnergySite.grid_import_export",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: entity_id,
                SelectServiceArgument.OPTION: EnergyExportMode.BATTERY_OK.value,
            },
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == EnergyExportMode.BATTERY_OK.value
        call.assert_called_once()


@pytest.mark.parametrize(
    ("option", "level"),
    [
        pytest.param(OFF, 0, id="off"),
        pytest.param(LOW, 1, id="low"),
        pytest.param(HIGH, 3, id="high"),
    ],
)
async def test_select_steering_wheel_heat_level(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    normal_config_entry: MockConfigEntry,
    option: str,
    level: int,
) -> None:
    """Tests that the steering wheel heater sends the levels Tesla expects."""
    mock_vehicle_data.return_value = VEHICLE_DATA_ALT
    await setup_platform(hass, normal_config_entry, [Platform.SELECT])

    entity_id = "select.test_steering_wheel_heater"
    with (
        patch(
            "tesla_fleet_api.tesla.VehicleFleet.remote_steering_wheel_heat_level_request",
            return_value=COMMAND_OK,
        ) as remote_steering_wheel_heat_level_request,
        patch(
            "tesla_fleet_api.tesla.VehicleFleet.auto_conditioning_start",
            return_value=COMMAND_OK,
        ),
    ):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: entity_id,
                SelectServiceArgument.OPTION: option,
            },
            blocking=True,
        )
    remote_steering_wheel_heat_level_request.assert_called_once_with(level)
    assert hass.states.get(entity_id).state == option


@pytest.mark.parametrize(
    ("initial_rule", "components", "expected_state"),
    [
        pytest.param(
            EnergyExportMode.BATTERY_OK.value,
            {},
            EnergyExportMode.BATTERY_OK.value,
            id="keeps_last_rule",
        ),
        pytest.param(
            EnergyExportMode.BATTERY_OK.value,
            {"non_export_configured": True},
            EnergyExportMode.NEVER.value,
            id="export_disabled",
        ),
        pytest.param(
            EnergyExportMode.NEVER.value,
            {},
            STATE_UNKNOWN,
            id="export_not_disabled",
        ),
    ],
)
async def test_select_export_rule_omitted(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_site_info: AsyncMock,
    normal_config_entry: MockConfigEntry,
    initial_rule: str,
    components: dict[str, bool],
    expected_state: str,
) -> None:
    """Tests the export rule when the energy site stops reporting it."""
    site_info = deepcopy(SITE_INFO)
    site_info["response"]["components"]["customer_preferred_export_rule"] = initial_rule
    mock_site_info.side_effect = None
    mock_site_info.return_value = site_info
    await setup_platform(hass, normal_config_entry, [Platform.SELECT])
    assert hass.states.get(EXPORT_RULE_ENTITY_ID).state == initial_rule

    # Tesla drops the export rule from site_info while the site is in a VPP
    site_info = deepcopy(site_info)
    del site_info["response"]["components"]["customer_preferred_export_rule"]
    site_info["response"]["components"].update(components)
    mock_site_info.return_value = site_info
    freezer.tick(ENERGY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(EXPORT_RULE_ENTITY_ID).state == expected_state
