"""Test Ambient PWS sensors."""

from typing import Any
from unittest.mock import Mock

import pytest

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.util.json import JsonObjectType


@pytest.mark.usefixtures("setup_station")
@pytest.mark.parametrize(
    ("key", "entity_id", "new_value", "expected_state"),
    [
        pytest.param(
            "tempf",
            "sensor.side_yard_temperature",
            50,
            "10.0",
            id="temperature",
        ),
        pytest.param(
            "lastRain",
            "sensor.side_yard_last_rain",
            "2022-01-08T10:00:00.000Z",
            "2022-01-08T10:00:00+00:00",
            id="last_rain",
        ),
        pytest.param(
            "solarradiation",
            "sensor.side_yard_illuminance",
            100,
            "12658",
            id="illuminance",
        ),
    ],
)
async def test_sensor_unavailable_when_key_missing(
    hass: HomeAssistant,
    mock_websocket: Mock,
    data_station: JsonObjectType,
    key: str,
    entity_id: str,
    new_value: Any,
    expected_state: str,
) -> None:
    """Test a sensor goes unavailable when its key is missing from new data."""
    on_data = mock_websocket.on_data.call_args.args[0]
    last_data = data_station["devices"][0]["lastData"]
    mac_address = data_station["devices"][0]["macAddress"]

    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE

    data = {k: v for k, v in last_data.items() if k != key}
    on_data({**data, "macAddress": mac_address})
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    on_data({**data, key: new_value, "macAddress": mac_address})
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == expected_state
