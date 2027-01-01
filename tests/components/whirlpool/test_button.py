"""Test the Whirlpool button platform."""

import pytest
from syrupy.assertion import SnapshotAssertion
import whirlpool
from whirlpool.types import CommandResult, CommandStatus

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.const import Platform, TargetKey, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import init_integration, snapshot_whirlpool_entities


@pytest.fixture(
    params=[
        (
            "button.single_cavity_oven_stop",
            "mock_oven_single_cavity_api",
            whirlpool.oven.Cavity.Upper,
        ),
        (
            "button.dual_cavity_oven_upper_oven_stop",
            "mock_oven_dual_cavity_api",
            whirlpool.oven.Cavity.Upper,
        ),
        (
            "button.dual_cavity_oven_lower_oven_stop",
            "mock_oven_dual_cavity_api",
            whirlpool.oven.Cavity.Lower,
        ),
    ]
)
def oven_button_entity(
    request: pytest.FixtureRequest,
) -> tuple[str, str, whirlpool.oven.Cavity]:
    """Parametrize the oven stop button entities."""
    return request.param


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant, snapshot: SnapshotAssertion, entity_registry: er.EntityRegistry
) -> None:
    """Test all entities."""
    await init_integration(hass)
    snapshot_whirlpool_entities(hass, entity_registry, snapshot, Platform.BUTTON)


async def test_microwave_stop_button_press(
    hass: HomeAssistant, mock_microwave_api
) -> None:
    """Test pressing the microwave stop button cancels the cook."""
    mock_microwave_api.get_cavity_state.return_value = (
        whirlpool.microwave.MicrowaveCavityState.Cooking
    )
    await init_integration(hass)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.microwave_stop"},
        blocking=True,
    )
    mock_microwave_api.stop_cook.assert_called_once_with()


async def test_microwave_stop_button_idle(
    hass: HomeAssistant, mock_microwave_api
) -> None:
    """Test Stop is refused while the microwave is idle."""
    await init_integration(hass)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.microwave_stop"},
            blocking=True,
        )
    mock_microwave_api.stop_cook.assert_not_called()


async def test_microwave_kitchen_timer_start_button(
    hass: HomeAssistant, mock_microwave_api
) -> None:
    """Test pressing the kitchen timer start button."""
    await init_integration(hass)

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.microwave_kitchen_timer", "value": 90},
        blocking=True,
    )
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.microwave_start_kitchen_timer"},
        blocking=True,
    )
    mock_microwave_api.get_kitchen_timer.return_value.set_timer.assert_called_once_with(
        90, whirlpool.oven.KitchenTimerOperations.Start
    )


async def test_microwave_kitchen_timer_start_button_minutes_unit(
    hass: HomeAssistant,
    mock_microwave_api,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Start uses the native duration when the number is shown in minutes."""
    await init_integration(hass)
    entity_registry.async_update_entity_options(
        "number.microwave_kitchen_timer",
        NUMBER_DOMAIN,
        {"unit_of_measurement": UnitOfTime.MINUTES},
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.microwave_kitchen_timer", "value": 2},
        blocking=True,
    )
    assert hass.states.get("number.microwave_kitchen_timer").state == "2.0"

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.microwave_start_kitchen_timer"},
        blocking=True,
    )
    mock_microwave_api.get_kitchen_timer.return_value.set_timer.assert_called_once_with(
        120, whirlpool.oven.KitchenTimerOperations.Start
    )


async def test_microwave_kitchen_timer_cancel_button(
    hass: HomeAssistant, mock_microwave_api
) -> None:
    """Test pressing the kitchen timer cancel button."""
    mock_microwave_api.get_kitchen_timer.return_value.get_state.return_value = (
        whirlpool.oven.KitchenTimerState.Running
    )
    await init_integration(hass)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.microwave_cancel_kitchen_timer"},
        blocking=True,
    )
    mock_microwave_api.get_kitchen_timer.return_value.cancel_timer.assert_called_once_with()


async def test_microwave_kitchen_timer_cancel_button_standby(
    hass: HomeAssistant, mock_microwave_api
) -> None:
    """Test Cancel is refused while the kitchen timer is in standby."""
    await init_integration(hass)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.microwave_cancel_kitchen_timer"},
            blocking=True,
        )
    mock_microwave_api.get_kitchen_timer.return_value.cancel_timer.assert_not_called()


async def test_stop_button_press(
    hass: HomeAssistant,
    oven_button_entity: tuple[str, str, whirlpool.oven.Cavity],
    request: pytest.FixtureRequest,
) -> None:
    """Test pressing the stop button cancels the cook."""
    entity_id, mock_fixture, cavity = oven_button_entity
    mock = request.getfixturevalue(mock_fixture)
    await init_integration(hass)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock.stop_cook.assert_called_once_with(cavity)


async def test_stop_button_failure(
    hass: HomeAssistant,
    oven_button_entity: tuple[str, str, whirlpool.oven.Cavity],
    request: pytest.FixtureRequest,
) -> None:
    """Test a failed stop request raises HomeAssistantError."""
    entity_id, mock_fixture, _ = oven_button_entity
    mock = request.getfixturevalue(mock_fixture)
    mock.stop_cook.return_value = CommandResult(CommandStatus.REFUSED)
    await init_integration(hass)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
