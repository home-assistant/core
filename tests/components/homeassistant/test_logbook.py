"""The tests for homeassistant logbook."""

from homeassistant.components.homeassistant.const import DOMAIN
from homeassistant.const import EVENT_HOMEASSISTANT_START, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from tests.components.logbook.common import MockRow, mock_humanify, mock_recorder_loaded


async def test_humanify_start_stop_events(hass: HomeAssistant) -> None:
    """Test humanifying Home Assistant start and stop events."""
    mock_recorder_loaded(hass)
    assert await async_setup_component(hass, "logbook", {})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    entries = mock_humanify(
        hass,
        [MockRow(EVENT_HOMEASSISTANT_START), MockRow(EVENT_HOMEASSISTANT_STOP)],
    )

    assert [
        (entry["name"], entry["message"], entry["domain"], entry["icon"])
        for entry in entries
    ] == [
        ("Home Assistant", "started", DOMAIN, "mdi:home-assistant"),
        ("Home Assistant", "stopped", DOMAIN, "mdi:home-assistant"),
    ]
