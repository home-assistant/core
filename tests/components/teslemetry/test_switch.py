"""Test the Teslemetry switch platform."""

from copy import deepcopy
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.const import Seat
from tesla_fleet_api.exceptions import InvalidCommand, InvalidRequest, TeslaFleetError
from teslemetry_stream import Signal

from homeassistant.components.labs import async_update_preview_feature
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.teslemetry.const import (
    DOMAIN,
    LABS_CHARGE_ON_SOLAR_FEATURE,
)
from homeassistant.components.teslemetry.coordinator import (
    ENERGY_CONFIG_INTERVAL,
    VEHICLE_INTERVAL,
)
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from . import (
    assert_entities,
    assert_entities_alt,
    mock_config_entry,
    reload_platform,
    setup_paired_platform,
    setup_platform,
)
from .const import (
    COMMAND_ERRORS,
    COMMAND_OK,
    CONFIG_JSON_APPLIED,
    METADATA,
    VEHICLE_DATA_ALT,
    VIN,
)


async def _async_enable_charge_on_solar_preview_feature(hass: HomeAssistant) -> None:
    """Enable the Teslemetry charge-on-solar preview feature."""
    assert await async_setup_component(hass, "labs", {})
    await async_update_preview_feature(hass, DOMAIN, LABS_CHARGE_ON_SOLAR_FEATURE, True)


async def test_switch(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_legacy: AsyncMock,
) -> None:
    """Tests that the switch entities are correct."""

    entry = await setup_platform(hass, [Platform.SWITCH])
    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


async def test_switch_alt(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
) -> None:
    """Tests that the switch entities are correct."""

    mock_vehicle_data.return_value = VEHICLE_DATA_ALT
    entry = await setup_platform(hass, [Platform.SWITCH])
    assert_entities_alt(hass, entry.entry_id, entity_registry, snapshot)


@pytest.mark.parametrize(
    ("config", "created"),
    [
        pytest.param({"car_type": "models"}, False, id="models"),
        pytest.param({"car_type": "models2"}, False, id="models2"),
        pytest.param({"car_type": "modelx"}, False, id="modelx"),
        pytest.param({"car_type": "model3"}, True, id="model3"),
        pytest.param({"car_type": "tamarind"}, True, id="tamarind"),
        pytest.param({}, True, id="missing"),
    ],
)
async def test_auto_steering_wheel_heat_car_type(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_metadata: AsyncMock,
    config: dict[str, str],
    created: bool,
) -> None:
    """Older Model S and X reject the auto steering wheel heat command."""
    metadata = deepcopy(METADATA)
    metadata["vehicles"][VIN]["config"] = config
    mock_metadata.return_value = metadata

    await setup_platform(hass, [Platform.SWITCH])

    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN,
            "teslemetry",
            f"{VIN}-climate_state_auto_steering_wheel_heat",
        )
        is not None
    ) is created


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("name", "on", "off"),
    [
        ("test_charge", "Vehicle.charge_start", "Vehicle.charge_stop"),
        (
            "test_auto_seat_climate_left",
            "Vehicle.remote_auto_seat_climate_request",
            "Vehicle.remote_auto_seat_climate_request",
        ),
        (
            "test_auto_seat_climate_right",
            "Vehicle.remote_auto_seat_climate_request",
            "Vehicle.remote_auto_seat_climate_request",
        ),
        (
            "test_auto_steering_wheel_heater",
            "Vehicle.remote_auto_steering_wheel_heat_climate_request",
            "Vehicle.remote_auto_steering_wheel_heat_climate_request",
        ),
        (
            "test_defrost",
            "Vehicle.set_preconditioning_max",
            "Vehicle.set_preconditioning_max",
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
            "Vehicle.set_sentry_mode",
            "Vehicle.set_sentry_mode",
        ),
    ],
)
async def test_switch_services(
    hass: HomeAssistant, name: str, on: str, off: str
) -> None:
    """Tests that the switch service calls work."""

    await setup_platform(hass, [Platform.SWITCH])

    entity_id = f"switch.{name}"
    with patch(
        f"tesla_fleet_api.teslemetry.{on}",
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
        f"tesla_fleet_api.teslemetry.{off}",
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


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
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
    entity_id: str,
    service: SwitchService,
    seat: Seat,
    auto_climate_on: bool,
) -> None:
    """Tests that auto seat climate sends the Seat position."""

    await setup_platform(hass, [Platform.SWITCH])

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.remote_auto_seat_climate_request",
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


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("response", COMMAND_ERRORS)
async def test_switch_command_errors(hass: HomeAssistant, response: dict) -> None:
    """Tests that vehicle command failures raise HomeAssistantError."""

    await setup_platform(hass, [Platform.SWITCH])

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.charge_start",
            return_value=response,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.test_charge"},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("service", "method", "reason", "expected"),
    [
        pytest.param(
            SwitchService.TURN_ON,
            "Vehicle.charge_start",
            "is_charging",
            STATE_ON,
            id="charge_start_is_charging",
        ),
        pytest.param(
            SwitchService.TURN_OFF,
            "Vehicle.charge_stop",
            "not_charging",
            STATE_OFF,
            id="charge_stop_not_charging",
        ),
    ],
)
async def test_switch_charge_accepted_reason(
    hass: HomeAssistant, service: str, method: str, reason: str, expected: str
) -> None:
    """Tests that charge commands already in the requested state do not raise."""

    await setup_platform(hass, [Platform.SWITCH])

    with patch(
        f"tesla_fleet_api.teslemetry.{method}",
        return_value={"response": {"result": False, "reason": reason}},
    ) as call:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "switch.test_charge"},
            blocking=True,
        )
    call.assert_called_once()
    assert hass.states.get("switch.test_charge").state == expected


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("side_effect", "message"),
    [
        pytest.param(
            InvalidCommand,
            "Command returned exception: The data request or command is unknown.",
            id="no_data",
        ),
        pytest.param(
            InvalidRequest(
                {"error": "invalid_request", "error_description": "detail from server"}
            ),
            "Command returned exception: detail from server",
            id="error_description",
        ),
        pytest.param(
            InvalidRequest(
                {
                    "response": None,
                    "error": "vehicle rejected the command",
                    "error_description": "",
                }
            ),
            "Command returned exception: vehicle rejected the command",
            id="error",
        ),
        pytest.param(
            InvalidCommand({"error": "invalid_command", "error_description": ""}),
            "Command returned exception: The data request or command is unknown.",
            id="error_is_key",
        ),
        pytest.param(
            InvalidRequest({"response": None}),
            "Command returned exception: The request body is not valid",
            id="no_error_detail",
        ),
    ],
)
async def test_switch_command_exception(
    hass: HomeAssistant,
    side_effect: type[TeslaFleetError] | TeslaFleetError,
    message: str,
) -> None:
    """Tests that an energy command SDK exception raises HomeAssistantError."""

    await setup_platform(hass, [Platform.SWITCH])

    with (
        patch(
            "tesla_fleet_api.teslemetry.EnergySite.storm_mode",
            side_effect=side_effect,
        ),
        pytest.raises(HomeAssistantError, match=f"^{message}$"),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.energy_site_storm_watch"},
            blocking=True,
        )


async def test_switch_streaming(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    mock_add_listener: AsyncMock,
) -> None:
    """Tests that the switch entities with streaming are correct."""

    entry = await setup_platform(hass, [Platform.SWITCH])

    # Stream update
    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.SENTRY_MODE: "SentryModeStateIdle",
                Signal.AUTO_SEAT_CLIMATE_LEFT: True,
                Signal.AUTO_SEAT_CLIMATE_RIGHT: False,
                Signal.HVAC_STEERING_WHEEL_HEAT_AUTO: True,
                Signal.DEFROST_MODE: "DefrostModeStateOff",
                Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    # Reload the entry
    await reload_platform(hass, entry, [Platform.SWITCH])

    # Assert the entities restored their values with concrete assertions
    assert hass.states.get("switch.test_sentry_mode").state == STATE_ON
    assert hass.states.get("switch.test_auto_seat_climate_left").state == STATE_ON
    assert hass.states.get("switch.test_auto_seat_climate_right").state == STATE_OFF
    assert hass.states.get("switch.test_auto_steering_wheel_heater").state == STATE_ON
    assert hass.states.get("switch.test_defrost").state == STATE_OFF
    assert hass.states.get("switch.test_charge").state == STATE_ON


async def test_charge_on_solar_switch_disabled_by_default(
    hass: HomeAssistant,
) -> None:
    """Test charge-on-solar switch is disabled by default."""
    await setup_platform(hass, [Platform.SWITCH])

    assert hass.states.get("switch.test_charge_on_solar") is None


async def test_charge_on_solar_switch_enabled_by_labs(
    hass: HomeAssistant,
) -> None:
    """Test charge-on-solar switch appears when Labs feature is enabled."""
    await _async_enable_charge_on_solar_preview_feature(hass)
    await setup_platform(hass, [Platform.SWITCH])

    assert (state := hass.states.get("switch.test_charge_on_solar")) is not None
    assert state.attributes["assumed_state"] is True


@pytest.mark.parametrize(
    ("service", "enabled", "expected_state"),
    [
        (SwitchService.TURN_ON, True, STATE_ON),
        (SwitchService.TURN_OFF, False, STATE_OFF),
    ],
)
async def test_charge_on_solar_switch_services(
    hass: HomeAssistant,
    service: str,
    enabled: bool,
    expected_state: str,
) -> None:
    """Test charge-on-solar switch service calls use the default lower limit."""
    await _async_enable_charge_on_solar_preview_feature(hass)

    with patch("teslemetry_stream.TeslemetryStreamVehicle.listen_ChargeLimitSoc") as (
        listener
    ):
        listener.return_value = lambda: None
        entry = await setup_platform(hass, [Platform.SWITCH])

        for call in listener.call_args_list:
            call.args[0](91)

        with patch(
            "tesla_fleet_api.teslemetry.Vehicle.charge_on_solar",
            return_value=COMMAND_OK,
        ) as command:
            await hass.services.async_call(
                SWITCH_DOMAIN,
                service,
                {TargetKey.ENTITY_ID: "switch.test_charge_on_solar"},
                blocking=True,
            )
            command.assert_called_once_with(
                enabled=enabled,
                lower_charge_limit=20,
                upper_charge_limit=91,
            )

        assert (state := hass.states.get("switch.test_charge_on_solar")) is not None
        assert state.state == expected_state
        assert state.attributes["assumed_state"] is True

        await reload_platform(hass, entry, [Platform.SWITCH])

        assert (restored := hass.states.get("switch.test_charge_on_solar")) is not None
        assert restored.state == expected_state
        assert restored.attributes["assumed_state"] is True


async def test_charge_on_solar_switch_services_polling(
    hass: HomeAssistant,
    mock_legacy: AsyncMock,
) -> None:
    """Test charge-on-solar switch service calls fetch the polled charge limit."""
    await _async_enable_charge_on_solar_preview_feature(hass)
    await setup_platform(hass, [Platform.SWITCH])

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.charge_on_solar",
        return_value=COMMAND_OK,
    ) as command:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.test_charge_on_solar"},
            blocking=True,
        )
        command.assert_called_once_with(
            enabled=True,
            lower_charge_limit=20,
            upper_charge_limit=80,
        )

    assert (state := hass.states.get("switch.test_charge_on_solar")) is not None
    assert state.state == STATE_ON


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_old_firmware")
async def test_charge_on_solar_switch_services_old_firmware(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a non-polling vehicle below the streaming firmware still fetches the polled charge limit."""
    await _async_enable_charge_on_solar_preview_feature(hass)
    # The charge limit number is the polling entity that keeps the coordinator running.
    await setup_platform(hass, [Platform.SWITCH, Platform.NUMBER])

    # This vehicle's raw poll flag is off, so its coordinator gets no initial
    # refresh; wait for the first poll so the charge limit is known.
    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.charge_on_solar",
        return_value=COMMAND_OK,
    ) as command:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.test_charge_on_solar"},
            blocking=True,
        )
        command.assert_called_once_with(
            enabled=True,
            lower_charge_limit=20,
            upper_charge_limit=80,
        )

    assert (state := hass.states.get("switch.test_charge_on_solar")) is not None
    assert state.state == STATE_ON


async def test_charge_on_solar_switch_uses_lower_limit_number(
    hass: HomeAssistant,
) -> None:
    """Test the switch sends the value set on the lower limit number entity."""
    await _async_enable_charge_on_solar_preview_feature(hass)

    with patch("teslemetry_stream.TeslemetryStreamVehicle.listen_ChargeLimitSoc") as (
        listener
    ):
        listener.return_value = lambda: None
        await setup_platform(hass, [Platform.SWITCH, Platform.NUMBER])

        for call in listener.call_args_list:
            call.args[0](91)
        await hass.async_block_till_done()

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: "number.test_charge_on_solar_lower_limit",
            NumberServiceArgument.VALUE: 40,
        },
        blocking=True,
    )

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.charge_on_solar",
        return_value=COMMAND_OK,
    ) as command:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.test_charge_on_solar"},
            blocking=True,
        )
        command.assert_called_once_with(
            enabled=True,
            lower_charge_limit=40,
            upper_charge_limit=91,
        )


async def test_charge_on_solar_switch_turn_on_uses_restored_charge_limit(
    hass: HomeAssistant,
) -> None:
    """Test turning on after a restart uses the restored charge limit, not a guess."""
    await _async_enable_charge_on_solar_preview_feature(hass)

    with patch("teslemetry_stream.TeslemetryStreamVehicle.listen_ChargeLimitSoc") as (
        listener
    ):
        listener.return_value = lambda: None
        entry = await setup_platform(hass, [Platform.SWITCH])

        for call in listener.call_args_list:
            call.args[0](65)

        await reload_platform(hass, entry, [Platform.SWITCH])

        with patch(
            "tesla_fleet_api.teslemetry.Vehicle.charge_on_solar",
            return_value=COMMAND_OK,
        ) as command:
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SwitchService.TURN_ON,
                {TargetKey.ENTITY_ID: "switch.test_charge_on_solar"},
                blocking=True,
            )
            command.assert_called_once_with(
                enabled=True,
                lower_charge_limit=20,
                upper_charge_limit=65,
            )


async def test_charge_on_solar_switch_uses_limit_when_number_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the switch still sends the user's limit once the number entity is registry-disabled."""
    await _async_enable_charge_on_solar_preview_feature(hass)

    with patch("teslemetry_stream.TeslemetryStreamVehicle.listen_ChargeLimitSoc") as (
        listener
    ):
        listener.return_value = lambda: None
        entry = await setup_platform(hass, [Platform.SWITCH, Platform.NUMBER])

        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: "number.test_charge_on_solar_lower_limit",
                NumberServiceArgument.VALUE: 35,
            },
            blocking=True,
        )

        entity_registry.async_update_entity(
            "number.test_charge_on_solar_lower_limit",
            disabled_by=er.RegistryEntryDisabler.USER,
        )
        await hass.async_block_till_done()

        await reload_platform(hass, entry, [Platform.SWITCH, Platform.NUMBER])

    assert hass.states.get("number.test_charge_on_solar_lower_limit") is None

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.charge_on_solar",
        return_value=COMMAND_OK,
    ) as command:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.test_charge_on_solar"},
            blocking=True,
        )
        command.assert_called_once_with(
            enabled=True,
            lower_charge_limit=35,
            upper_charge_limit=None,
        )


async def test_charge_on_solar_switch_uses_stored_limit_when_number_disabled(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the switch sends the stored limit after a restart with the number long disabled."""
    await _async_enable_charge_on_solar_preview_feature(hass)
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    # No restore state exists for the disabled number, as once it has expired.
    hass_storage[f"{DOMAIN}.charge_on_solar.{entry.entry_id}"] = {
        "version": 1,
        "data": {VIN: {"enabled": False, "lower_limit": 35, "charge_limit_soc": None}},
    }
    entity_registry.async_get_or_create(
        NUMBER_DOMAIN,
        DOMAIN,
        f"{VIN}-charge_on_solar_lower_limit",
        config_entry=entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    with patch(
        "homeassistant.components.teslemetry.PLATFORMS",
        [Platform.SWITCH, Platform.NUMBER],
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("number.test_charge_on_solar_lower_limit") is None
    assert (state := hass.states.get("switch.test_charge_on_solar")) is not None
    assert state.state == STATE_OFF

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.charge_on_solar",
        return_value=COMMAND_OK,
    ) as command:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.test_charge_on_solar"},
            blocking=True,
        )
        command.assert_called_once_with(
            enabled=True,
            lower_charge_limit=35,
            upper_charge_limit=None,
        )


async def test_charge_on_solar_switch_turn_on_omits_unknown_charge_limit(
    hass: HomeAssistant,
) -> None:
    """Test turning on omits the upper limit rather than guessing when unknown."""
    await _async_enable_charge_on_solar_preview_feature(hass)

    with patch("teslemetry_stream.TeslemetryStreamVehicle.listen_ChargeLimitSoc") as (
        listener
    ):
        listener.return_value = lambda: None
        await setup_platform(hass, [Platform.SWITCH])

        with patch(
            "tesla_fleet_api.teslemetry.Vehicle.charge_on_solar",
            return_value=COMMAND_OK,
        ) as command:
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SwitchService.TURN_ON,
                {TargetKey.ENTITY_ID: "switch.test_charge_on_solar"},
                blocking=True,
            )
            command.assert_called_once_with(
                enabled=True,
                lower_charge_limit=20,
                upper_charge_limit=None,
            )


async def test_disable_charge_on_solar_preview_removes_registry_entries(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disabling preview removes charge-on-solar switch from entity registry."""
    await _async_enable_charge_on_solar_preview_feature(hass)
    entry = await setup_platform(hass, [Platform.SWITCH])

    assert entity_registry.async_get("switch.test_charge_on_solar") is not None

    with patch.object(hass.config_entries, "async_schedule_reload"):
        await async_update_preview_feature(
            hass, DOMAIN, LABS_CHARGE_ON_SOLAR_FEATURE, False
        )
        await hass.async_block_till_done()

    await reload_platform(hass, entry, [Platform.SWITCH])

    assert entity_registry.async_get("switch.test_charge_on_solar") is None


@pytest.mark.parametrize(
    ("defrost_mode", "expected_state"),
    [
        pytest.param("DefrostModeStateOff", STATE_OFF, id="off"),
        pytest.param("DefrostModeStateNormal", STATE_ON, id="normal"),
        pytest.param("DefrostModeStateMax", STATE_ON, id="max"),
        pytest.param("DefrostModeStateAutoDefog", STATE_OFF, id="auto_defog"),
        pytest.param("DefrostModeStateUnknown", STATE_OFF, id="unknown"),
    ],
)
async def test_switch_defrost_streaming(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    mock_add_listener: AsyncMock,
    defrost_mode: str,
    expected_state: str,
) -> None:
    """Tests that only Normal and Max defrost turn the defrost switch on."""

    await setup_platform(hass, [Platform.SWITCH])

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {Signal.DEFROST_MODE: defrost_mode},
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    assert hass.states.get("switch.test_defrost").state == expected_state


SOLAR_CURTAILMENT_ENTITY_ID = "switch.energy_site_solar_curtailment"


async def test_solar_curtailment_switch_unknown_from_cloud(hass: HomeAssistant) -> None:
    """Test solar curtailment is unknown when only cloud site_info reports the site."""
    await setup_platform(hass, [Platform.SWITCH])

    assert hass.states.get(SOLAR_CURTAILMENT_ENTITY_ID).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("service", "enabled", "expected_state"),
    [
        pytest.param(SwitchService.TURN_ON, True, STATE_ON, id="turn_on"),
        pytest.param(SwitchService.TURN_OFF, False, STATE_OFF, id="turn_off"),
    ],
)
async def test_solar_curtailment_switch_cloud(
    hass: HomeAssistant, service: str, enabled: bool, expected_state: str
) -> None:
    """Test solar curtailment is sent through Teslemetry for a paired site."""
    await setup_platform(hass, [Platform.SWITCH])

    with patch(
        "tesla_fleet_api.teslemetry.EnergySite.set_on_grid_solar_curtailment",
        return_value=CONFIG_JSON_APPLIED,
    ) as call:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: SOLAR_CURTAILMENT_ENTITY_ID},
            blocking=True,
        )
    call.assert_awaited_once_with(enabled)
    assert hass.states.get(SOLAR_CURTAILMENT_ENTITY_ID).state == expected_state


@pytest.mark.parametrize(
    ("service", "enabled", "expected_state"),
    [
        pytest.param(SwitchService.TURN_ON, True, STATE_ON, id="turn_on"),
        pytest.param(SwitchService.TURN_OFF, False, STATE_OFF, id="turn_off"),
    ],
)
async def test_solar_curtailment_switch_local(
    hass: HomeAssistant, service: str, enabled: bool, expected_state: str
) -> None:
    """Test solar curtailment is sent to the local gateway of a site with local control."""
    await setup_paired_platform(hass, [Platform.SWITCH])

    with (
        patch(
            "tesla_fleet_api.tesla.powerwall.PowerwallEnergySite.set_on_grid_solar_curtailment",
            return_value=CONFIG_JSON_APPLIED,
        ) as local,
        patch(
            "tesla_fleet_api.teslemetry.EnergySite.set_on_grid_solar_curtailment"
        ) as cloud,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: SOLAR_CURTAILMENT_ENTITY_ID},
            blocking=True,
        )
    local.assert_awaited_once_with(enabled)
    cloud.assert_not_called()
    assert hass.states.get(SOLAR_CURTAILMENT_ENTITY_ID).state == expected_state


@pytest.mark.parametrize(
    ("enabled", "expected_state"),
    [pytest.param(True, STATE_ON, id="on"), pytest.param(False, STATE_OFF, id="off")],
)
async def test_solar_curtailment_switch_from_local_config(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_local_config: AsyncMock,
    enabled: bool,
    expected_state: str,
) -> None:
    """Test solar curtailment follows the local gateway's config.json."""
    mock_powerwall_local_config.return_value = {
        "on_grid_solar_curtailment_enabled": enabled
    }
    await setup_paired_platform(hass, [Platform.SWITCH])

    freezer.tick(ENERGY_CONFIG_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(SOLAR_CURTAILMENT_ENTITY_ID).state == expected_state
