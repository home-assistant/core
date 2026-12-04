"""Test Ambient PWS binary sensors."""

from unittest.mock import Mock

import pytest

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.util.json import JsonObjectType

ENTITY_ID = "binary_sensor.side_yard_carbon_dioxide_battery"


@pytest.mark.usefixtures("setup_station")
async def test_binary_sensor_unavailable_when_key_missing(
    hass: HomeAssistant, mock_websocket: Mock, data_station: JsonObjectType
) -> None:
    """Test a binary sensor goes unavailable when its key is missing from new data."""
    on_data = mock_websocket.on_data.call_args.args[0]
    last_data = data_station["devices"][0]["lastData"]
    mac_address = data_station["devices"][0]["macAddress"]

    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    data = {k: v for k, v in last_data.items() if k != "batt_co2"}
    on_data({**data, "macAddress": mac_address})
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    on_data({**data, "batt_co2": 0, "macAddress": mac_address})
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_ON
