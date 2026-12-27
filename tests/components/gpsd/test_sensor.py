"""Test the GPSD sensor platform."""

import asyncio
from datetime import timedelta
import json

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from homeassistant.components.gpsd.const import DOMAIN, RECONNECT_MIN_DELAY
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    EVENT_STATE_REPORTED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    Event,
    EventStateReportedData,
    HomeAssistant,
    State,
    callback,
)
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


async def _send_message(
    hass: HomeAssistant, client: FakeGPSDClient, message: dict
) -> None:
    """Send a message to the fake GPSD client."""
    await client.queue.put(json.dumps(message) + "\r\n")
    await hass.async_block_till_done()
    await hass.async_block_till_done()


async def _send_error(
    hass: HomeAssistant, client: FakeGPSDClient, error: Exception
) -> None:
    """Raise an error from the fake GPSD client."""
    await client.queue.put(error)
    await hass.async_block_till_done()
    await hass.async_block_till_done()


def _entity_id(entity_registry: er.EntityRegistry, entry_id: str, key: str) -> str:
    """Return the entity ID of the sensor with the given key."""
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}-{key}"
    )
    assert entity_id is not None
    return entity_id


def _capture_state_reported(hass: HomeAssistant, entity_ids: set[str]) -> list[str]:
    """Capture state_reported events for the given entities."""
    reported: list[str] = []

    @callback
    def _filter(data: EventStateReportedData) -> bool:
        return data["entity_id"] in entity_ids

    @callback
    def _capture(event: Event[EventStateReportedData]) -> None:
        reported.append(event.data["entity_id"])

    hass.bus.async_listen(EVENT_STATE_REPORTED, _capture, event_filter=_filter)
    return reported


def _state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, entry_id: str, key: str
) -> State:
    """Return the state of the sensor with the given key."""
    state = hass.states.get(_entity_id(entity_registry, entry_id, key))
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


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unchanged_values_not_written(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_entry: MockConfigEntry,
    mock_gpsd_client: FakeGPSDClient,
) -> None:
    """Test repeated identical reports do not write state again."""
    entry_id = setup_entry.entry_id
    await _send_message(hass, mock_gpsd_client, TPV_FIX)

    gpsd_entity_ids = {
        _entity_id(entity_registry, entry_id, key) for key in SENSOR_KEYS
    }
    reported = _capture_state_reported(hass, gpsd_entity_ids)
    changed = async_capture_events(hass, EVENT_STATE_CHANGED)

    await _send_message(hass, mock_gpsd_client, TPV_FIX)

    assert not reported
    assert not [
        event for event in changed if event.data["entity_id"] in gpsd_entity_ids
    ]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sky_only_updates_satellite_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_entry: MockConfigEntry,
    mock_gpsd_client: FakeGPSDClient,
) -> None:
    """Test a SKY report does not rewrite the fix sensors."""
    entry_id = setup_entry.entry_id
    await _send_message(hass, mock_gpsd_client, TPV_FIX)

    fix_entity_ids = {
        _entity_id(entity_registry, entry_id, key)
        for key in (
            "mode",
            "latitude",
            "longitude",
            "elevation",
            "time",
            "speed",
            "climb",
        )
    }
    reported = _capture_state_reported(hass, fix_entity_ids)
    changed = async_capture_events(hass, EVENT_STATE_CHANGED)

    await _send_message(
        hass,
        mock_gpsd_client,
        {"class": "SKY", "satellites": [{"PRN": 1, "used": True}]},
    )

    assert not reported
    assert not [event for event in changed if event.data["entity_id"] in fix_entity_ids]
    assert _state(hass, entity_registry, entry_id, "total_satellites").state == "1"


@pytest.mark.parametrize(
    "error",
    [
        ConnectionError("connection lost"),
        TimeoutError("read timed out"),
        asyncio.IncompleteReadError(b"", 10),
    ],
    ids=["connection_error", "timeout", "incomplete_read"],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_connection_lost(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_entry: MockConfigEntry,
    mock_gpsd_client: FakeGPSDClient,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """Test sensors become unavailable on disconnect and recover."""
    entry_id = setup_entry.entry_id

    await _send_message(hass, mock_gpsd_client, TPV_FIX)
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
    assert _state(hass, entity_registry, entry_id, "mode").state == "3d_fix"
    assert _state(hass, entity_registry, entry_id, "total_satellites").state == "3"

    await _send_error(hass, mock_gpsd_client, error)

    assert _state(hass, entity_registry, entry_id, "mode").state == STATE_UNAVAILABLE
    assert (
        _state(hass, entity_registry, entry_id, "latitude").state == STATE_UNAVAILABLE
    )
    assert (
        _state(hass, entity_registry, entry_id, "total_satellites").state
        == STATE_UNAVAILABLE
    )

    await mock_gpsd_client.queue.put(json.dumps(TPV_FIX) + "\r\n")
    freezer.tick(timedelta(seconds=RECONNECT_MIN_DELAY))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert _state(hass, entity_registry, entry_id, "mode").state == "3d_fix"
    assert float(_state(hass, entity_registry, entry_id, "latitude").state) == 53.44
    # Satellite counts stay unknown until a new SKY report arrives.
    assert (
        _state(hass, entity_registry, entry_id, "total_satellites").state
        == STATE_UNKNOWN
    )

    await _send_message(
        hass,
        mock_gpsd_client,
        {"class": "SKY", "satellites": [{"PRN": 1, "used": True}]},
    )
    assert _state(hass, entity_registry, entry_id, "total_satellites").state == "1"
