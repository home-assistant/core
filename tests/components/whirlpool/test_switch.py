"""Tests for the Whirlpool air conditioner switches."""

from unittest.mock import MagicMock, Mock

from aiohttp import ClientError
import pytest
from syrupy.assertion import SnapshotAssertion
from whirlpool.types import CommandResult, CommandStatus

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import init_integration, snapshot_whirlpool_entities, trigger_attr_callback

TURBO = "switch.aircon_said1_turbo_mode"
ECO = "switch.aircon_said1_eco_mode"
QUIET = "switch.aircon_said1_quiet_mode"


@pytest.fixture
def aircon(mock_aircon1_api: MagicMock) -> MagicMock:
    """Return an AC with three mode switches and an unrelated control."""
    mock_aircon1_api.get_supported_controls.return_value = {
        Mock(value="turboMode"),
        Mock(value="ecoMode"),
        Mock(value="quietMode"),
        Mock(value="display"),
    }
    mock_aircon1_api.get_turbo_mode.return_value = True
    mock_aircon1_api.get_eco_mode.return_value = False
    mock_aircon1_api.get_quiet_mode.return_value = None
    return mock_aircon1_api


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "aircon")
async def test_all_entities(
    hass: HomeAssistant, snapshot: SnapshotAssertion, entity_registry: er.EntityRegistry
) -> None:
    """Test entity registration and the initial state of each switch."""
    await init_integration(hass)
    snapshot_whirlpool_entities(hass, entity_registry, snapshot, Platform.SWITCH)


async def test_model_support(
    hass: HomeAssistant, mock_aircon1_api: MagicMock, mock_aircon2_api: MagicMock
) -> None:
    """Create only the switches advertised by each air conditioner."""
    mock_aircon1_api.get_supported_controls.return_value = {Mock(value="ecoMode")}
    mock_aircon1_api.get_eco_mode.return_value = None
    mock_aircon1_api.get_turbo_mode.return_value = False
    mock_aircon2_api.get_eco_mode.return_value = True
    await init_integration(hass)

    assert hass.states.async_entity_ids(Platform.SWITCH) == [ECO]
    assert hass.states.is_state(ECO, STATE_UNKNOWN)


async def test_no_capability_api(
    hass: HomeAssistant, mock_aircon1_api: MagicMock, mock_aircon2_api: MagicMock
) -> None:
    """An older library or an empty capability set adds no switches."""
    del mock_aircon1_api.get_supported_controls
    mock_aircon2_api.get_supported_controls.return_value = set()
    await init_integration(hass)

    assert not hass.states.async_all(Platform.SWITCH)
    assert hass.states.get("climate.aircon_said1") is not None


@pytest.mark.parametrize(
    ("entity_id", "setter"),
    [(TURBO, "set_turbo_mode"), (ECO, "set_eco_mode"), (QUIET, "set_quiet_mode")],
)
@pytest.mark.parametrize(
    ("service", "enabled"),
    [(SwitchService.TURN_ON, True), (SwitchService.TURN_OFF, False)],
)
async def test_set_mode(
    hass: HomeAssistant,
    aircon: MagicMock,
    entity_id: str,
    setter: str,
    service: SwitchService,
    enabled: bool,
) -> None:
    """Send each command through the corresponding SDK setter."""
    command = getattr(aircon, setter)
    command.return_value = CommandResult(CommandStatus.OK)
    await init_integration(hass)

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id}, blocking=True
    )

    command.assert_awaited_once_with(enabled)
    aircon.set_power_on.assert_not_awaited()
    aircon.set_mode.assert_not_awaited()


async def test_push_updates(hass: HomeAssistant, aircon: MagicMock) -> None:
    """Follow changes reported by the appliance, including missed readings."""
    await init_integration(hass)

    aircon.get_eco_mode.return_value = True
    aircon.get_turbo_mode.return_value = False
    await trigger_attr_callback(hass, aircon)
    assert hass.states.is_state(ECO, STATE_ON)
    assert hass.states.is_state(TURBO, STATE_OFF)

    aircon.get_eco_mode.return_value = None
    await trigger_attr_callback(hass, aircon)
    assert hass.states.is_state(ECO, STATE_UNKNOWN)

    aircon.get_online.return_value = False
    await trigger_attr_callback(hass, aircon)
    assert hass.states.is_state(ECO, STATE_UNAVAILABLE)

    aircon.get_online.return_value = True
    aircon.get_eco_mode.return_value = False
    await trigger_attr_callback(hass, aircon)
    assert hass.states.is_state(ECO, STATE_OFF)


@pytest.mark.parametrize(
    "result", [CommandResult(CommandStatus.REFUSED), ClientError(), TimeoutError()]
)
async def test_failed_command(
    hass: HomeAssistant, aircon: MagicMock, result: CommandResult | Exception
) -> None:
    """A failed request raises a translated error without changing the state."""
    aircon.set_eco_mode.side_effect = [result]
    await init_integration(hass)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ECO},
            blocking=True,
        )
    assert exc_info.value.translation_key == "request_failed"
    assert hass.states.is_state(ECO, STATE_OFF)
