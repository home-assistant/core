"""The tests for the Switch component."""

from enum import StrEnum

import pytest
from pytest_homeassistant.common import (
    MockUser,
    import_and_test_deprecated_constant_enum,
    setup_test_component_platform,
)

from homeassistant import core
from homeassistant.components import switch
from homeassistant.components.switch import DOMAIN, SwitchService
from homeassistant.const import CONF_PLATFORM
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from . import common
from .common import MockSwitch


@pytest.fixture(autouse=True)
def entities(
    hass: HomeAssistant, mock_switch_entities: list[MockSwitch]
) -> list[MockSwitch]:
    """Initialize the test switch."""
    setup_test_component_platform(hass, switch.DOMAIN, mock_switch_entities)
    return mock_switch_entities


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_methods(hass: HomeAssistant, entities: list[MockSwitch]) -> None:
    """Test is_on, turn_on, turn_off methods."""
    switch_1, switch_2, switch_3 = entities
    assert await async_setup_component(
        hass, switch.DOMAIN, {switch.DOMAIN: {CONF_PLATFORM: "test"}}
    )
    await hass.async_block_till_done()
    assert switch.is_on(hass, switch_1.entity_id)
    assert not switch.is_on(hass, switch_2.entity_id)
    assert not switch.is_on(hass, switch_3.entity_id)

    await common.async_turn_off(hass, switch_1.entity_id)
    await common.async_turn_on(hass, switch_2.entity_id)

    assert not switch.is_on(hass, switch_1.entity_id)
    assert switch.is_on(hass, switch_2.entity_id)

    # Turn all off
    await common.async_turn_off(hass)

    assert not switch.is_on(hass, switch_1.entity_id)
    assert not switch.is_on(hass, switch_2.entity_id)
    assert not switch.is_on(hass, switch_3.entity_id)

    # Turn all on
    await common.async_turn_on(hass)

    assert switch.is_on(hass, switch_1.entity_id)
    assert switch.is_on(hass, switch_2.entity_id)
    assert switch.is_on(hass, switch_3.entity_id)


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_switch_context(
    hass: HomeAssistant,
    entities,
    hass_admin_user: MockUser,
) -> None:
    """Test that switch context works."""
    assert await async_setup_component(hass, DOMAIN, {"switch": {"platform": "test"}})

    await hass.async_block_till_done()

    state = hass.states.get("switch.ac")
    assert state is not None

    await hass.services.async_call(
        "switch",
        "toggle",
        {"entity_id": state.entity_id},
        True,
        core.Context(user_id=hass_admin_user.id),
    )

    state2 = hass.states.get("switch.ac")
    assert state2 is not None
    assert state.state != state2.state
    assert state2.context.user_id == hass_admin_user.id


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(SwitchService.TOGGLE, id="SERVICE_TOGGLE"),
        pytest.param(SwitchService.TURN_OFF, id="SERVICE_TURN_OFF"),
        pytest.param(SwitchService.TURN_ON, id="SERVICE_TURN_ON"),
    ],
)
def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture,
    replacement: StrEnum,
) -> None:
    """Test the deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, switch, replacement, "SERVICE_", "2028.2.0"
    )
