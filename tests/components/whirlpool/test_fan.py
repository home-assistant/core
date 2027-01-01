"""Test the Whirlpool fan platform."""

from syrupy.assertion import SnapshotAssertion
from whirlpool.microwave import HoodFanSpeed
from whirlpool.types import CommandResult, CommandStatus

from homeassistant.components.fan import DOMAIN as FAN_DOMAIN, FanEntityFeature
from homeassistant.const import STATE_OFF, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import init_integration, snapshot_whirlpool_entities, trigger_attr_callback


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await init_integration(hass)
    snapshot_whirlpool_entities(hass, entity_registry, snapshot, Platform.FAN)


async def test_microwave_hood_fan(hass: HomeAssistant, mock_microwave_api) -> None:
    """Test the microwave hood fan when the model supports it."""
    mock_microwave_api.supports_hood_fan.return_value = True
    mock_microwave_api.get_hood_fan_speeds.return_value = {
        HoodFanSpeed.Off,
        HoodFanSpeed.Low,
        HoodFanSpeed.High,
    }
    mock_microwave_api.get_hood_fan_speed.return_value = HoodFanSpeed.Off
    mock_microwave_api.set_hood_fan_speed.return_value = CommandResult(CommandStatus.OK)
    await init_integration(hass)

    state = hass.states.get("fan.microwave_hood_fan")
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes["supported_features"] & FanEntityFeature.SET_SPEED

    mock_microwave_api.get_hood_fan_speed.return_value = HoodFanSpeed.High
    await trigger_attr_callback(hass, mock_microwave_api)
    state = hass.states.get("fan.microwave_hood_fan")
    assert state is not None
    assert state.state == "on"

    await hass.services.async_call(
        FAN_DOMAIN,
        "turn_off",
        {TargetKey.ENTITY_ID: "fan.microwave_hood_fan"},
        blocking=True,
    )
    mock_microwave_api.set_hood_fan_speed.assert_called_with(HoodFanSpeed.Off)
