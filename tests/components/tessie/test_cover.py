"""Test the Tessie cover platform."""

from copy import deepcopy
from unittest.mock import AsyncMock, patch

import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverService,
    CoverState,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .common import (
    ERROR_UNKNOWN,
    TEST_RESPONSE,
    TEST_RESPONSE_ERROR,
    TEST_STATE_OF_ALL_VEHICLES,
    assert_entities,
    setup_platform,
)


async def test_covers(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Tests that the window cover entity is correct."""

    entry = await setup_platform(hass, [Platform.COVER])

    assert_entities(hass, entry.entry_id, entity_registry, snapshot)

    for entity_id, openfunc, closefunc in (
        (
            "cover.test_vent_windows",
            "tesla_fleet_api.tessie.Vehicle.vent_windows",
            "tesla_fleet_api.tessie.Vehicle.close_windows",
        ),
        (
            "cover.test_charge_port_door",
            "tesla_fleet_api.tessie.Vehicle.open_charge_port",
            "tesla_fleet_api.tessie.Vehicle.close_charge_port",
        ),
        (
            "cover.test_frunk",
            "tesla_fleet_api.tessie.Vehicle.open_front_trunk",
            None,
        ),
        (
            "cover.test_trunk",
            "tesla_fleet_api.tessie.Vehicle.open_rear_trunk",
            "tesla_fleet_api.tessie.Vehicle.close_rear_trunk",
        ),
        (
            "cover.test_sunroof",
            "tesla_fleet_api.tessie.Vehicle.vent_sunroof",
            "tesla_fleet_api.tessie.Vehicle.close_sunroof",
        ),
    ):
        # Test open windows
        if openfunc:
            with patch(openfunc, return_value=TEST_RESPONSE) as mock_open:
                await hass.services.async_call(
                    COVER_DOMAIN,
                    CoverService.OPEN,
                    {TargetKey.ENTITY_ID: [entity_id]},
                    blocking=True,
                )
                mock_open.assert_awaited_once_with()
            assert hass.states.get(entity_id).state == CoverState.OPEN

        # Test close windows
        if closefunc:
            with patch(closefunc, return_value=TEST_RESPONSE) as mock_close:
                await hass.services.async_call(
                    COVER_DOMAIN,
                    CoverService.CLOSE,
                    {TargetKey.ENTITY_ID: [entity_id]},
                    blocking=True,
                )
                mock_close.assert_awaited_once_with()
            assert hass.states.get(entity_id).state == CoverState.CLOSED


@pytest.mark.parametrize(
    ("service", "cached_state", "command"),
    [
        (
            CoverService.OPEN,
            1,
            "tesla_fleet_api.tessie.Vehicle.open_rear_trunk",
        ),
        (
            CoverService.CLOSE,
            0,
            "tesla_fleet_api.tessie.Vehicle.close_rear_trunk",
        ),
    ],
)
async def test_trunk_commands_do_not_skip_on_cached_state(
    hass: HomeAssistant,
    mock_get_state_of_all_vehicles: AsyncMock,
    service: CoverService,
    cached_state: int,
    command: str,
) -> None:
    """Test trunk commands are sent even when cached state already matches."""
    vehicles = deepcopy(TEST_STATE_OF_ALL_VEHICLES)
    vehicles["results"][0]["last_state"]["vehicle_state"]["rt"] = cached_state
    mock_get_state_of_all_vehicles.return_value = vehicles

    await setup_platform(hass, [Platform.COVER])

    with patch(command, return_value=TEST_RESPONSE) as mock_command:
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "cover.test_trunk"},
            blocking=True,
        )
        mock_command.assert_awaited_once()


async def test_trunk_command_failure_leaves_state_unchanged(
    hass: HomeAssistant,
) -> None:
    """Test a failed trunk command leaves the cover state unchanged."""
    await setup_platform(hass, [Platform.COVER])
    entity_id = "cover.test_trunk"
    assert hass.states.get(entity_id).state == CoverState.CLOSED

    with (
        patch(
            "tesla_fleet_api.tessie.Vehicle.open_rear_trunk",
            side_effect=ERROR_UNKNOWN,
        ) as mock_open,
        pytest.raises(HomeAssistantError) as error,
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    mock_open.assert_awaited_once()
    assert error.value.__cause__ == ERROR_UNKNOWN
    assert error.value.translation_domain == "tessie"
    assert error.value.translation_key == "cannot_connect"
    assert hass.states.get(entity_id).state == CoverState.CLOSED


async def test_errors(hass: HomeAssistant) -> None:
    """Tests errors are handled."""

    await setup_platform(hass, [Platform.COVER])
    entity_id = "cover.test_charge_port_door"

    # Test setting cover open with unknown error
    with (
        patch(
            "tesla_fleet_api.tessie.Vehicle.open_charge_port",
            side_effect=ERROR_UNKNOWN,
        ) as mock_set,
        pytest.raises(HomeAssistantError) as error,
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
    mock_set.assert_awaited_once_with()
    assert error.value.__cause__ == ERROR_UNKNOWN
    assert error.value.translation_domain == "tessie"
    assert error.value.translation_key == "cannot_connect"


@pytest.mark.parametrize("wrapped", [False, True], ids=["direct", "nested"])
async def test_charge_port_rejected(
    hass: HomeAssistant,
    mock_get_state_of_all_vehicles: AsyncMock,
    *,
    wrapped: bool,
) -> None:
    """A rejected command leaves the charge port state unchanged."""
    vehicles = deepcopy(TEST_STATE_OF_ALL_VEHICLES)
    vehicles["results"][0]["last_state"]["charge_state"]["charge_port_door_open"] = (
        False
    )
    mock_get_state_of_all_vehicles.return_value = vehicles

    await setup_platform(hass, [Platform.COVER])
    entity_id = "cover.test_charge_port_door"
    assert hass.states.get(entity_id).state == CoverState.CLOSED
    response = {"response": TEST_RESPONSE_ERROR} if wrapped else TEST_RESPONSE_ERROR

    with (
        patch(
            "tesla_fleet_api.tessie.Vehicle.open_charge_port",
            return_value=response,
        ) as mock_set,
        pytest.raises(HomeAssistantError) as error,
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
    mock_set.assert_awaited_once_with()
    assert str(error.value) == f"Command failed, {TEST_RESPONSE_ERROR['reason']}"
    assert hass.states.get(entity_id).state == CoverState.CLOSED
