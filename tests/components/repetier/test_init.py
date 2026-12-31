"""Tests for Repetier-Server YAML setup and sensors with aiorepetier."""

from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiorepetier import PrinterData, RepetierConnectionError, RepetierResponseError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.repetier import DOMAIN, SCAN_INTERVAL
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_MONITORED_CONDITIONS,
    CONF_NAME,
    CONF_PORT,
    CONF_SENSORS,
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

MOCK_HOST = "192.168.1.50"
MOCK_API_KEY = "test-api-key"
VORON_EXTRUDER_ENTITY_ID = "sensor.voron_v0_extruder_0"
MK4_STATE_ENTITY_ID = "sensor.prusa_mk4"


def _make_printers() -> dict[str, PrinterData]:
    """Build sample aiorepetier PrinterData objects."""
    mk4_raw: dict[str, Any] = {
        "slug": "prusa_mk4",
        "name": "Prusa MK4",
        "active": True,
        "online": 1,
        "paused": False,
        "pauseState": 0,
        "job": "benchy.gcode",
        "jobid": 42,
        "done": 45.678,
        "start": 1700000000.0,
        "printTime": 3600.0,
        "printedTimeComp": 1644.0,
        "layer": 52,
        "ofLayer": 120,
        "linesSend": 45000,
        "totalLines": 100000,
        "activeExtruder": 0,
        "firmware": "Marlin",
        "firmwareURL": "https://marlinfw.org/",
        "speedMultiply": 100,
        "flowMultiply": 98,
        "hasXHome": True,
        "hasYHome": True,
        "hasZHome": True,
        "x": 125.5,
        "y": 80.25,
        "z": 10.4,
        "extruder": [{"error": 0, "output": 65.5, "tempRead": 210.234, "tempSet": 210}],
        "heatedBeds": [{"error": 0, "output": 42.0, "tempRead": 60.1, "tempSet": 60}],
        "heatedChambers": [
            {"error": 0, "output": 15.0, "tempRead": 35.4, "tempSet": 40}
        ],
    }
    voron_raw: dict[str, Any] = {
        "slug": "voron_v0",
        "name": "Voron V0",
        "active": True,
        "online": 0,
        "paused": False,
        "pauseState": 0,
        "job": "none",
        "activeExtruder": 0,
        "extruder": [],
        "heatedBeds": [],
        "heatedChambers": [],
    }
    return {
        "prusa_mk4": PrinterData.from_list_entry(mk4_raw, mk4_raw),
        "voron_v0": PrinterData.from_list_entry(voron_raw, voron_raw),
    }


def _build_mock_client(
    printers: dict[str, PrinterData] | None = None,
) -> MagicMock:
    """Create a mock aiorepetier.RepetierClient with connect/disconnect state."""
    client = MagicMock()
    client.printers = _make_printers() if printers is None else printers
    client.connected = False
    client.refresh_error = None

    async def _connect() -> None:
        client.connected = True

    async def _disconnect() -> None:
        client.connected = False

    async def _refresh() -> dict[str, PrinterData]:
        if client.refresh_error is not None:
            raise client.refresh_error
        return client.printers

    client.async_connect = AsyncMock(side_effect=_connect)
    client.async_disconnect = AsyncMock(side_effect=_disconnect)
    client.async_close = AsyncMock(side_effect=_disconnect)
    client.configure_mock(async_refresh=AsyncMock(side_effect=_refresh))
    return client


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Mock aiorepetier.RepetierClient."""
    client = _build_mock_client()
    with patch(
        "homeassistant.components.repetier.RepetierClient",
        return_value=client,
    ):
        yield client


async def test_setup_and_sensors_via_aiorepetier(
    hass: HomeAssistant,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test legacy YAML setup creates sensors, updates on interval, and closes on stop."""
    config = {
        DOMAIN: [
            {
                CONF_HOST: MOCK_HOST,
                CONF_PORT: 3344,
                CONF_API_KEY: MOCK_API_KEY,
            }
        ]
    }
    assert await async_setup_component(hass, DOMAIN, config) is True
    await hass.async_block_till_done()

    state = hass.states.get(MK4_STATE_ENTITY_ID)
    assert state is not None
    assert state.state == "printing"
    assert state.attributes["firmware"] == "Marlin"
    assert state.attributes["x_homed"] is True

    extruder = hass.states.get("sensor.prusa_mk4_extruder_0")
    assert extruder is not None
    assert extruder.state == "210.23"
    assert extruder.attributes["temp_set"] == 210.0
    assert extruder.attributes["output"] == 65.5

    bed = hass.states.get("sensor.prusa_mk4_bed_0")
    assert bed is not None
    assert bed.state == "60.1"

    chamber = hass.states.get("sensor.prusa_mk4_chamber_0")
    assert chamber is not None
    assert chamber.state == "35.4"

    job = hass.states.get("sensor.prusa_mk4_current_job")
    assert job is not None
    assert job.state == "45.68"
    assert job.attributes["job_name"] == "benchy.gcode"
    assert job.attributes["current_layer"] == 52

    assert hass.states.is_state(
        "sensor.prusa_mk4_job_start", "2023-11-14T22:13:20+00:00"
    )
    assert hass.states.is_state("sensor.prusa_mk4_job_end", "2023-11-14T23:13:20+00:00")
    assert hass.states.get(VORON_EXTRUDER_ENTITY_ID) is None
    assert hass.states.is_state("sensor.voron_v0", "off")

    # Bring voron_v0 online and advance scan interval to discover its extruder sensor.
    voron_online_raw: dict[str, Any] = {
        "slug": "voron_v0",
        "name": "Voron V0",
        "active": True,
        "online": 1,
        "paused": False,
        "job": "none",
        "activeExtruder": 0,
        "extruder": [{"error": 0, "output": 0.0, "tempRead": 24.5, "tempSet": 0}],
        "heatedBeds": [],
        "heatedChambers": [],
    }
    mock_client.printers = {
        **mock_client.printers,
        "voron_v0": PrinterData.from_list_entry(voron_online_raw, voron_online_raw),
    }

    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    assert hass.states.is_state(VORON_EXTRUDER_ENTITY_ID, "24.5")
    assert hass.states.is_state("sensor.voron_v0", "idle")

    # Subsequent interval with no new sensors updates cleanly without reloading.
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.is_state(VORON_EXTRUDER_ENTITY_ID, "24.5")

    # Non-connection refresh error logs warning without disconnecting.
    mock_client.refresh_error = RepetierResponseError("bad payload")
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.is_state(MK4_STATE_ENTITY_ID, "printing")
    mock_client.async_disconnect.assert_not_awaited()

    # Connection error disconnects and triggers reconnect on the next interval.
    mock_client.refresh_error = RepetierConnectionError("timeout")
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    mock_client.async_disconnect.assert_awaited_once()
    assert mock_client.connected is False

    voron_reconnected_raw: dict[str, Any] = {
        **voron_online_raw,
        "extruder": [{"error": 0, "output": 0.0, "tempRead": 26.0, "tempSet": 0}],
    }
    mock_client.printers = {
        **mock_client.printers,
        "voron_v0": PrinterData.from_list_entry(
            voron_reconnected_raw, voron_reconnected_raw
        ),
    }
    mock_client.refresh_error = None
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert mock_client.async_connect.await_count == 2
    assert mock_client.connected is True
    assert hass.states.is_state(VORON_EXTRUDER_ENTITY_ID, "26.0")

    # Stop event closes client cleanly.
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    mock_client.async_close.assert_awaited_once()


@pytest.mark.usefixtures("mock_client")
async def test_monitored_conditions_filtering(hass: HomeAssistant) -> None:
    """Test legacy monitored_conditions restricts created sensors."""
    config = {
        DOMAIN: [
            {
                CONF_HOST: MOCK_HOST,
                CONF_API_KEY: MOCK_API_KEY,
                CONF_SENSORS: {CONF_MONITORED_CONDITIONS: ["current_state"]},
            }
        ]
    }
    assert await async_setup_component(hass, DOMAIN, config) is True
    await hass.async_block_till_done()

    assert hass.states.is_state(MK4_STATE_ENTITY_ID, "printing")
    assert hass.states.get("sensor.prusa_mk4_extruder_0") is None
    assert hass.states.is_state("sensor.voron_v0", "off")
    assert hass.states.get("sensor.prusa_mk4_current_job") is None


async def test_setup_fails_on_connection_error(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test setup returns False when Repetier-Server cannot be reached."""
    mock_client.async_connect.side_effect = RepetierConnectionError("refused")
    config = {DOMAIN: [{CONF_HOST: MOCK_HOST, CONF_API_KEY: MOCK_API_KEY}]}
    assert await async_setup_component(hass, DOMAIN, config) is False


async def test_setup_fails_when_no_printers(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test setup returns False and closes client when server reports no printers."""
    mock_client.printers = {}
    config = {DOMAIN: [{CONF_HOST: MOCK_HOST, CONF_API_KEY: MOCK_API_KEY}]}
    assert await async_setup_component(hass, DOMAIN, config) is False
    mock_client.async_close.assert_awaited_once()


async def test_setup_closes_previous_clients_on_later_connect_error(
    hass: HomeAssistant,
) -> None:
    """Test earlier connected clients are closed if a later server fails to connect."""
    first_client = _build_mock_client()
    second_client = _build_mock_client()
    second_client.async_connect.side_effect = RepetierConnectionError("refused")

    config = {
        DOMAIN: [
            {CONF_NAME: "First", CONF_HOST: MOCK_HOST, CONF_API_KEY: MOCK_API_KEY},
            {
                CONF_NAME: "Second",
                CONF_HOST: "192.168.1.51",
                CONF_API_KEY: MOCK_API_KEY,
            },
        ]
    }
    with patch(
        "homeassistant.components.repetier.RepetierClient",
        side_effect=[first_client, second_client],
    ):
        assert await async_setup_component(hass, DOMAIN, config) is False

    first_client.async_close.assert_awaited_once()


async def test_setup_closes_previous_clients_on_later_no_printers(
    hass: HomeAssistant,
) -> None:
    """Test earlier connected clients are closed if a later server has no printers."""
    first_client = _build_mock_client()
    second_client = _build_mock_client(printers={})

    config = {
        DOMAIN: [
            {CONF_NAME: "First", CONF_HOST: MOCK_HOST, CONF_API_KEY: MOCK_API_KEY},
            {
                CONF_NAME: "Second",
                CONF_HOST: "192.168.1.51",
                CONF_API_KEY: MOCK_API_KEY,
            },
        ]
    }
    with patch(
        "homeassistant.components.repetier.RepetierClient",
        side_effect=[first_client, second_client],
    ):
        assert await async_setup_component(hass, DOMAIN, config) is False

    first_client.async_close.assert_awaited_once()
    second_client.async_close.assert_awaited_once()


async def test_duplicate_server_names_rejected(hass: HomeAssistant) -> None:
    """Test YAML schema rejects duplicate server names."""
    config = {
        DOMAIN: [
            {CONF_NAME: "Shop", CONF_HOST: MOCK_HOST, CONF_API_KEY: MOCK_API_KEY},
            {CONF_NAME: "shop", CONF_HOST: "192.168.1.51", CONF_API_KEY: MOCK_API_KEY},
        ]
    }
    assert await async_setup_component(hass, DOMAIN, config) is False


@pytest.mark.usefixtures("mock_client")
async def test_offline_printer_job_sensor_unavailable(hass: HomeAssistant) -> None:
    """Test job sensors report unavailable when printer is offline."""
    config = {
        DOMAIN: [
            {
                CONF_HOST: MOCK_HOST,
                CONF_API_KEY: MOCK_API_KEY,
                CONF_SENSORS: {CONF_MONITORED_CONDITIONS: ["current_job"]},
            }
        ]
    }
    assert await async_setup_component(hass, DOMAIN, config) is True
    await hass.async_block_till_done()

    assert hass.states.is_state("sensor.voron_v0_current_job", STATE_UNAVAILABLE)
