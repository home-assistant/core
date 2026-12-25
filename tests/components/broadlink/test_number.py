"""Tests for Broadlink number entities."""

import asyncio
from typing import Any

import pytest
from pytest_homeassistant.common import mock_restore_cache_with_extra_data

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import EntityCategory, Platform, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from . import get_device

FULL_STATUS = {
    "power": 1,
    "auto_mode": 1,
    "loop_mode": 2,
    "sensor": 0,
    "osv": 42,
    "dif": 2,
    "svh": 35,
    "svl": 5,
    "room_temp_adj": -0.5,
    "fre": 0,
    "poweron": 1,
    "room_temp": 21.5,
    "thermostat_temp": 22.0,
}


@pytest.mark.parametrize(
    ("entity_id", "expected_state", "new_value", "expected_svh", "expected_svl"),
    [
        pytest.param("number.guest_room_minimum_setpoint", "5", 10, 35, 10, id="min"),
        pytest.param("number.guest_room_maximum_setpoint", "35", 30, 30, 5, id="max"),
    ],
)
async def test_setpoint_limits(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    expected_state: str,
    new_value: int,
    expected_svh: int,
    expected_svl: int,
) -> None:
    """Test reading and writing the Hysen setpoint limits."""
    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    mock_api.get_full_status.return_value = FULL_STATUS
    mock_setup = await device.setup_entry(hass, mock_api=mock_api)

    entry = entity_registry.async_get(entity_id)
    assert entry.entity_category is EntityCategory.CONFIG
    assert hass.states.get(entity_id).state == expected_state

    # The device was switched to manual mode since the last poll.
    mock_setup.api.get_full_status.return_value = {**FULL_STATUS, "auto_mode": 0}

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: entity_id,
            NumberServiceArgument.VALUE: new_value,
        },
        blocking=True,
    )

    # The other advanced settings must be sent back as currently on the device,
    # including the mode byte that get_full_status reports as two nibbles.
    mock_setup.api.set_advanced.assert_awaited_once_with(
        loop_mode=0x20,
        sensor=0,
        osv=42,
        dif=2,
        svh=expected_svh,
        svl=expected_svl,
        adj=-0.5,
        fre=0,
        poweron=1,
    )


@pytest.mark.parametrize(
    ("entity_id", "value"),
    [
        pytest.param("number.guest_room_minimum_setpoint", 36, id="min_above_max"),
        pytest.param("number.guest_room_maximum_setpoint", 19, id="max_below_min"),
    ],
)
async def test_setpoint_limits_inverted(
    hass: HomeAssistant, entity_id: str, value: int
) -> None:
    """Test the minimum setpoint cannot be set above the maximum."""
    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    mock_api.get_full_status.return_value = {**FULL_STATUS, "svl": 20, "svh": 35}
    mock_setup = await device.setup_entry(hass, mock_api=mock_api)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: entity_id,
                NumberServiceArgument.VALUE: value,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "setpoint_limits_inverted"
    mock_setup.api.set_advanced.assert_not_awaited()


async def test_setpoint_limits_fahrenheit(hass: HomeAssistant) -> None:
    """Test a limit set in Fahrenheit is rounded to the nearest degree Celsius."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    mock_api.get_full_status.return_value = FULL_STATUS
    mock_setup = await device.setup_entry(hass, mock_api=mock_api)

    # 73 °F is 22.78 °C.
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: "number.guest_room_maximum_setpoint",
            NumberServiceArgument.VALUE: 73,
        },
        blocking=True,
    )

    assert mock_setup.api.set_advanced.await_args.kwargs["svh"] == 23


async def test_setpoint_limits_concurrent(hass: HomeAssistant) -> None:
    """Test concurrent changes to both limits are both kept."""
    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    mock_api.get_full_status.return_value = FULL_STATUS
    mock_setup = await device.setup_entry(hass, mock_api=mock_api)

    status = dict(FULL_STATUS)

    async def get_full_status() -> dict[str, Any]:
        return dict(status)

    async def set_advanced(**settings: Any) -> None:
        # Let the other request run before the device applies this one.
        await asyncio.sleep(0)
        status.update(svh=settings["svh"], svl=settings["svl"])

    mock_setup.api.get_full_status.side_effect = get_full_status
    mock_setup.api.set_advanced.side_effect = set_advanced

    await asyncio.gather(
        *(
            hass.services.async_call(
                NUMBER_DOMAIN,
                NumberService.SET_VALUE,
                {
                    TargetKey.ENTITY_ID: entity_id,
                    NumberServiceArgument.VALUE: value,
                },
                blocking=True,
            )
            for entity_id, value in (
                ("number.guest_room_minimum_setpoint", 10),
                ("number.guest_room_maximum_setpoint", 30),
            )
        )
    )

    assert (status["svl"], status["svh"]) == (10, 30)


NUMBER_ENTITY_ID = "number.garage_custom_rf_learning_frequency"


async def test_rf_learn_custom_frequency_number(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the custom RF learning frequency of an RM4 pro."""
    mock_setup = await get_device("Garage").setup_entry(hass)
    numbers = [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_setup.entry.entry_id
        )
        if entry.domain == Platform.NUMBER
    ]
    assert [number.entity_id for number in numbers] == [NUMBER_ENTITY_ID]
    assert numbers[0].entity_category is EntityCategory.CONFIG
    assert numbers[0].translation_key == "rf_learn_custom_frequency"

    state = hass.states.get(NUMBER_ENTITY_ID)
    assert float(state.state) == 433.92
    assert state.attributes["unit_of_measurement"] == "MHz"
    assert state.attributes["min"] == 305.0
    assert state.attributes["max"] == 438.0

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: NUMBER_ENTITY_ID, NumberServiceArgument.VALUE: 310.0},
        blocking=True,
    )
    assert float(hass.states.get(NUMBER_ENTITY_ID).state) == 310.0
    # Setting the frequency talks to nothing; it applies to the next learn.
    assert mock_setup.api.find_rf_packet.call_count == 0


@pytest.mark.parametrize("value", [335.001, 400.0, 433.419])
async def test_rf_learn_custom_frequency_refuses_the_gap(
    hass: HomeAssistant, value: float
) -> None:
    """Test a frequency between the two bands is refused when it is set."""
    await get_device("Garage").setup_entry(hass)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: NUMBER_ENTITY_ID,
                NumberServiceArgument.VALUE: value,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "rf_learn_frequency_not_supported"
    assert float(hass.states.get(NUMBER_ENTITY_ID).state) == 433.92


@pytest.mark.parametrize("name", ["Office", "Entrance"])
async def test_rf_learn_custom_frequency_not_on_other_remotes(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    name: str,
) -> None:
    """Test remotes other than the RM4 pro have no number entities."""
    mock_setup = await get_device(name).setup_entry(hass)
    assert not [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_setup.entry.entry_id
        )
        if entry.domain == Platform.NUMBER
    ]


async def test_rf_learn_custom_frequency_restored(hass: HomeAssistant) -> None:
    """Test the custom frequency survives a restart."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(NUMBER_ENTITY_ID, "315.5"),
                {
                    "native_max_value": 438.0,
                    "native_min_value": 305.0,
                    "native_step": 0.001,
                    "native_unit_of_measurement": "MHz",
                    "native_value": 315.5,
                },
            )
        ],
    )

    await get_device("Garage").setup_entry(hass)

    assert float(hass.states.get(NUMBER_ENTITY_ID).state) == 315.5
