"""Tests for the Flexit Nordic (BACnet) number entities."""

from datetime import timedelta
from unittest.mock import AsyncMock

from flexit_bacnet import DecodingError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.flexit_bacnet.const import DOMAIN
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow

from . import setup_with_selected_platforms

ENTITY_ID = "number.device_name_fireplace_supply_fan_setpoint"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_numbers(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test number states are correctly collected from library."""

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.NUMBER])

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_numbers_implementation(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the number can be changed."""

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.NUMBER])

    mock_flexit_bacnet.fan_setpoint_supply_air_fire = 60

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            NumberServiceArgument.VALUE: 60,
        },
        blocking=True,
    )

    mocked_method = mock_flexit_bacnet.set_fan_setpoint_supply_air_fire
    assert len(mocked_method.mock_calls) == 1
    assert hass.states.get(ENTITY_ID).state == "60"

    mock_flexit_bacnet.fan_setpoint_supply_air_fire = 40

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            NumberServiceArgument.VALUE: 40,
        },
        blocking=True,
    )

    mocked_method = mock_flexit_bacnet.set_fan_setpoint_supply_air_fire
    assert len(mocked_method.mock_calls) == 2
    assert hass.states.get(ENTITY_ID).state == "40"

    # Error recovery, when setting the value
    mock_flexit_bacnet.set_fan_setpoint_supply_air_fire.side_effect = DecodingError

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                NumberServiceArgument.VALUE: 40,
            },
            blocking=True,
        )

    mocked_method = mock_flexit_bacnet.set_fan_setpoint_supply_air_fire
    assert len(mocked_method.mock_calls) == 3

    mock_flexit_bacnet.set_fan_setpoint_supply_air_fire.side_effect = None
    mock_flexit_bacnet.fan_setpoint_supply_air_fire = 30

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            NumberServiceArgument.VALUE: 30,
        },
        blocking=True,
    )

    assert hass.states.get(ENTITY_ID).state == "30"


@pytest.mark.parametrize(
    ("property_name", "entity_id"),
    [
        pytest.param(
            "fan_setpoint_supply_air_fire",
            ENTITY_ID,
            id="missing_value",
        ),
        pytest.param(
            "fan_setpoint_extract_air_home",
            "number.device_name_away_extract_fan_setpoint",
            id="missing_maximum",
        ),
        pytest.param(
            "fan_setpoint_supply_air_away",
            "number.device_name_home_supply_fan_setpoint",
            id="missing_minimum",
        ),
    ],
)
async def test_missing_number_property(
    hass: HomeAssistant,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    property_name: str,
    entity_id: str,
) -> None:
    """Test missing number values or limits make controls unavailable."""
    initial_value = getattr(mock_flexit_bacnet, property_name)
    setattr(mock_flexit_bacnet, property_name, None)

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.NUMBER])

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    setattr(mock_flexit_bacnet, property_name, initial_value)
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass, utcnow())
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("entity_id", "value", "method", "expected"),
    [
        pytest.param(
            "number.device_name_humidity_rise_switch_off_point",
            -0.5,
            "set_dehumidification_slope_switch_off",
            -0.5,
            id="fractional_setting",
        ),
        pytest.param(
            "number.device_name_dehumidification_maximum_runtime",
            90,
            "set_dehumidification_max_runtime",
            90,
            id="integer_setting",
        ),
    ],
)
async def test_setting_value_type(
    hass: HomeAssistant,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    value: float,
    method: str,
    expected: float,
) -> None:
    """Test settings keep fractional values and integer settings get integers."""
    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.NUMBER])

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: value},
        blocking=True,
    )

    mocked_method = getattr(mock_flexit_bacnet, method)
    mocked_method.assert_awaited_once_with(expected)
    assert type(mocked_method.await_args.args[0]) is type(expected)


@pytest.mark.parametrize(
    ("entity_id", "method", "allowed", "rejected"),
    [
        pytest.param(
            "number.device_name_free_cooling_start_difference",
            "set_free_cooling_dt_enable_start",
            2.5,
            2.0,
            id="start_above_stop",
        ),
        pytest.param(
            "number.device_name_free_cooling_stop_difference",
            "set_free_cooling_dt_disable",
            3.5,
            4.0,
            id="stop_below_start",
        ),
    ],
)
async def test_free_cooling_difference_limits(
    hass: HomeAssistant,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    method: str,
    allowed: float,
    rejected: float,
) -> None:
    """Test the start difference always stays above the stop difference."""
    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.NUMBER])
    mocked_method = getattr(mock_flexit_bacnet, method)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: rejected},
            blocking=True,
        )
    mocked_method.assert_not_awaited()

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: allowed},
        blocking=True,
    )
    mocked_method.assert_awaited_once_with(allowed)


@pytest.mark.parametrize(
    ("property_name", "unique_id"),
    [
        pytest.param(
            "humidity_setpoint_home",
            "0000-0001-humidity_setpoint_home",
            id="humidity_setpoint_home",
        ),
        pytest.param(
            "humidity_setpoint_away",
            "0000-0001-humidity_setpoint_away",
            id="humidity_setpoint_away",
        ),
        pytest.param(
            "humidity_setpoint_high",
            "0000-0001-humidity_setpoint_high",
            id="humidity_setpoint_high",
        ),
        pytest.param(
            "dehumidification_slope_switch_on",
            "0000-0001-dehumidification_slope_switch_on",
            id="dehumidification_slope_switch_on",
        ),
        pytest.param(
            "dehumidification_slope_switch_off",
            "0000-0001-dehumidification_slope_switch_off",
            id="dehumidification_slope_switch_off",
        ),
        pytest.param(
            "dehumidification_slope_on_delay",
            "0000-0001-dehumidification_slope_on_delay",
            id="dehumidification_slope_on_delay",
        ),
        pytest.param(
            "dehumidification_switch_off_delay",
            "0000-0001-dehumidification_switch_off_delay",
            id="dehumidification_switch_off_delay",
        ),
        pytest.param(
            "dehumidification_max_runtime",
            "0000-0001-dehumidification_max_runtime",
            id="dehumidification_max_runtime",
        ),
        pytest.param(
            "free_cooling_extract_temp_setpoint",
            "0000-0001-free_cooling_extract_air_setpoint",
            id="free_cooling_extract_air_setpoint",
        ),
        pytest.param(
            "free_cooling_outside_temp_limit",
            "0000-0001-free_cooling_outside_air_limit",
            id="free_cooling_outside_air_limit",
        ),
        pytest.param(
            "free_cooling_dt_enable_start",
            "0000-0001-free_cooling_start_difference",
            id="free_cooling_start_difference",
        ),
        pytest.param(
            "free_cooling_dt_disable",
            "0000-0001-free_cooling_stop_difference",
            id="free_cooling_stop_difference",
        ),
        pytest.param(
            "free_cooling_dt_disable",
            "0000-0001-free_cooling_start_difference",
            id="free_cooling_start_difference_without_stop",
        ),
        pytest.param(
            "free_cooling_dt_enable_start",
            "0000-0001-free_cooling_stop_difference",
            id="free_cooling_stop_difference_without_start",
        ),
    ],
)
async def test_setting_not_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
    property_name: str,
    unique_id: str,
) -> None:
    """Test settings are not created on units without the object."""
    setattr(mock_flexit_bacnet, property_name, None)

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.NUMBER])

    assert hass.states.get(ENTITY_ID)
    assert not entity_registry.async_get_entity_id(Platform.NUMBER, DOMAIN, unique_id)
