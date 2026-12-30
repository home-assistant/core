"""Test the Tessie number platform."""

from typing import Any
from unittest.mock import patch

import pytest
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.exceptions import UnsupportedVehicle

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import Platform, TargetKey, UnitOfSpeed
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .common import (
    ERROR_UNKNOWN,
    TEST_RESPONSE,
    TEST_RESPONSE_ERROR,
    assert_entities,
    setup_platform,
)


async def test_numbers(
    hass: HomeAssistant, snapshot: SnapshotAssertion, entity_registry: er.EntityRegistry
) -> None:
    """Tests that the number entities are correct."""

    entry = await setup_platform(hass, [Platform.NUMBER])

    assert_entities(hass, entry.entry_id, entity_registry, snapshot)

    # Test number set value functions
    entity_id = "number.test_charge_current"
    with patch(
        "tesla_fleet_api.tessie.Vehicle.tessie_set_charging_amps",
        return_value=TEST_RESPONSE,
    ) as mock_set_charging_amps:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: [entity_id],
                NumberServiceArgument.VALUE: 16,
            },
            blocking=True,
        )
        mock_set_charging_amps.assert_awaited_once_with(amps=16)
    assert hass.states.get(entity_id).state == "16"

    entity_id = "number.test_charge_limit"
    with patch(
        "tesla_fleet_api.tessie.Vehicle.set_charge_limit",
        return_value=TEST_RESPONSE,
    ) as mock_set_charge_limit:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: [entity_id],
                NumberServiceArgument.VALUE: 85.7,
            },
            blocking=True,
        )
        mock_set_charge_limit.assert_awaited_once_with(percent=85)
    assert hass.states.get(entity_id).state == "85"

    entity_id = "number.energy_site_backup_reserve"
    with patch(
        "tesla_fleet_api.tessie.EnergySite.backup",
        return_value=TEST_RESPONSE,
    ) as call:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: entity_id,
                NumberServiceArgument.VALUE: 80,
            },
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == "80"
        call.assert_awaited_once_with(80)

    entity_id = "number.energy_site_off_grid_reserve"
    with patch(
        "tesla_fleet_api.tessie.EnergySite.off_grid_vehicle_charging_reserve",
        return_value=TEST_RESPONSE,
    ) as call:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: entity_id,
                NumberServiceArgument.VALUE: 88,
            },
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == "88"
        call.assert_awaited_once_with(88)


@pytest.mark.parametrize(
    ("unit", "mph", "expected"),
    [
        (UnitOfSpeed.KILOMETERS_PER_HOUR, 110, 177.0),
        (UnitOfSpeed.METERS_PER_SECOND, 111, 49.6),
    ],
)
async def test_speed_limit_round_trip(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    unit: UnitOfSpeed,
    mph: int,
    expected: float,
) -> None:
    """Setting the displayed limit preserves the whole mph value."""
    await setup_platform(hass, [Platform.NUMBER])
    entity_id = "number.test_speed_limit"

    async def set_limit(value: float) -> None:
        with patch(
            "tesla_fleet_api.tessie.Vehicle.set_speed_limit",
            return_value=TEST_RESPONSE,
        ) as mock_set_speed_limit:
            await hass.services.async_call(
                NUMBER_DOMAIN,
                NumberService.SET_VALUE,
                {
                    TargetKey.ENTITY_ID: [entity_id],
                    NumberServiceArgument.VALUE: value,
                },
                blocking=True,
            )
            mock_set_speed_limit.assert_awaited_once_with(mph=mph)

    await set_limit(mph)
    assert float(hass.states.get(entity_id).state) == mph
    entity_registry.async_update_entity_options(
        entity_id, NUMBER_DOMAIN, {"unit_of_measurement": unit}
    )
    await hass.async_block_till_done()
    displayed = float(hass.states.get(entity_id).state)
    await set_limit(displayed)
    assert displayed == expected
    assert float(hass.states.get(entity_id).state) == expected


@pytest.mark.parametrize(
    ("failure", "translation_key"),
    [
        pytest.param(ERROR_UNKNOWN, "cannot_connect", id="connection"),
        pytest.param(UnsupportedVehicle(), "command_failed", id="unsupported"),
        pytest.param(TEST_RESPONSE_ERROR, "command_failed", id="rejected"),
        pytest.param(
            {"response": TEST_RESPONSE_ERROR}, "command_failed", id="fleet_rejected"
        ),
    ],
)
@pytest.mark.parametrize(
    ("entity_id", "method", "value", "kwargs"),
    [
        pytest.param(
            "number.test_charge_current",
            "tessie_set_charging_amps",
            16,
            {"amps": 16},
            id="charge_current",
        ),
        pytest.param(
            "number.test_charge_limit",
            "set_charge_limit",
            85,
            {"percent": 85},
            id="charge_limit",
        ),
        pytest.param(
            "number.test_speed_limit",
            "set_speed_limit",
            60,
            {"mph": 60},
            id="speed_limit",
        ),
    ],
)
async def test_number_errors(
    hass: HomeAssistant,
    entity_id: str,
    method: str,
    value: float,
    kwargs: dict[str, int],
    failure: Exception | dict[str, Any],
    translation_key: str,
) -> None:
    """Tests that number command errors are handled."""

    await setup_platform(hass, [Platform.NUMBER])
    initial_state = hass.states.get(entity_id).state

    with (
        patch(
            f"tesla_fleet_api.tessie.Vehicle.{method}",
            side_effect=[failure],
        ) as call,
        pytest.raises(HomeAssistantError) as error,
    ):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: entity_id,
                NumberServiceArgument.VALUE: value,
            },
            blocking=True,
        )
    call.assert_awaited_once_with(**kwargs)
    assert error.value.translation_domain == "tessie"
    assert error.value.translation_key == translation_key
    assert hass.states.get(entity_id).state == initial_state
