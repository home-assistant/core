"""Test the myStrom switch."""

from unittest.mock import AsyncMock

from pymystrom.exceptions import MyStromConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.mystrom.const import DOMAIN
from homeassistant.components.switch import SwitchService
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .test_init import init_integration


@pytest.mark.parametrize("service", [SwitchService.TURN_ON, SwitchService.TURN_OFF])
async def test_switch_action_raises_when_plug_unreachable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    service: str,
) -> None:
    """Test the switch action reports the failure to the caller."""
    await init_integration(hass, config_entry, 106)

    device = config_entry.runtime_data.device
    device._state["on"] = True
    device.turn_on = AsyncMock(side_effect=MyStromConnectionError())
    device.turn_off = AsyncMock(side_effect=MyStromConnectionError())

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            "switch",
            service,
            {TargetKey.ENTITY_ID: "switch.mystrom_device"},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "switch_action_failed"
