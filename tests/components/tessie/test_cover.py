"""Test the Tessie cover platform."""

from unittest.mock import patch

import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverService,
    CoverState,
)
from homeassistant.components.tessie.const import TessieCoverStates
from homeassistant.components.tessie.cover import TessieRearTrunkEntity
from homeassistant.const import Platform, TargetKey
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
            "homeassistant.components.tessie.cover.vent_windows",
            "homeassistant.components.tessie.cover.close_windows",
        ),
        (
            "cover.test_charge_port_door",
            "homeassistant.components.tessie.cover.open_unlock_charge_port",
            "homeassistant.components.tessie.cover.close_charge_port",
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
            "homeassistant.components.tessie.cover.vent_sunroof",
            "homeassistant.components.tessie.cover.close_sunroof",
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
                mock_open.assert_called_once()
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
                mock_close.assert_called_once()
            assert hass.states.get(entity_id).state == CoverState.CLOSED


async def test_trunk_commands_do_not_skip_on_cached_state(
    hass: HomeAssistant,
) -> None:
    """Test trunk commands are sent even when cached state already matches."""
    await setup_platform(hass, [Platform.COVER])

    trunk = hass.data[COVER_DOMAIN].get_entity("cover.test_trunk")
    assert isinstance(trunk, TessieRearTrunkEntity)

    trunk.coordinator.data["vehicle_state_rt"] = TessieCoverStates.OPEN
    with patch(
        "tesla_fleet_api.tessie.Vehicle.open_rear_trunk",
        return_value=TEST_RESPONSE,
    ) as mock_open:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: "cover.test_trunk"},
            blocking=True,
        )
        mock_open.assert_awaited_once()

    trunk.coordinator.data["vehicle_state_rt"] = TessieCoverStates.CLOSED
    with patch(
        "tesla_fleet_api.tessie.Vehicle.close_rear_trunk",
        return_value=TEST_RESPONSE,
    ) as mock_close:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.CLOSE,
            {TargetKey.ENTITY_ID: "cover.test_trunk"},
            blocking=True,
        )
        mock_close.assert_awaited_once()


async def test_errors(hass: HomeAssistant) -> None:
    """Tests errors are handled."""

    await setup_platform(hass, [Platform.COVER])
    entity_id = "cover.test_charge_port_door"

    # Test setting cover open with unknown error
    with (
        patch(
            "homeassistant.components.tessie.cover.open_unlock_charge_port",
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
    mock_set.assert_called_once()
    assert error.value.__cause__ == ERROR_UNKNOWN
    assert error.value.translation_domain == "tessie"
    assert error.value.translation_key == "cannot_connect"

    # Test setting cover open with unknown error
    with (
        patch(
            "homeassistant.components.tessie.cover.open_unlock_charge_port",
            return_value=TEST_RESPONSE_ERROR,
        ) as mock_set,
        pytest.raises(HomeAssistantError) as error,
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
    mock_set.assert_called_once()
    assert str(error.value) == f"Command failed, {TEST_RESPONSE_ERROR['reason']}"
