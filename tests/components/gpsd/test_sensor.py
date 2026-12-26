"""Test the GPSD sensor platform."""

import json

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.gpsd.const import DOMAIN
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from . import FakeGPSDClient

TPV_FIX = {
    "class": "TPV",
    "mode": 3,
    "time": "2026-12-23T12:00:00.000Z",
    "lat": 53.44,
    "lon": -2.28,
    "altHAE": 40.5,
    "speed": 1.5,
    "climb": 0.25,
}


async def _send_message(
    hass: HomeAssistant, client: FakeGPSDClient, message: dict
) -> None:
    """Send a message to the fake GPSD client."""
    await client.queue.put(json.dumps(message) + "\r\n")
    await hass.async_block_till_done()
    await hass.async_block_till_done()


def _state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, entry_id: str, key: str
) -> State:
    """Return the state of the sensor with the given key."""
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}-{key}"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_entry: MockConfigEntry,
    mock_gpsd_client: FakeGPSDClient,
) -> None:
    """Test sensor values are updated from GPSD messages."""
    entry_id = setup_entry.entry_id

    assert _state(hass, entity_registry, entry_id, "mode").state == STATE_UNKNOWN
    assert _state(hass, entity_registry, entry_id, "latitude").state == STATE_UNKNOWN
    assert (
        _state(hass, entity_registry, entry_id, "total_satellites").state
        == STATE_UNKNOWN
    )
    assert (
        _state(hass, entity_registry, entry_id, "used_satellites").state
        == STATE_UNKNOWN
    )

    await _send_message(hass, mock_gpsd_client, TPV_FIX)

    assert _state(hass, entity_registry, entry_id, "mode").state == "3d_fix"
    assert float(_state(hass, entity_registry, entry_id, "latitude").state) == 53.44
    assert float(_state(hass, entity_registry, entry_id, "longitude").state) == -2.28
    assert float(_state(hass, entity_registry, entry_id, "elevation").state) == 40.5
    assert float(_state(hass, entity_registry, entry_id, "speed").state) == 1.5
    assert float(_state(hass, entity_registry, entry_id, "climb").state) == 0.25
    assert (
        _state(hass, entity_registry, entry_id, "time").state
        == "2026-12-23T12:00:00+00:00"
    )

    await _send_message(
        hass,
        mock_gpsd_client,
        {
            "class": "SKY",
            "satellites": [
                {"PRN": 1, "used": True},
                {"PRN": 2, "used": False},
                {"PRN": 3, "used": True},
            ],
        },
    )

    assert _state(hass, entity_registry, entry_id, "total_satellites").state == "3"
    assert _state(hass, entity_registry, entry_id, "used_satellites").state == "2"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_satellite_report(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_entry: MockConfigEntry,
    mock_gpsd_client: FakeGPSDClient,
) -> None:
    """Test satellite counts for omitted and empty satellite lists."""
    entry_id = setup_entry.entry_id

    # A SKY report without a satellite list leaves the counts unknown.
    await _send_message(
        hass,
        mock_gpsd_client,
        {"class": "SKY", "hdop": 1.2, "pdop": 2.0},
    )

    assert _state(hass, entity_registry, entry_id, "total_satellites").state == (
        STATE_UNKNOWN
    )
    assert _state(hass, entity_registry, entry_id, "used_satellites").state == (
        STATE_UNKNOWN
    )

    # An explicitly empty list reports zero.
    await _send_message(
        hass,
        mock_gpsd_client,
        {"class": "SKY", "satellites": []},
    )

    assert _state(hass, entity_registry, entry_id, "total_satellites").state == "0"
    assert _state(hass, entity_registry, entry_id, "used_satellites").state == "0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_fix_lost(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_entry: MockConfigEntry,
    mock_gpsd_client: FakeGPSDClient,
) -> None:
    """Test sensors become unknown when the GPS fix is lost."""
    entry_id = setup_entry.entry_id

    await _send_message(hass, mock_gpsd_client, TPV_FIX)
    assert _state(hass, entity_registry, entry_id, "mode").state == "3d_fix"

    await _send_message(
        hass,
        mock_gpsd_client,
        {
            "class": "TPV",
            "mode": 0,
            "time": "2026-12-23T12:00:05.000Z",
        },
    )

    for key in ("mode", "latitude", "longitude", "elevation", "speed", "climb"):
        assert _state(hass, entity_registry, entry_id, key).state == STATE_UNKNOWN
    assert (
        _state(hass, entity_registry, entry_id, "time").state
        == "2026-12-23T12:00:05+00:00"
    )
