"""Tests for the Zabbix integration."""

from unittest.mock import patch

from homeassistant.components.zabbix import DOMAIN
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


async def test_publish_states_with_time_of_change(hass: HomeAssistant) -> None:
    """Test batched values keep the time at which each state changed."""
    with (
        patch("homeassistant.components.zabbix.ZabbixAPI"),
        patch("homeassistant.components.zabbix.Sender") as mock_sender,
    ):
        assert await async_setup_component(
            hass,
            DOMAIN,
            {
                DOMAIN: {
                    "host": "zabbix.local",
                    "publish_states_host": "homeassistant",
                    "publish_string_states": True,
                }
            },
        )
        await hass.async_block_till_done()

        hass.states.async_set("sensor.power", "100", timestamp=1700000000.25)
        hass.states.async_set("sensor.power", "200", timestamp=1700000030.5)
        hass.states.async_set("sensor.mode", "eco", timestamp=1700000031.75)
        await hass.async_block_till_done()

        # Stopping sends what is still queued
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()

    sent = [
        (item.key, item.value, item.clock, item.ns)
        for call in mock_sender.return_value.send.call_args_list
        for item in call.args[0]
        if "discovery" not in item.key
    ]
    assert sent == [
        ("homeassistant.float[sensor.power]", "100.0", 1700000000, 250000000),
        ("homeassistant.float[sensor.power]", "200.0", 1700000030, 500000000),
        ("homeassistant.string[sensor.mode]", "eco", 1700000031, 750000000),
    ]
