"""Test the GPSD sensor platform."""

import json
from unittest.mock import patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.gpsd.const import DEFAULT_PORT, DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import FakeGPSDClient

SENSOR_KEYS = (
    "mode",
    "latitude",
    "longitude",
    "elevation",
    "time",
    "speed",
    "climb",
    "total_satellites",
    "used_satellites",
)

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


async def _setup_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: FakeGPSDClient,
) -> MockConfigEntry:
    """Set up the GPSD integration with a fake client."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "127.0.0.1", CONF_PORT: DEFAULT_PORT},
    )
    entry.add_to_hass(hass)

    # All sensors except mode are disabled by default; enable them up front.
    for key in SENSOR_KEYS:
        entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{entry.entry_id}-{key}",
            suggested_object_id=f"gps_{key}",
            config_entry=entry,
            disabled_by=None,
        )

    with patch("homeassistant.components.gpsd.aiogps", return_value=client):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    return entry


async def _send_message(
    hass: HomeAssistant, client: FakeGPSDClient, message: dict
) -> None:
    """Send a message to the fake GPSD client."""
    await client.queue.put(json.dumps(message) + "\r\n")
    await hass.async_block_till_done()
    await hass.async_block_till_done()


async def test_sensors_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    gpsd_client: FakeGPSDClient,
) -> None:
    """Test sensor values are updated from GPSD messages."""
    entry = await _setup_entry(hass, entity_registry, gpsd_client)

    assert hass.states.get("sensor.gps_mode").state == STATE_UNKNOWN
    assert hass.states.get("sensor.gps_latitude").state == STATE_UNKNOWN

    await _send_message(hass, gpsd_client, TPV_FIX)

    assert hass.states.get("sensor.gps_mode").state == "3d_fix"
    assert float(hass.states.get("sensor.gps_latitude").state) == 53.44
    assert float(hass.states.get("sensor.gps_longitude").state) == -2.28
    assert float(hass.states.get("sensor.gps_elevation").state) == 40.5
    assert float(hass.states.get("sensor.gps_speed").state) == 1.5
    assert float(hass.states.get("sensor.gps_climb").state) == 0.25
    assert hass.states.get("sensor.gps_time").state == "2026-12-23T12:00:00+00:00"

    await _send_message(
        hass,
        gpsd_client,
        {
            "class": "SKY",
            "satellites": [
                {"PRN": 1, "used": True},
                {"PRN": 2, "used": False},
                {"PRN": 3, "used": True},
            ],
        },
    )

    assert hass.states.get("sensor.gps_total_satellites").state == "3"
    assert hass.states.get("sensor.gps_used_satellites").state == "2"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_fix_lost(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    gpsd_client: FakeGPSDClient,
) -> None:
    """Test sensors become unknown when the GPS fix is lost."""
    entry = await _setup_entry(hass, entity_registry, gpsd_client)

    await _send_message(hass, gpsd_client, TPV_FIX)
    assert hass.states.get("sensor.gps_mode").state == "3d_fix"

    await _send_message(
        hass,
        gpsd_client,
        {
            "class": "TPV",
            "mode": 0,
            "time": "2026-12-23T12:00:05.000Z",
        },
    )

    for key in ("mode", "latitude", "longitude", "elevation", "speed", "climb"):
        assert hass.states.get(f"sensor.gps_{key}").state == STATE_UNKNOWN
    assert hass.states.get("sensor.gps_time").state == "2026-12-23T12:00:05+00:00"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
