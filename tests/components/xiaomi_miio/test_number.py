"""The tests for the xiaomi_miio number component."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from miio import FanMiot
from miio.integrations.fan.dmaker.fan_miot import FanStatusMiot
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.xiaomi_miio.const import (
    CONF_FLOW_TYPE,
    DOMAIN,
    MODEL_FAN_P10,
    MODEL_FAN_P11,
    MODEL_FAN_P18,
    MODEL_FAN_P33,
)
from homeassistant.const import (
    CONF_DEVICE,
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_TOKEN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant

from . import TEST_MAC

OSCILLATION_ANGLE_ENTITY_ID = "number.test_fan_oscillation_angle"


@pytest.fixture
def mock_send(model: str) -> Generator[MagicMock]:
    """Mock the device communication of a MIoT fan."""
    status = FanStatusMiot(
        {
            "swing_mode_angle": 90,
            "buzzer": False,
            "child_lock": False,
            "power_off_time": 0,
            "power": True,
            "light": True,
            "mode": 0,
            "swing_mode": True,
            "fan_speed": 100,
        }
    )
    with (
        patch(
            "homeassistant.components.xiaomi_miio.get_platforms",
            return_value=[Platform.NUMBER],
        ),
        patch.object(FanMiot, "status", return_value=status),
        patch.object(FanMiot, "send", return_value={"model": model}) as mock_send,
    ):
        yield mock_send


@pytest.mark.parametrize(
    "model", [MODEL_FAN_P10, MODEL_FAN_P11, MODEL_FAN_P18, MODEL_FAN_P33]
)
async def test_set_oscillation_angle(
    hass: HomeAssistant, mock_send: MagicMock, model: str
) -> None:
    """Test setting the oscillation angle of a MIoT fan."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        title="test_fan",
        data={
            CONF_FLOW_TYPE: CONF_DEVICE,
            CONF_HOST: "192.168.1.100",
            CONF_TOKEN: "12345678901234567890123456789012",
            CONF_MODEL: model,
            CONF_MAC: TEST_MAC,
        },
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(OSCILLATION_ANGLE_ENTITY_ID)
    assert state
    assert state.state == "90"

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: OSCILLATION_ANGLE_ENTITY_ID,
            NumberServiceArgument.VALUE: 60,
        },
        blocking=True,
    )

    mock_send.assert_called_with(
        "set_properties",
        [{"did": "swing_mode_angle", "siid": 2, "piid": 5, "value": 60}],
    )
    state = hass.states.get(OSCILLATION_ANGLE_ENTITY_ID)
    assert state
    assert state.state == "60.0"
