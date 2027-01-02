"""Tests for the Kodi media player."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from http import HTTPStatus
import logging
import math
from typing import Any
from unittest.mock import MagicMock, call, patch

from aiohttp import ClientConnectionError
from freezegun.api import FrozenDateTimeFactory
from pykodi import CannotConnectError, ProtocolError, TransportError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_load_json_object_fixture,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.kodi.const import DOMAIN
from homeassistant.components.media_player import (
    SCAN_INTERVAL,
    MediaPlayerEntityStateAttribute,
    MediaPlayerState,
    MediaType,
)
from homeassistant.components.websocket_api import TYPE_RESULT
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_HOST,
    CONF_NAME,
    CONF_SSL,
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import (
    CoreState,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import AUDIO_PLAYER, VIDEO_PLAYER, set_idle, set_playing, setup_integration
from .util import UUID, login_page_error

ENTITY_ID = "media_player.name"
ATTR_DYNAMIC_RANGE = "dynamic_range"

WATCHDOG_INTERVAL = timedelta(seconds=10)

websocket = pytest.mark.parametrize(
    "can_subscribe", [pytest.param(True, id="websocket")]
)


def player_notification(speed: int) -> dict[str, Any]:
    """Return the data of a Kodi player notification."""
    return {
        "item": {"id": 1, "type": "movie"},
        "player": {"playerid": 1, "speed": speed},
    }


async def advance_time(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, interval: timedelta
) -> None:
    """Let the given time pass."""
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def allow_connect(connection: MagicMock) -> None:
    """Let the next connects to Kodi succeed."""

    async def connect() -> None:
        connection.connected = True

    connection.connect.side_effect = connect


def hold_request(
    mock_kodi: MagicMock, request_name: str
) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold back the reply of a request until it is released.

    Return the event set when the request is sent and the one that releases it.
    """
    request = getattr(mock_kodi, request_name)
    reply = request.side_effect
    requested = asyncio.Event()
    released = asyncio.Event()

    async def pending_request(*args: Any) -> Any:
        result = reply(*args) if reply else request.return_value
        requested.set()
        await released.wait()
        return result

    request.side_effect = pending_request
    return requested, released


def entity_states(events: list[Event[EventStateChangedData]]) -> list[str]:
    """Return the states written for the media player."""
    return [
        event.data["new_state"].state
        for event in events
        if event.data["entity_id"] == ENTITY_ID
    ]


async def start_home_assistant(hass: HomeAssistant) -> None:
    """Announce that Home Assistant has started."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()


async def pass_watchdog_interval(hass: HomeAssistant) -> None:
    """Let the watchdog interval pass."""
    async_fire_time_changed(hass, dt_util.utcnow() + WATCHDOG_INTERVAL)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_connection", "mock_kodi")
@pytest.mark.parametrize(
    "unique_id",
    [pytest.param(UUID, id="unique_id"), pytest.param(None, id="no_unique_id")],
)
async def test_entity_and_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the registered entity and device."""
    with patch("homeassistant.components.kodi.PLATFORMS", [Platform.MEDIA_PLAYER]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert devices == snapshot(name="devices")


POLL_ERRORS = [
    pytest.param(TransportError("Connection lost"), id="transport"),
    pytest.param(ProtocolError(-32100, "Failed", {"error": {}}), id="protocol"),
]


def set_version(mock_kodi: MagicMock, version: dict[str, Any]) -> None:
    """Make Kodi report the given version."""
    get_properties = mock_kodi.get_application_properties.side_effect

    def get_application_properties(properties: list[str]) -> dict[str, Any]:
        reply = get_properties(properties)
        return reply | {key: version for key in properties if key == "version"}

    mock_kodi.get_application_properties.side_effect = get_application_properties


@pytest.mark.usefixtures("mock_connection", "mock_kodi")
@pytest.mark.parametrize(
    ("name", "title", "expected_name"),
    [
        pytest.param(None, "1.1.1.1", "1.1.1.1", id="added_by_hand"),
        pytest.param(None, "Living room", "Living room", id="renamed_entry"),
        pytest.param("cinema", "Living room", "cinema", id="discovered"),
    ],
)
async def test_device_name(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    name: str | None,
    title: str,
    expected_name: str,
) -> None:
    """Test the device takes the name of Kodi, or the entry title without one."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        data={**mock_config_entry.data, CONF_NAME: name},
    )
    await setup_integration(hass, entry)

    (device,) = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert device.name == expected_name
    assert sorted(
        hass.states.get(entity.entity_id).name
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    ) == [expected_name, expected_name]


@pytest.mark.usefixtures("mock_connection", "mock_kodi")
@pytest.mark.parametrize(
    ("host", "ssl", "expected_url"),
    [
        pytest.param("1.1.1.1", False, "http://1.1.1.1:8080", id="http"),
        pytest.param("kodi.local", True, "https://kodi.local:8080", id="https"),
        pytest.param("fd00::1", False, "http://[fd00::1]:8080", id="ipv6"),
        pytest.param("[fd00::1]", False, "http://[fd00::1]:8080", id="ipv6_bracketed"),
        pytest.param("fe80::1%eth0", False, None, id="ipv6_zone"),
    ],
)
async def test_device_configuration_url(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    host: str,
    ssl: bool,
    expected_url: str | None,
) -> None:
    """Test the device links to the web interface of Kodi, if a browser can open it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="name",
        unique_id=mock_config_entry.unique_id,
        data={**mock_config_entry.data, CONF_HOST: host, CONF_SSL: ssl},
    )
    await setup_integration(hass, entry)

    (device,) = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert device.configuration_url == expected_url


@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_device_configuration_url_removed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a host a browser cannot open removes the link of the earlier host."""
    await setup_integration(hass, mock_config_entry)

    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_HOST: "fe80::1%eth0"},
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.configuration_url is None


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    "can_subscribe",
    [pytest.param(True, id="websocket"), pytest.param(False, id="http")],
)
@pytest.mark.parametrize(
    ("version", "expected_version"),
    [
        pytest.param({"major": 21, "minor": 3, "tag": "stable"}, "21.3", id="stable"),
        pytest.param(
            {"major": 23, "minor": 0, "tag": "alpha", "tagversion": "1"},
            "23.0-ALPHA1",
            id="alpha",
        ),
        pytest.param(
            {"major": 22, "minor": 0, "tag": "beta", "tagversion": "2"},
            "22.0-BETA2",
            id="beta",
        ),
        pytest.param(
            {"major": 22, "minor": 0, "tag": "releasecandidate", "tagversion": "2"},
            "22.0-RC2",
            id="release_candidate",
        ),
        pytest.param(
            {"major": 23, "minor": 0, "tag": "alpha"}, "23.0-ALPHA", id="no_tagversion"
        ),
        pytest.param(
            {"major": 23, "minor": 0, "tag": "prealpha"}, "23.0-PREALPHA", id="prealpha"
        ),
    ],
)
async def test_device_version(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    version: dict[str, Any],
    expected_version: str,
) -> None:
    """Test the device shows the version of Kodi with its suffix."""
    set_version(mock_kodi, version)

    await setup_integration(hass, mock_config_entry)

    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.sw_version == expected_version


@pytest.mark.usefixtures("mock_connection", "mock_kodi")
@pytest.mark.parametrize(
    "can_subscribe",
    [pytest.param(True, id="websocket"), pytest.param(False, id="http")],
)
async def test_device_version_with_disabled_media_player(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the device gets the version when the media player is disabled."""
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "media_player",
        DOMAIN,
        UUID,
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID) is None
    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.sw_version == "21.2"


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize("error", POLL_ERRORS)
async def test_http_version_after_outage(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """Test the poll reads the version once, and again after an outage."""
    await setup_integration(hass, mock_config_entry)
    await advance_time(hass, freezer, SCAN_INTERVAL)
    mock_kodi.get_application_properties.assert_awaited_once_with(["version"])

    mock_kodi.get_players.side_effect = error
    await advance_time(hass, freezer, SCAN_INTERVAL)
    await advance_time(hass, freezer, SCAN_INTERVAL)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    # No version request while Kodi cannot be reached
    mock_kodi.get_application_properties.assert_awaited_once_with(["version"])

    # Kodi was updated while it could not be reached
    set_version(mock_kodi, {"major": 22, "minor": 0, "tag": "stable"})
    mock_kodi.get_players.side_effect = None
    await advance_time(hass, freezer, SCAN_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE
    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.sw_version == "22.0"
    assert mock_kodi.get_application_properties.await_count == 2

    await advance_time(hass, freezer, SCAN_INTERVAL)

    assert mock_kodi.get_application_properties.await_count == 2


async def test_http_version_after_reload(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test the first poll after a reload reads the version again."""
    await setup_integration(hass, mock_config_entry)
    set_version(mock_kodi, {"major": 22, "minor": 0, "tag": "stable"})

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    # The setup creates a new connection, a real HTTP one is always connected
    mock_connection.connected = True
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.sw_version == "22.0"


async def test_http_version_kept_while_kodi_is_away(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a setup that cannot reach Kodi keeps the version of the device."""
    await setup_integration(hass, mock_config_entry)
    mock_kodi.get_players.side_effect = TransportError("Timed out")
    mock_kodi.get_application_properties.side_effect = TransportError("Timed out")

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    # The setup creates a new connection, a real HTTP one is always connected
    mock_connection.connected = True
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.sw_version == "21.2"


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize("error", POLL_ERRORS)
async def test_http_failed_version_request(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Test a failed version request keeps the state, and the next poll reads it."""
    get_properties = mock_kodi.get_application_properties.side_effect

    def fail_version(properties: list[str]) -> dict[str, Any]:
        if properties == ["version"]:
            raise error
        return get_properties(properties)

    mock_kodi.get_application_properties.side_effect = fail_version
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE
    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.sw_version is None
    assert "Error refreshing" not in caplog.text

    mock_kodi.get_application_properties.side_effect = get_properties
    await advance_time(hass, freezer, SCAN_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE
    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.sw_version == "21.2"


@pytest.mark.usefixtures("mock_connection")
async def test_http_failed_version_request_after_outage(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the version is asked again after it failed on the first poll back."""
    await setup_integration(hass, mock_config_entry)
    mock_kodi.get_players.side_effect = TransportError("Connection lost")
    await advance_time(hass, freezer, SCAN_INTERVAL)
    get_properties = mock_kodi.get_application_properties.side_effect

    def fail_version(properties: list[str]) -> dict[str, Any]:
        if properties == ["version"]:
            raise TransportError("Timed out")
        return get_properties(properties)

    mock_kodi.get_players.side_effect = None
    mock_kodi.get_application_properties.side_effect = fail_version
    await advance_time(hass, freezer, SCAN_INTERVAL)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE

    mock_kodi.get_application_properties.side_effect = get_properties
    set_version(mock_kodi, {"major": 22, "minor": 0, "tag": "stable"})
    await advance_time(hass, freezer, SCAN_INTERVAL)

    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.sw_version == "22.0"


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize("error", POLL_ERRORS)
async def test_http_version_after_a_late_poll_error(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """Test a poll that fails after the player list reads the version again."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    mock_kodi.get_player_properties.side_effect = error
    await advance_time(hass, freezer, SCAN_INTERVAL)

    mock_kodi.get_player_properties.side_effect = None
    await set_playing(hass, mock_kodi)
    set_version(mock_kodi, {"major": 22, "minor": 0, "tag": "stable"})
    await advance_time(hass, freezer, SCAN_INTERVAL)

    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.sw_version == "22.0"


async def hold_version_read(
    hass: HomeAssistant,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    error: Exception | None = None,
) -> asyncio.Event:
    """Start an update that reads the version again and hold back the reply.

    Return the event that releases the reply, or the error when one is given.
    """
    players = mock_kodi.get_players.side_effect
    mock_kodi.get_players.side_effect = TransportError("Connection lost")
    await advance_time(hass, freezer, SCAN_INTERVAL)
    mock_kodi.get_players.side_effect = players
    set_version(mock_kodi, {"major": 21, "minor": 5, "tag": "stable"})
    requested, released = hold_request(mock_kodi, "get_application_properties")
    if error is not None:
        held = mock_kodi.get_application_properties.side_effect

        async def fail_version(properties: list[str]) -> dict[str, Any]:
            result = await held(properties)
            if properties == ["version"]:
                raise error
            return result

        mock_kodi.get_application_properties.side_effect = fail_version
    assert await async_setup_component(hass, "homeassistant", {})
    hass.async_create_task(
        hass.services.async_call(
            "homeassistant",
            "update_entity",
            {ATTR_ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    )
    await requested.wait()
    return released


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(None, id="reply"),
        pytest.param(TransportError("Timed out"), id="error"),
    ],
)
async def test_http_version_reply_after_removal(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: Exception | None,
) -> None:
    """Test a version reply or error after the entry is removed ends the update."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    released = await hold_version_read(hass, mock_kodi, freezer, error)
    requests = mock_kodi.get_application_properties.await_count

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    released.set()
    await hass.async_block_till_done()

    assert mock_kodi.get_application_properties.await_count == requests
    assert [
        record for record in caplog.records if record.levelno >= logging.ERROR
    ] == []


async def test_http_version_reply_after_reload(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a version reply for the entry before a reload does not replace the new one."""
    await setup_integration(hass, mock_config_entry)
    released = await hold_version_read(hass, mock_kodi, freezer)

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    # The setup creates a new connection, a real HTTP one is always connected
    mock_connection.connected = True
    mock_kodi.get_application_properties.side_effect = None
    mock_kodi.get_application_properties.return_value = {
        "version": {"major": 22, "minor": 0, "tag": "stable"}
    }
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    released.set()
    await hass.async_block_till_done()

    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.sw_version == "22.0"


@websocket
async def test_websocket_version_is_read_by_the_connection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
) -> None:
    """Test the media player leaves the version request to the connection."""
    mock_kodi.get_application_properties.side_effect = TransportError("Timed out")

    await setup_integration(hass, mock_config_entry)

    # One read at the connect and one at the first run of the watchdog
    assert mock_kodi.get_application_properties.await_count == 2


@pytest.mark.parametrize(
    "can_subscribe",
    [pytest.param(True, id="websocket"), pytest.param(False, id="http")],
)
async def test_added_with_the_state_of_kodi(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test the media player is added and reloaded with the state Kodi reports."""
    allow_connect(mock_connection)
    await set_playing(hass, mock_kodi)
    players = mock_kodi.get_players.return_value

    async def get_players() -> list[dict[str, Any]]:
        await asyncio.sleep(0)
        return players

    mock_kodi.get_players.side_effect = get_players
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    await setup_integration(hass, mock_config_entry)
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_states(events) == [
        MediaPlayerState.PLAYING,
        STATE_UNAVAILABLE,
        MediaPlayerState.PLAYING,
    ]


@websocket
async def test_websocket_added_without_kodi(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test the media player is added without a request while Kodi is off."""
    mock_connection.connected = False
    mock_connection.connect.side_effect = CannotConnectError

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    mock_kodi.get_players.assert_not_awaited()


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("speed", "expected_state"),
    [
        pytest.param(0, MediaPlayerState.PAUSED, id="paused"),
        pytest.param(1, MediaPlayerState.PLAYING, id="playing"),
    ],
)
async def test_polled_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    speed: int,
    expected_state: MediaPlayerState,
) -> None:
    """Test the state derived from the polled playback speed."""
    await set_playing(hass, mock_kodi, speed=speed)
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, SCAN_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == expected_state


@pytest.mark.parametrize(
    ("connected", "get_players"),
    [
        pytest.param(False, {"return_value": [VIDEO_PLAYER]}, id="not_connected"),
        pytest.param(
            True,
            {"side_effect": TransportError("Connection lost")},
            id="request_failed",
        ),
        pytest.param(True, {"return_value": None}, id="players_unavailable"),
    ],
)
async def test_polled_state_turns_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    connected: bool,
    get_players: dict[str, Any],
) -> None:
    """Test losing Kodi while polling turns the state off."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    await advance_time(hass, freezer, SCAN_INTERVAL)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING

    mock_connection.connected = connected
    mock_kodi.get_players.configure_mock(**get_players)
    await advance_time(hass, freezer, SCAN_INTERVAL)

    state = hass.states.get(ENTITY_ID)
    assert state.state == MediaPlayerState.OFF
    assert MediaPlayerEntityStateAttribute.MEDIA_TITLE not in state.attributes


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.freeze_time("2026-01-01 12:00:00+00:00")
@pytest.mark.parametrize(
    ("players", "fixture", "properties"),
    [
        pytest.param([VIDEO_PLAYER], "movie.json", {}, id="movie"),
        pytest.param([VIDEO_PLAYER], "episode.json", {}, id="episode"),
        pytest.param([AUDIO_PLAYER], "song.json", {}, id="song"),
        pytest.param([VIDEO_PLAYER], "channel.json", {"live": True}, id="live_channel"),
        pytest.param(
            [VIDEO_PLAYER, AUDIO_PLAYER], "movie.json", {}, id="first_of_two_players"
        ),
    ],
)
async def test_state_attributes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
    players: list[dict[str, Any]],
    fixture: str,
    properties: dict[str, Any],
) -> None:
    """Test the state attributes for each kind of playing item."""
    item = await async_load_json_object_fixture(hass, fixture, DOMAIN)
    await set_playing(hass, mock_kodi, item, players, **properties)
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, SCAN_INTERVAL)

    # The entity picture contains a random access token
    assert hass.states.get(ENTITY_ID) == snapshot(
        exclude=props(EntityStateAttribute.ENTITY_PICTURE)
    )


@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_idle_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the state and attributes while nothing is playing."""
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, SCAN_INTERVAL)

    assert hass.states.get(ENTITY_ID) == snapshot


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("item", "expected_title"),
    [
        pytest.param(
            {"title": "Title", "label": "Label", "file": "/movie.mkv"},
            "Title",
            id="title",
        ),
        pytest.param(
            {"title": "", "label": "Label", "file": "/movie.mkv"},
            "Label",
            id="label",
        ),
        pytest.param(
            {"title": "", "label": "", "file": "/movie.mkv"},
            "/movie.mkv",
            id="file",
        ),
    ],
)
async def test_media_title_fallback(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    item: dict[str, Any],
    expected_title: str,
) -> None:
    """Test the media title falls back to the label and then the file."""
    await set_playing(hass, mock_kodi, item)
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, SCAN_INTERVAL)

    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.MEDIA_TITLE
        ]
        == expected_title
    )


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("players", "item_type", "expected_content_type"),
    [
        pytest.param([VIDEO_PLAYER], "episode", MediaType.TVSHOW, id="known_type"),
        pytest.param([VIDEO_PLAYER], "unknown", MediaType.VIDEO, id="unknown_video"),
        pytest.param([AUDIO_PLAYER], "unknown", MediaType.MUSIC, id="unknown_audio"),
        pytest.param([VIDEO_PLAYER], "channel", MediaType.VIDEO, id="tv_channel"),
        pytest.param([AUDIO_PLAYER], "channel", MediaType.MUSIC, id="radio_channel"),
        pytest.param(
            [VIDEO_PLAYER, AUDIO_PLAYER],
            "unknown",
            MediaType.VIDEO,
            id="first_of_two_players",
        ),
    ],
)
async def test_media_content_type(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    players: list[dict[str, Any]],
    item_type: str,
    expected_content_type: MediaType,
) -> None:
    """Test unknown and channel items use the type of the active player."""
    await set_playing(hass, mock_kodi, {"type": item_type, "label": "Label"}, players)
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, SCAN_INTERVAL)

    state = hass.states.get(ENTITY_ID)
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE]
        == expected_content_type
    )


@pytest.mark.usefixtures("mock_connection")
async def test_media_position_updated_at(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the position timestamp only moves when the position changes."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)

    first_update = dt_util.utcnow()
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 4205
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
        == first_update
    )

    await advance_time(hass, freezer, SCAN_INTERVAL)
    state = hass.states.get(ENTITY_ID)
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
        == first_update
    )

    await set_playing(
        hass,
        mock_kodi,
        time={"hours": 1, "minutes": 11, "seconds": 0, "milliseconds": 71},
    )
    await advance_time(hass, freezer, SCAN_INTERVAL)
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 4260
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
        == dt_util.utcnow()
    )


@pytest.mark.usefixtures("mock_connection")
async def test_media_position_updated_at_after_idle(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the position timestamp is set again after playback was stopped."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    await advance_time(hass, freezer, SCAN_INTERVAL)

    set_idle(mock_kodi)
    await advance_time(hass, freezer, SCAN_INTERVAL)
    state = hass.states.get(ENTITY_ID)
    assert state.state == MediaPlayerState.IDLE
    assert (
        MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT
        not in state.attributes
    )

    await set_playing(hass, mock_kodi)
    await advance_time(hass, freezer, SCAN_INTERVAL)
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 4205
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
        == dt_util.utcnow()
    )


@pytest.mark.usefixtures("mock_connection")
async def test_entity_picture(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the thumbnail of the playing item is exposed as entity picture."""
    await set_playing(
        hass, mock_kodi, {"label": "Movie", "thumbnail": "image://movie.jpg/"}
    )
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, SCAN_INTERVAL)

    assert EntityStateAttribute.ENTITY_PICTURE in hass.states.get(ENTITY_ID).attributes
    mock_kodi.thumbnail_url.assert_called_with("image://movie.jpg/")


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("item", "expected_dynamic_range"),
    [
        pytest.param({"label": "Label"}, "sdr", id="no_streamdetails"),
        pytest.param(
            {"streamdetails": {"video": [{"hdrtype": ""}]}},
            "sdr",
            id="empty_hdrtype",
        ),
        pytest.param(
            {"streamdetails": {"video": [{"hdrtype": "hdr10"}]}},
            "hdr10",
            id="hdr10",
        ),
        pytest.param(
            {"streamdetails": {"video": [{"hdrtype": "hlg"}, {"hdrtype": "hdr10"}]}},
            "hlg",
            id="first_of_two_streams",
        ),
    ],
)
async def test_dynamic_range(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    item: dict[str, Any],
    expected_dynamic_range: str,
) -> None:
    """Test the dynamic range attribute follows the video stream details."""
    await set_playing(hass, mock_kodi, item)
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, SCAN_INTERVAL)

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_DYNAMIC_RANGE] == expected_dynamic_range


@pytest.mark.usefixtures("mock_kodi")
async def test_no_dynamic_range_when_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the dynamic range attribute is not set while Kodi is off."""
    mock_connection.connected = False
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, SCAN_INTERVAL)

    state = hass.states.get(ENTITY_ID)
    assert state.state == MediaPlayerState.OFF
    assert ATTR_DYNAMIC_RANGE not in state.attributes


@websocket
async def test_websocket_setup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a connected websocket refreshes the state and the device."""
    await set_playing(hass, mock_kodi)

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.unique_id), mock_config_entry.entry_id
    )
    assert device.sw_version == "21.2"


@websocket
@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("speed", "expected_state"),
    [
        pytest.param(0, MediaPlayerState.PAUSED, id="paused"),
        pytest.param(1, MediaPlayerState.PLAYING, id="playing"),
    ],
)
async def test_websocket_setup_while_refresh_in_progress(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    speed: int,
    expected_state: MediaPlayerState,
) -> None:
    """Test adding the entity while Kodi is playing and the first refresh is pending."""
    await set_playing(hass, mock_kodi, speed=speed)
    get_player_properties = mock_kodi.get_player_properties.side_effect

    async def slow_get_player_properties(*args: Any) -> dict[str, Any]:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return get_player_properties(*args)

    async def slow_ping() -> bool:
        await asyncio.sleep(0)
        return True

    mock_kodi.get_player_properties.side_effect = slow_get_player_properties
    mock_kodi.ping.side_effect = slow_ping

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == expected_state


@websocket
@pytest.mark.usefixtures("mock_connection")
async def test_websocket_does_not_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the state is only refreshed by notifications over the websocket."""
    await setup_integration(hass, mock_config_entry)
    mock_kodi.get_players.reset_mock()

    await advance_time(hass, freezer, SCAN_INTERVAL)

    mock_kodi.get_players.assert_not_awaited()


@websocket
@pytest.mark.parametrize(
    ("notification", "speed", "expected_state"),
    [
        pytest.param("OnPlay", 1, MediaPlayerState.PLAYING, id="play"),
        pytest.param("OnPause", 0, MediaPlayerState.PAUSED, id="pause"),
        pytest.param("OnResume", 1, MediaPlayerState.PLAYING, id="resume"),
        pytest.param("OnAVStart", 1, MediaPlayerState.PLAYING, id="av_start"),
        pytest.param("OnAVChange", 1, MediaPlayerState.PLAYING, id="av_change"),
        pytest.param("OnSeek", 1, MediaPlayerState.PLAYING, id="seek"),
        pytest.param("OnSpeedChanged", 2, MediaPlayerState.PLAYING, id="speed_changed"),
    ],
)
async def test_websocket_player_notification(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    notification: str,
    speed: int,
    expected_state: MediaPlayerState,
) -> None:
    """Test player notifications refresh the state from Kodi."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE
    await set_playing(hass, mock_kodi, speed=speed)

    getattr(mock_connection.server.Player, notification)(
        "xbmc", player_notification(speed)
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == expected_state
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_TITLE] == "Movie title"
    )


@websocket
async def test_websocket_refresh_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a failed refresh keeps the state reported by the notification."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    mock_kodi.get_players.side_effect = TransportError("Connection lost")

    mock_connection.server.Player.OnPause("xbmc", player_notification(0))
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PAUSED


async def stop_playback(connection: MagicMock) -> None:
    """Let Kodi report that the playback stopped."""
    connection.server.Player.OnStop(
        "xbmc", {"end": False, "item": {"id": 1, "type": "movie"}}
    )


async def quit_kodi(connection: MagicMock) -> None:
    """Let Kodi report that it quits."""
    await connection.server.System.OnQuit("xbmc", None)


REFRESH_REQUESTS = [
    "get_players",
    "get_application_properties",
    "get_player_properties",
    "get_playing_item_properties",
]


@websocket
@pytest.mark.parametrize("request_name", REFRESH_REQUESTS)
@pytest.mark.parametrize(
    ("notification", "expected_state"),
    [
        pytest.param(stop_playback, MediaPlayerState.IDLE, id="stop"),
        pytest.param(quit_kodi, MediaPlayerState.OFF, id="quit"),
    ],
)
async def test_websocket_reset_during_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    caplog: pytest.LogCaptureFixture,
    request_name: str,
    notification: Callable[[MagicMock], Awaitable[None]],
    expected_state: MediaPlayerState,
) -> None:
    """Test a stop or quit ends a refresh that waits for a reply."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING
    request = getattr(mock_kodi, request_name)
    reply = request.side_effect
    requested = asyncio.Event()
    replied = asyncio.Event()

    async def pending_request(*args: Any) -> Any:
        result = reply(*args) if reply else request.return_value
        requested.set()
        await replied.wait()
        return result

    request.side_effect = pending_request
    mock_kodi.reset_mock()

    async with asyncio.timeout(5):
        mock_connection.server.Player.OnPause("xbmc", player_notification(0))
        await requested.wait()
        await notification(mock_connection)
        replied.set()
        await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == expected_state
    assert MediaPlayerEntityStateAttribute.MEDIA_TITLE not in state.attributes
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    for later_request in REFRESH_REQUESTS[REFRESH_REQUESTS.index(request_name) + 1 :]:
        getattr(mock_kodi, later_request).assert_not_awaited()


@websocket
async def test_websocket_seek_refreshes_position(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a seek in the playing library item refreshes the position."""
    item = await async_load_json_object_fixture(hass, "movie.json", DOMAIN)
    await set_playing(hass, mock_kodi, item)
    await setup_integration(hass, mock_config_entry)
    await set_playing(
        hass,
        mock_kodi,
        item,
        time={"hours": 1, "minutes": 11, "seconds": 0, "milliseconds": 0},
    )

    mock_connection.server.Player.OnSeek(
        "xbmc",
        {
            "item": {"id": item["id"], "type": "movie"},
            "player": {"playerid": 1, "speed": 1},
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 4260


@websocket
async def test_websocket_playback_starts_during_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a playback that starts while a refresh waits for the players."""
    await setup_integration(hass, mock_config_entry)
    requested, released = hold_request(mock_kodi, "get_players")

    async with asyncio.timeout(5):
        mock_connection.server.Player.OnPlay("xbmc", player_notification(1))
        await requested.wait()
        await set_playing(hass, mock_kodi)
        mock_connection.server.Player.OnAVStart("xbmc", player_notification(1))
        mock_connection.server.Player.OnAVChange("xbmc", player_notification(1))
        released.set()
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING
    # Two for the setup, the refresh that was held, and one for both notifications
    assert mock_kodi.get_players.await_count == 4


@websocket
async def test_websocket_pause_during_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a pause while a refresh waits for the speed read before it."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    requested, released = hold_request(mock_kodi, "get_player_properties")

    async with asyncio.timeout(5):
        mock_connection.server.Player.OnSeek("xbmc", player_notification(1))
        await requested.wait()
        await set_playing(hass, mock_kodi, speed=0)
        mock_connection.server.Player.OnPause("xbmc", player_notification(0))
        released.set()
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PAUSED


@websocket
async def test_websocket_seek_during_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a seek while a refresh waits for the position read before it."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    requested, released = hold_request(mock_kodi, "get_player_properties")

    async with asyncio.timeout(5):
        mock_connection.server.Player.OnSeek("xbmc", player_notification(1))
        await requested.wait()
        await set_playing(
            hass,
            mock_kodi,
            time={"hours": 1, "minutes": 11, "seconds": 0, "milliseconds": 0},
        )
        mock_connection.server.Player.OnSeek("xbmc", player_notification(1))
        released.set()
        await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 4260


@websocket
async def test_websocket_new_item_after_failed_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a new item is read when the refresh before it fails."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    requested = asyncio.Event()
    released = asyncio.Event()

    async def failing_request(*args: Any) -> dict[str, Any]:
        requested.set()
        await released.wait()
        raise ProtocolError(-32100, "Failed to execute method.", {"error": {}})

    mock_kodi.get_playing_item_properties.side_effect = failing_request

    async with asyncio.timeout(5):
        mock_connection.server.Player.OnSeek("xbmc", player_notification(1))
        await requested.wait()
        await set_playing(
            hass,
            mock_kodi,
            await async_load_json_object_fixture(hass, "song.json", DOMAIN),
            [AUDIO_PLAYER],
        )
        mock_connection.server.Player.OnPlay("xbmc", player_notification(1))
        released.set()
        await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_TITLE] == "Song title"


@websocket
async def test_websocket_pause_during_repeated_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a pause during the refresh repeated for a playback start."""
    await setup_integration(hass, mock_config_entry)
    players_requested, players_released = hold_request(mock_kodi, "get_players")

    async with asyncio.timeout(5):
        mock_connection.server.Player.OnPlay("xbmc", player_notification(1))
        await players_requested.wait()
        await set_playing(hass, mock_kodi)
        requested, released = hold_request(mock_kodi, "get_player_properties")
        mock_connection.server.Player.OnAVStart("xbmc", player_notification(1))
        players_released.set()
        await requested.wait()
        await set_playing(hass, mock_kodi, speed=0)
        mock_connection.server.Player.OnPause("xbmc", player_notification(0))
        released.set()
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PAUSED


@websocket
async def test_websocket_pause_during_first_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test the entity is added paused after a pause during its first refresh."""
    await set_playing(hass, mock_kodi)
    requested, released = hold_request(mock_kodi, "get_player_properties")
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    async with asyncio.timeout(5):
        setup = hass.async_create_task(setup_integration(hass, mock_config_entry))
        await requested.wait()
        await set_playing(hass, mock_kodi, speed=0)
        mock_connection.server.Player.OnPause("xbmc", player_notification(0))
        released.set()
        await setup

    assert entity_states(events) == [MediaPlayerState.PAUSED]


@websocket
@pytest.mark.parametrize("request_name", REFRESH_REQUESTS)
@pytest.mark.parametrize(
    ("notification", "expected_state"),
    [
        pytest.param(stop_playback, MediaPlayerState.IDLE, id="stop"),
        pytest.param(quit_kodi, MediaPlayerState.OFF, id="quit"),
    ],
)
async def test_websocket_reset_during_first_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    request_name: str,
    notification: Callable[[MagicMock], Awaitable[None]],
    expected_state: MediaPlayerState,
) -> None:
    """Test a stop or quit while the first refresh waits for a reply."""
    await set_playing(hass, mock_kodi)
    requested, released = hold_request(mock_kodi, request_name)
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    async with asyncio.timeout(5):
        setup = hass.async_create_task(setup_integration(hass, mock_config_entry))
        await requested.wait()
        set_idle(mock_kodi)
        await notification(mock_connection)
        released.set()
        await setup

    assert entity_states(events) == [expected_state]


@websocket
async def test_websocket_disable_during_first_refresh(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test an entity disabled during its first refresh gets no state."""
    allow_connect(mock_connection)
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    requested, released = hold_request(mock_kodi, "get_player_properties")

    async with asyncio.timeout(5):
        setup = hass.async_create_task(
            hass.config_entries.async_setup(mock_config_entry.entry_id)
        )
        await requested.wait()
        entity_registry.async_update_entity(
            ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
        )
        released.set()
        await setup
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID) is None


@websocket
@pytest.mark.parametrize(
    "initial_players",
    [pytest.param([VIDEO_PLAYER], id="playing"), pytest.param([], id="idle")],
)
async def test_websocket_volume_after_stop_during_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    initial_players: list[dict[str, Any]],
) -> None:
    """Test a stop drops the refresh a notification asked for before it."""
    await set_playing(hass, mock_kodi)
    mock_kodi.get_players.return_value = initial_players
    await setup_integration(hass, mock_config_entry)
    await set_playing(hass, mock_kodi)
    requested, released = hold_request(mock_kodi, "get_players")

    async with asyncio.timeout(5):
        mock_connection.server.Player.OnPlay("xbmc", player_notification(1))
        await requested.wait()
        mock_connection.server.Player.OnPause("xbmc", player_notification(0))
        set_idle(mock_kodi)
        await stop_playback(mock_connection)
        mock_connection.server.Application.OnVolumeChanged(
            "xbmc", {"volume": 35, "muted": True}
        )
        released.set()
        await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == MediaPlayerState.IDLE
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.35
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is True
    # Two for the setup and the refresh that was held
    assert mock_kodi.get_players.await_count == 3


@websocket
async def test_websocket_no_refresh_after_disable(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a refresh requested during a refresh is dropped when disabled."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    requested, released = hold_request(mock_kodi, "get_players")
    removed = asyncio.Event()

    @callback
    def is_removal(data: EventStateChangedData) -> bool:
        return data["entity_id"] == ENTITY_ID and data["new_state"] is None

    @callback
    def set_removed(event: Event[EventStateChangedData]) -> None:
        removed.set()

    hass.bus.async_listen(EVENT_STATE_CHANGED, set_removed, event_filter=is_removal)

    async with asyncio.timeout(5):
        mock_connection.server.Player.OnSeek("xbmc", player_notification(1))
        await requested.wait()
        mock_connection.server.Player.OnSeek("xbmc", player_notification(1))
        # The entry reloads 30 s later, the connection stays open until then
        entity_registry.async_update_entity(
            ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
        )
        await removed.wait()
        released.set()
        await hass.async_block_till_done()

    # Two for the setup and the refresh that was held
    assert mock_kodi.get_players.await_count == 3


@websocket
async def test_websocket_stop(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the stop notification sets the state to idle without a refresh."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING
    mock_kodi.get_players.reset_mock()

    mock_connection.server.Player.OnStop(
        "xbmc", {"end": False, "item": {"id": 1, "type": "movie"}}
    )
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID) == snapshot
    mock_kodi.get_players.assert_not_awaited()


@websocket
async def test_websocket_volume_changed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test the volume notification updates the state without a refresh."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.8
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is False
    mock_kodi.get_players.reset_mock()

    mock_connection.server.Application.OnVolumeChanged(
        "xbmc", {"volume": 35, "muted": True}
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.35
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is True
    mock_kodi.get_players.assert_not_awaited()


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_websocket_keypress(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
) -> None:
    """Test a key press notification is fired as an event."""
    await setup_integration(hass, mock_config_entry)
    events = async_capture_events(hass, f"{DOMAIN}_keypress")

    mock_connection.server.Other.OnKeyPress("KodiLivingroom", {"key": "volume_up"})
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data == {
        "type": "keypress",
        "device_id": entity_registry.async_get(ENTITY_ID).device_id,
        "entity_id": ENTITY_ID,
        "sender": "KodiLivingroom",
        "data": {"key": "volume_up"},
    }


@websocket
async def test_websocket_keypress_before_version(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a key press before Kodi told its version names the device."""
    mock_kodi.get_application_properties.side_effect = TransportError("Timed out")
    await setup_integration(hass, mock_config_entry)
    events = async_capture_events(hass, f"{DOMAIN}_keypress")

    mock_connection.server.Other.OnKeyPress("KodiLivingroom", {"key": "volume_up"})
    await hass.async_block_till_done()

    assert [event.data["device_id"] for event in events] == [
        entity_registry.async_get(ENTITY_ID).device_id
    ]


@websocket
@pytest.mark.parametrize("notification", ["OnQuit", "OnRestart", "OnSleep"])
async def test_websocket_system_notification(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    notification: str,
) -> None:
    """Test Kodi going away turns the state off and closes the connection."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING

    await getattr(mock_connection.server.System, notification)("xbmc", None)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    mock_connection.close.assert_awaited_once()

    mock_connection.server.Player.OnStop(
        "xbmc", {"end": False, "item": {"id": 1, "type": "movie"}}
    )
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF


@websocket
@pytest.mark.parametrize(
    ("core_state", "trigger"),
    [
        pytest.param(
            CoreState.not_running, start_home_assistant, id="home_assistant_started"
        ),
        pytest.param(CoreState.running, pass_watchdog_interval, id="watchdog_interval"),
    ],
)
async def test_watchdog_connects(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    core_state: CoreState,
    trigger: Callable[[HomeAssistant], Awaitable[None]],
) -> None:
    """Test the watchdog connects the websocket and refreshes the state."""

    async def connect() -> None:
        mock_connection.connected = True

    hass.set_state(core_state)
    mock_connection.connected = False
    mock_connection.connect.side_effect = CannotConnectError
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    mock_connection.connect.side_effect = connect

    await trigger(hass)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING


@websocket
@pytest.mark.parametrize(
    "error", [CannotConnectError("Timeout"), TransportError("Connection lost")]
)
async def test_watchdog_ping_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Test a failed ping turns the state off and warns only once."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING
    mock_kodi.ping.side_effect = error

    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    mock_connection.close.assert_awaited_once()

    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    assert caplog.text.count("Unable to ping Kodi via websocket") == 1
    assert "Unable to connect to Kodi via websocket" not in caplog.text


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_watchdog_connect_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed reconnect keeps the state off and warns only once."""
    mock_connection.connected = False
    mock_connection.connect.side_effect = CannotConnectError
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    assert caplog.text.count("Unable to connect to Kodi via websocket") == 1
    mock_connection.close.assert_not_awaited()


@websocket
async def test_watchdog_warns_again_after_ping_failure_and_reconnect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a ping failing again after a reconnect is reported again."""

    async def connect() -> None:
        mock_connection.connected = True

    mock_connection.connect.side_effect = connect
    await setup_integration(hass, mock_config_entry)

    mock_kodi.ping.side_effect = TransportError("Connection lost")
    await advance_time(hass, freezer, WATCHDOG_INTERVAL)
    assert caplog.text.count("Unable to ping Kodi via websocket") == 1
    assert not mock_connection.connected

    await advance_time(hass, freezer, WATCHDOG_INTERVAL)
    assert mock_connection.connected

    await advance_time(hass, freezer, WATCHDOG_INTERVAL)
    assert caplog.text.count("Unable to ping Kodi via websocket") == 2


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_watchdog_warns_again_after_reconnect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a connection lost after a reconnect is reported again."""

    async def connect() -> None:
        mock_connection.connected = True

    mock_connection.connected = False
    mock_connection.connect.side_effect = CannotConnectError
    await setup_integration(hass, mock_config_entry)
    assert caplog.text.count("Unable to connect to Kodi via websocket") == 1

    mock_connection.connect.side_effect = connect
    await advance_time(hass, freezer, WATCHDOG_INTERVAL)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE

    mock_connection.connected = False
    mock_connection.connect.side_effect = CannotConnectError
    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    assert caplog.text.count("Unable to connect to Kodi via websocket") == 2


@websocket
@pytest.mark.parametrize(
    "error", [TransportError("No reply"), ProtocolError("No version")]
)
async def test_watchdog_reconnect_without_version(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Test a reconnected Kodi that does not report its version stays off."""

    async def connect() -> None:
        mock_connection.connected = True

    mock_connection.connect.side_effect = connect
    await setup_integration(hass, mock_config_entry)
    get_application_properties = mock_kodi.get_application_properties.side_effect

    mock_connection.connected = False
    mock_kodi.get_application_properties.side_effect = error
    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    assert caplog.text.count("Unable to connect to Kodi via websocket") == 1

    mock_kodi.get_application_properties.side_effect = get_application_properties
    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_reload_keeps_version_while_kodi_is_off(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
) -> None:
    """Test the device keeps its version if Kodi is off when the entry loads."""
    await setup_integration(hass, mock_config_entry)
    mock_connection.connect.side_effect = CannotConnectError

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.unique_id), mock_config_entry.entry_id
    )
    assert device.sw_version == "21.2"


@websocket
async def test_watchdog_reconnects_after_quit(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the state returns once Kodi is back after it quit."""

    async def connect() -> None:
        mock_connection.connected = True

    mock_connection.connect.side_effect = connect
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)

    await mock_connection.server.System.OnQuit("xbmc", None)
    await mock_connection.server.System.OnQuit("xbmc", None)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    assert not mock_connection.connected

    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING


@websocket
async def test_watchdog_reconnect_refreshes_state_and_version(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a reconnect after a silently lost connection refreshes the entity."""

    async def connect() -> None:
        mock_connection.connected = True

    async def get_application_properties(properties: list[str]) -> dict[str, Any]:
        return {
            "version": {"major": 22, "minor": 0, "tag": "stable"},
            "volume": 50,
            "muted": False,
        }

    mock_connection.connect.side_effect = connect
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE

    mock_connection.connected = False
    await set_playing(hass, mock_kodi)
    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING

    mock_connection.connected = False
    mock_kodi.get_application_properties.side_effect = get_application_properties
    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.unique_id), mock_config_entry.entry_id
    )
    assert device.sw_version == "22.0"


@websocket
async def test_websocket_reconnect_during_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a reconnect while a refresh on the new connection waits for Kodi."""
    allow_connect(mock_connection)
    await setup_integration(hass, mock_config_entry)
    mock_connection.connected = False
    version_requested, version_released = hold_request(
        mock_kodi, "get_application_properties"
    )
    players_requested, players_released = hold_request(mock_kodi, "get_players")

    async_fire_time_changed(hass, dt_util.utcnow() + WATCHDOG_INTERVAL)
    async with asyncio.timeout(5):
        await version_requested.wait()
        # Kodi sends a notification on the new connection before the version
        mock_connection.server.Player.OnPlay("xbmc", player_notification(1))
        await players_requested.wait()
        await set_playing(hass, mock_kodi)
        version_released.set()
        # The watchdog takes the version before the players reply
        await asyncio.sleep(0)
        players_released.set()
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING


@websocket
async def test_websocket_stop_during_refresh_after_reconnect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a stop while the refresh after a reconnect waits for the players."""
    allow_connect(mock_connection)
    await setup_integration(hass, mock_config_entry)
    await quit_kodi(mock_connection)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    await set_playing(hass, mock_kodi)
    requested, released = hold_request(mock_kodi, "get_players")

    async_fire_time_changed(hass, dt_util.utcnow() + WATCHDOG_INTERVAL)
    async with asyncio.timeout(5):
        await requested.wait()
        await stop_playback(mock_connection)
        released.set()
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE


@websocket
async def test_websocket_stop_without_version(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a stop of a playback that started before Kodi reported its version."""
    allow_connect(mock_connection)
    await setup_integration(hass, mock_config_entry)
    await quit_kodi(mock_connection)
    await set_playing(hass, mock_kodi)
    mock_kodi.get_application_properties.side_effect = [
        TransportError("Timed out"),
        {"volume": 80, "muted": False},
    ]
    await pass_watchdog_interval(hass)
    mock_connection.server.Player.OnPlay("xbmc", player_notification(1))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING

    await stop_playback(mock_connection)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE


@websocket
async def test_watchdog_recovers_from_failed_version_request(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the watchdog asks for the version again if Kodi did not answer."""
    get_application_properties = mock_kodi.get_application_properties.side_effect
    failed = False

    def fail_once(properties: list[str]) -> dict[str, Any]:
        nonlocal failed
        if not failed:
            failed = True
            raise TransportError("No reply")
        return get_application_properties(properties)

    mock_kodi.get_application_properties.side_effect = fail_once
    await set_playing(hass, mock_kodi)

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.unique_id), mock_config_entry.entry_id
    )
    assert device.sw_version == "21.2"
    assert "Unable to" not in caplog.text


@websocket
@pytest.mark.parametrize(
    "error", [ProtocolError("No version"), TransportError("No reply")]
)
async def test_watchdog_closes_connection_without_version(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Test a Kodi that answers the ping but not the version request is off."""
    mock_kodi.get_application_properties.side_effect = error

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    mock_connection.close.assert_awaited_once()
    assert caplog.text.count("Unable to connect to Kodi via websocket") == 1
    assert "Unable to ping Kodi via websocket" not in caplog.text


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_watchdog_waits_for_slow_connect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the watchdog does not connect again while a connect is pending."""
    connected = asyncio.Event()

    async def connect() -> None:
        await connected.wait()
        mock_connection.connected = True

    await setup_integration(hass, mock_config_entry)
    mock_connection.connected = False
    mock_connection.connect.reset_mock()
    mock_connection.connect.side_effect = connect

    freezer.tick(WATCHDOG_INTERVAL)
    async_fire_time_changed(hass)
    freezer.tick(WATCHDOG_INTERVAL)
    async_fire_time_changed(hass)
    connected.set()
    await hass.async_block_till_done()

    mock_connection.connect.assert_awaited_once()
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unloading closes the connection and stops the watchdog."""
    await setup_integration(hass, mock_config_entry)

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    mock_connection.close.assert_awaited_once()
    mock_connection.connect.reset_mock()

    await advance_time(hass, freezer, WATCHDOG_INTERVAL)
    await mock_connection.server.System.OnQuit("xbmc", None)
    hass.set_state(CoreState.stopping)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    mock_connection.connect.assert_not_awaited()
    mock_connection.close.assert_awaited_once()


@websocket
async def test_removed_entity_ignores_kodi(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity removed from a loaded entry no longer follows Kodi."""

    async def connect() -> None:
        mock_connection.connected = True

    mock_connection.connect.side_effect = connect
    await setup_integration(hass, mock_config_entry)
    events = async_capture_events(hass, f"{DOMAIN}_keypress")
    entity_registry.async_remove(ENTITY_ID)
    await hass.async_block_till_done()
    mock_kodi.reset_mock()

    mock_connection.server.Player.OnPause("xbmc", player_notification(0))
    mock_connection.server.Other.OnKeyPress("xbmc", {"key": "volume_up"})
    await mock_connection.server.System.OnQuit("xbmc", None)
    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    assert hass.states.get(ENTITY_ID) is None
    assert not events
    mock_kodi.get_players.assert_not_awaited()
    assert mock_connection.connected


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("season", "episode", "expected_season", "expected_episode"),
    [
        pytest.param(-1, -1, None, None, id="unset"),
        pytest.param(-2, -3, None, None, id="other_negative"),
        pytest.param(0, 0, 0, 0, id="special"),
    ],
)
async def test_season_and_episode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    season: int,
    episode: int,
    expected_season: int | None,
    expected_episode: int | None,
) -> None:
    """Test negative season and episode numbers are not reported, while 0 is kept."""
    await set_playing(
        hass,
        mock_kodi,
        {"title": "Title", "season": season, "episode": episode},
    )
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, SCAN_INTERVAL)

    attributes = hass.states.get(ENTITY_ID).attributes
    assert (
        attributes.get(MediaPlayerEntityStateAttribute.MEDIA_SEASON) == expected_season
    )
    assert (
        attributes.get(MediaPlayerEntityStateAttribute.MEDIA_EPISODE)
        == expected_episode
    )


@pytest.mark.usefixtures("mock_connection")
async def test_empty_series_title_and_album(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test empty series title and album name are not reported."""
    await set_playing(hass, mock_kodi, {"title": "Title", "showtitle": "", "album": ""})
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, SCAN_INTERVAL)

    attributes = hass.states.get(ENTITY_ID).attributes
    assert MediaPlayerEntityStateAttribute.MEDIA_SERIES_TITLE not in attributes
    assert MediaPlayerEntityStateAttribute.MEDIA_ALBUM_NAME not in attributes


def command(service: str, data: dict[str, Any], method: str) -> Any:
    """Return a media player action and the Kodi request it sends."""
    return pytest.param(service, data, method, id=service)


COMMANDS = [
    command("volume_up", {}, "volume_up"),
    command("volume_down", {}, "volume_down"),
    command("volume_set", {"volume_level": 0.5}, "set_volume_level"),
    command("volume_mute", {"is_volume_muted": True}, "mute"),
    command("media_play_pause", {}, "play_pause"),
    command("media_play", {}, "play"),
    command("media_pause", {}, "pause"),
    command("media_stop", {}, "stop"),
    command("media_next_track", {}, "next_track"),
    command("media_previous_track", {}, "previous_track"),
    command("media_seek", {"seek_position": 10}, "media_seek"),
    command(
        "play_media",
        {"media_content_type": "channel", "media_content_id": "5"},
        "play_channel",
    ),
]


async def media_player_action(
    hass: HomeAssistant, service: str, data: dict[str, Any]
) -> None:
    """Call a media player action on the Kodi media player."""
    await hass.services.async_call(
        "media_player",
        service,
        {ATTR_ENTITY_ID: ENTITY_ID, **data},
        blocking=True,
    )


async def make_kodi_idle(
    hass: HomeAssistant,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Let a poll find Kodi with nothing playing."""
    set_idle(mock_kodi)
    await advance_time(hass, freezer, SCAN_INTERVAL)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE


async def turn_off_by_poll(
    hass: HomeAssistant,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Let a poll find Kodi gone, which turns the state off."""
    mock_connection.connected = False
    await advance_time(hass, freezer, SCAN_INTERVAL)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF


@pytest.mark.parametrize(
    ("service", "data", "method"),
    [*COMMANDS, command("shuffle_set", {"shuffle": True}, "set_shuffle")],
)
async def test_command_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    service: str,
    data: dict[str, Any],
    method: str,
) -> None:
    """Test a command Kodi fails raises a translated error."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    error = TransportError("Connection lost")
    getattr(mock_kodi, method).side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await media_player_action(hass, service, data)

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "communication_error"
    assert exc_info.value.translation_placeholders == {"name": "name"}
    assert exc_info.value.__cause__ is error


@pytest.mark.parametrize(
    ("error", "translation_key", "text"),
    [
        pytest.param(
            TransportError("Transport Error", None, ClientConnectionError("Reset")),
            "communication_error",
            "Reset",
            id="connection_error",
        ),
        pytest.param(
            ProtocolError(-32100, "Failed to execute method.", {"error": {}}),
            "kodi_error",
            "Failed to execute method. (-32100)",
            id="kodi_error",
        ),
    ],
)
async def test_command_error_reason(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    translation_key: str,
    text: str,
) -> None:
    """Test the error of a command names the kind of failure and logs its reason."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    mock_kodi.play_pause.side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await media_player_action(hass, "media_play_pause", {})

    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"name": "name"}
    assert exc_info.value.__cause__ is error
    assert [
        (record.name, record.levelno, record.getMessage())
        for record in caplog.records
        if record.getMessage().startswith("Running ")
    ] == [
        (
            "homeassistant.components.kodi.media_player",
            logging.DEBUG,
            f"Running async_media_play_pause on name failed: {text}",
        )
    ]


@pytest.mark.parametrize(("service", "data", "method"), COMMANDS)
async def test_command_while_kodi_is_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    service: str,
    data: dict[str, Any],
    method: str,
) -> None:
    """Test a command Kodi fails while it is off says that Kodi is off."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    await turn_off_by_poll(hass, mock_connection, mock_kodi, freezer)
    error = TransportError("Connection lost")
    getattr(mock_kodi, method).side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await media_player_action(hass, service, data)

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "kodi_off"
    assert exc_info.value.translation_placeholders == {"name": "name"}
    assert exc_info.value.__cause__ is error


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        pytest.param(
            TransportError("Connection lost"), "communication_error", id="transport"
        ),
        pytest.param(
            ProtocolError(-32100, "Failed", {"error": {}}), "kodi_error", id="protocol"
        ),
    ],
)
async def test_command_error_while_idle(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    error: Exception,
    translation_key: str,
) -> None:
    """Test a command Kodi fails while nothing plays is not reported as off."""
    set_idle(mock_kodi)
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE
    mock_kodi.volume_up.side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await media_player_action(hass, "volume_up", {})

    assert exc_info.value.translation_key == translation_key


async def test_kodi_error_response_while_kodi_is_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an error response of a Kodi that answers again while off says off."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    await turn_off_by_poll(hass, mock_connection, mock_kodi, freezer)
    mock_kodi.volume_up.side_effect = ProtocolError(-32100, "Failed", {"error": {}})

    with pytest.raises(HomeAssistantError) as exc_info:
        await media_player_action(hass, "volume_up", {})

    assert exc_info.value.translation_key == "kodi_off"


@pytest.mark.parametrize(
    ("make_state", "translation_key"),
    [
        pytest.param(make_kodi_idle, "communication_error", id="idle"),
        pytest.param(turn_off_by_poll, "kodi_off", id="off"),
    ],
)
async def test_command_error_names_the_renamed_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    make_state: Callable[
        [HomeAssistant, MagicMock, MagicMock, FrozenDateTimeFactory],
        Awaitable[None],
    ],
    translation_key: str,
) -> None:
    """Test the error of a command uses the name the user gave the device."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    await make_state(hass, mock_connection, mock_kodi, freezer)
    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    device_registry.async_update_device(device.id, name_by_user="Living room")
    mock_kodi.volume_up.side_effect = TransportError("Connection lost")

    with pytest.raises(HomeAssistantError) as exc_info:
        await media_player_action(hass, "volume_up", {})

    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders["name"] == "Living room"


@pytest.mark.usefixtures("mock_connection")
async def test_command_error_names_a_kodi_added_by_hand(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
) -> None:
    """Test the error of a command for a Kodi without a name uses the entry title."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="1.1.1.1",
        data={**mock_config_entry.data, CONF_NAME: None},
    )
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, entry)
    (entity,) = [
        entity
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if entity.domain == "media_player"
    ]
    mock_kodi.volume_up.side_effect = TransportError("Connection lost")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            "media_player",
            "volume_up",
            {ATTR_ENTITY_ID: entity.entity_id},
            blocking=True,
        )

    assert exc_info.value.translation_placeholders["name"] == "1.1.1.1"


@pytest.mark.parametrize(
    "can_subscribe",
    [pytest.param(False, id="http"), pytest.param(True, id="websocket")],
)
async def test_refresh_error_keeps_the_credentials_out_of_the_log(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the log of a failed refresh leaves out the login sent to Kodi."""
    assert await async_setup_component(hass, "homeassistant", {})
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    mock_kodi.get_player_properties.side_effect = login_page_error()

    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    assert [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.getMessage().startswith("Error refreshing")
    ] == [
        (
            logging.ERROR,
            "Error refreshing name: 200, message='Attempt to decode JSON "
            "with unexpected mimetype: text/html', url='http://1.1.1.1:8080/jsonrpc'",
        )
    ]
    assert "dXNlcjpwYXNz" not in caplog.text


@websocket
async def test_refresh_error_while_kodi_is_off_is_a_debug_message(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a refresh Kodi fails while it is off is logged at debug level."""
    # Without its version Kodi is off, while the connection stays open
    mock_kodi.get_application_properties.side_effect = TransportError("Timed out")
    mock_kodi.get_players.side_effect = TransportError("Gone")

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    assert [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.getMessage().startswith("Error refreshing")
    ] == [(logging.DEBUG, "Error refreshing name: Gone")]


@pytest.mark.parametrize(
    ("make_state", "message"),
    [
        pytest.param(
            make_kodi_idle,
            "Could not communicate with name",
            id="idle",
        ),
        pytest.param(
            turn_off_by_poll,
            "Cannot run the action while name is off",
            id="off",
        ),
    ],
)
async def test_background_command_error_keeps_the_credentials_out_of_the_log(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    make_state: Callable[
        [HomeAssistant, MagicMock, MagicMock, FrozenDateTimeFactory],
        Awaitable[None],
    ],
    message: str,
) -> None:
    """Test the logged error of a command run in the background leaves out the login."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    await make_state(hass, mock_connection, mock_kodi, freezer)
    mock_kodi.volume_up.side_effect = login_page_error()

    await hass.services.async_call(
        "media_player", "volume_up", {ATTR_ENTITY_ID: ENTITY_ID}
    )
    await hass.async_block_till_done()

    assert [
        str(record.exc_info[1])
        for record in caplog.records
        if record.name == "homeassistant.core" and record.exc_info
    ] == [message]
    assert (
        "Running async_volume_up on name failed: 200, message='Attempt to decode "
        "JSON with unexpected mimetype: text/html', url='http://1.1.1.1:8080/jsonrpc'"
    ) in caplog.text
    assert "dXNlcjpwYXNz" not in caplog.text


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("media_type", "media_id", "translation_key"),
    [
        *(
            pytest.param(media_type, "five", "invalid_media_id", id=media_type)
            for media_type in (
                "channel",
                "playlist",
                "movie",
                "episode",
                "tvshow",
                "artist",
                "album",
                "track",
            )
        ),
        *(
            pytest.param("season", media_id, "invalid_season_id", id=case)
            for media_id, case in (
                ("five", "season_word"),
                ("five/1", "season_of_a_word"),
                ("4/one", "season_number_word"),
                ("4/-1", "season_number_negative"),
                ("4/", "season_number_missing"),
                ("/1", "season_without_tv_show"),
                ("4/1/2", "season_with_a_third_part"),
            )
        ),
    ],
)
async def test_play_media_rejects_an_invalid_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    media_type: str,
    media_id: str,
    translation_key: str,
) -> None:
    """Test play_media with an invalid media ID leaves Kodi alone."""
    await setup_integration(hass, mock_config_entry)
    mock_kodi.reset_mock()

    with pytest.raises(ServiceValidationError) as exc_info:
        await media_player_action(
            hass,
            "play_media",
            {"media_content_type": media_type, "media_content_id": media_id},
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"media_id": media_id}
    assert mock_kodi.method_calls == []


def kodi_episodes(*numbers: tuple[int, int]) -> dict[str, Any]:
    """Return a reply of VideoLibrary.GetEpisodes with the ID and the season."""
    return {
        "episodes": [
            {"episodeid": episode_id, "season": season}
            for episode_id, season in numbers
        ]
    }


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("media_type", "media_id", "season_calls", "season", "reply", "episode_ids"),
    [
        pytest.param(
            "tvshow",
            "4",
            [],
            {},
            kodi_episodes((10, 0), (11, 1), (12, 1), (13, 2)),
            [11, 12, 13],
            id="tv_show_without_specials",
        ),
        pytest.param(
            "season",
            "4/2",
            [],
            {"season": 2},
            kodi_episodes((21, 2), (10, 0), (22, 2)),
            [21, 10, 22],
            id="special_between_the_episodes_of_a_season",
        ),
        pytest.param(
            "season",
            "4/0",
            [],
            {"season": 0},
            kodi_episodes((10, 0), (9, 0)),
            [10, 9],
            id="specials",
        ),
        pytest.param(
            "season",
            "25",
            [call.get_season_details(season_id=25, properties=["tvshowid", "season"])],
            {"season": 2},
            kodi_episodes((21, 2), (22, 2)),
            [21, 22],
            id="kodi_season_id",
        ),
    ],
)
async def test_play_media_episodes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    media_type: str,
    media_id: str,
    season_calls: list[Any],
    season: dict[str, int],
    reply: dict[str, Any],
    episode_ids: list[int],
) -> None:
    """Test a TV show or a season plays its episodes in the order of Kodi."""
    await setup_integration(hass, mock_config_entry)
    mock_kodi.get_season_details.return_value = {
        "seasondetails": {"tvshowid": 4, "season": 2}
    }
    mock_kodi.call_method.return_value = reply
    mock_kodi.reset_mock()

    await media_player_action(
        hass,
        "play_media",
        {"media_content_type": media_type, "media_content_id": media_id},
    )

    expected = [
        *season_calls,
        call.call_method(
            "VideoLibrary.GetEpisodes",
            tvshowid=4,
            properties=["season"],
            sort={"method": "episode"},
            **season,
        ),
        call.clear_playlist(1),
        call.add_to_playlist(1, [{"episodeid": item} for item in episode_ids]),
        call.play_playlist(1),
    ]
    assert mock_kodi.method_calls[: len(expected)] == expected


@pytest.mark.usefixtures("mock_connection")
async def test_play_media_long_tv_show(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_kodi: MagicMock
) -> None:
    """Test a long TV show goes to Kodi in several requests before it starts."""
    await setup_integration(hass, mock_config_entry)
    mock_kodi.call_method.return_value = kodi_episodes(
        *((episode_id, 1) for episode_id in range(1, 121))
    )
    mock_kodi.reset_mock()

    await media_player_action(
        hass,
        "play_media",
        {"media_content_type": "tvshow", "media_content_id": "4"},
    )

    assert mock_kodi.method_calls[1:6] == [
        call.clear_playlist(1),
        call.add_to_playlist(1, [{"episodeid": item} for item in range(1, 51)]),
        call.add_to_playlist(1, [{"episodeid": item} for item in range(51, 101)]),
        call.add_to_playlist(1, [{"episodeid": item} for item in range(101, 121)]),
        call.play_playlist(1),
    ]


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("media_type", "media_id", "reply", "requests"),
    [
        pytest.param("tvshow", "4", kodi_episodes(), 1, id="empty_tv_show"),
        pytest.param(
            "tvshow", "4", kodi_episodes((10, 0)), 1, id="tv_show_with_specials_only"
        ),
        pytest.param("season", "4/3", kodi_episodes(), 1, id="empty_season"),
        # Kodi would return the episodes of every TV show
        pytest.param("tvshow", "0", kodi_episodes((11, 1)), 0, id="tv_show_0"),
        pytest.param("season", "0/1", kodi_episodes((11, 1)), 0, id="season_of_0"),
    ],
)
async def test_play_media_without_episodes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    media_type: str,
    media_id: str,
    reply: dict[str, Any],
    requests: int,
) -> None:
    """Test a TV show or a season without episodes leaves the playlist alone."""
    await setup_integration(hass, mock_config_entry)
    mock_kodi.call_method.return_value = reply
    mock_kodi.reset_mock()

    with pytest.raises(ServiceValidationError) as exc_info:
        await media_player_action(
            hass,
            "play_media",
            {"media_content_type": media_type, "media_content_id": media_id},
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_episodes"
    assert exc_info.value.translation_placeholders == {
        "name": "name",
        "media_id": media_id,
    }
    assert [name for name, _, _ in mock_kodi.method_calls] == ["call_method"] * requests


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("error", "translation_key", "placeholders"),
    [
        pytest.param(
            ProtocolError(-32602, "Invalid params."),
            "invalid_season_id",
            {"media_id": "25"},
            id="unknown_season_kodi_21",
        ),
        pytest.param(
            ProtocolError(-32098, "Not found."),
            "invalid_season_id",
            {"media_id": "25"},
            id="unknown_season_kodi_22",
        ),
        pytest.param(
            ProtocolError(-32603, "Internal error."),
            "kodi_error",
            {"name": "name"},
            id="other_error",
        ),
    ],
)
async def test_play_media_failed_season_request(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    error: ProtocolError,
    translation_key: str,
    placeholders: dict[str, str],
) -> None:
    """Test play_media tells an unknown season from another error of Kodi."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    mock_kodi.get_season_details.side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await media_player_action(
            hass,
            "play_media",
            {"media_content_type": "season", "media_content_id": "25"},
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == placeholders
    mock_kodi.clear_playlist.assert_not_called()


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("media", "started"),
    [
        pytest.param(
            [("tvshow", "5"), ("tvshow", "6")],
            [[{"episodeid": 50}], [{"episodeid": 60}]],
            id="tv_shows",
        ),
        pytest.param([("album", "5"), ("album", "6")], [[5], [6]], id="albums"),
        pytest.param(
            [("tvshow", "5"), ("playlist", "1")],
            [[{"episodeid": 50}], [{"episodeid": 50}]],
            id="tv_show_and_video_playlist",
        ),
        pytest.param(
            [("tvshow", "5"), ("movie", "7")],
            [[{"episodeid": 50}], [{"movieid": 7}]],
            id="tv_show_and_movie",
        ),
    ],
)
async def test_play_media_at_the_same_time_keeps_each_playlist(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    media: list[tuple[str, str]],
    started: list[list[Any]],
) -> None:
    """Test two play_media actions at once each start a complete playlist."""
    playlist: list[Any] = []
    started_with: list[list[Any]] = []

    async def let_the_other_action_run() -> None:
        for _ in range(10):
            await asyncio.sleep(0)

    async def clear_playlist(*args: Any) -> None:
        playlist.clear()
        await let_the_other_action_run()

    async def add_to_playlist(playlist_id: int, items: list[Any]) -> None:
        playlist.extend(items)
        await let_the_other_action_run()

    async def add_album_to_playlist(album_id: int) -> None:
        playlist.append(album_id)
        await let_the_other_action_run()

    async def play_playlist(playlist_id: int) -> None:
        started_with.append(list(playlist))
        await let_the_other_action_run()

    async def play_item(item: dict[str, int]) -> None:
        # Kodi replaces the playlist with the item
        playlist[:] = [item]
        await play_playlist(1)

    await setup_integration(hass, mock_config_entry)
    mock_kodi.clear_playlist.side_effect = clear_playlist
    mock_kodi.add_to_playlist.side_effect = add_to_playlist
    mock_kodi.add_album_to_playlist.side_effect = add_album_to_playlist
    mock_kodi.play_playlist.side_effect = play_playlist
    mock_kodi.play_item.side_effect = play_item
    mock_kodi.call_method.side_effect = lambda method, *, tvshowid, **params: (
        kodi_episodes((tvshowid * 10, 1))
    )

    await asyncio.gather(
        *(
            media_player_action(
                hass,
                "play_media",
                {"media_content_type": media_type, "media_content_id": media_id},
            )
            for media_type, media_id in media
        )
    )

    assert started_with == started


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("name_by_user", "name"),
    [
        pytest.param(None, "name", id="name"),
        pytest.param("Living room", "Living room", id="name_by_user"),
    ],
)
async def test_shuffle_without_a_player(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    name_by_user: str | None,
    name: str,
) -> None:
    """Test shuffle while Kodi plays nothing names the device."""
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING
    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    device_registry.async_update_device(device.id, name_by_user=name_by_user)
    # Kodi stopped after the last poll, so pykodi finds no player
    mock_kodi.set_shuffle.return_value = False

    with pytest.raises(ServiceValidationError) as exc_info:
        await media_player_action(hass, "shuffle_set", {"shuffle": True})

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_active_player"
    assert exc_info.value.translation_placeholders == {"name": name}
    mock_kodi.set_shuffle.assert_awaited_once_with(True)


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    "shuffle", [pytest.param(True, id="on"), pytest.param(False, id="off")]
)
async def test_shuffle_once_kodi_plays_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    shuffle: bool,
) -> None:
    """Test shuffle reaches Kodi that started playing after the last poll."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.IDLE
    mock_kodi.set_shuffle.return_value = True

    await media_player_action(hass, "shuffle_set", {"shuffle": shuffle})

    mock_kodi.set_shuffle.assert_awaited_once_with(shuffle)


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("position", "text"),
    [
        pytest.param("1e309", "inf", id="overflow_string"),
        pytest.param(math.inf, "inf", id="positive_infinity"),
        pytest.param(1e306, "1e+306", id="too_large_in_milliseconds"),
    ],
)
async def test_media_seek_to_an_invalid_position(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    position: str | float,
    text: str,
) -> None:
    """Test a seek to a position Kodi cannot take leaves Kodi alone."""
    await setup_integration(hass, mock_config_entry)
    mock_kodi.reset_mock()

    with pytest.raises(ServiceValidationError) as exc_info:
        await media_player_action(hass, "media_seek", {"seek_position": position})

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "invalid_seek_position"
    assert exc_info.value.translation_placeholders == {"position": text}
    assert mock_kodi.method_calls == []


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    "position",
    [
        pytest.param(0.0, id="zero"),
        pytest.param(10.5, id="fraction"),
        pytest.param(86401.25, id="over_a_day"),
        pytest.param(1e300, id="largest_in_milliseconds"),
    ],
)
async def test_media_seek_to_a_valid_position(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    position: float,
) -> None:
    """Test a seek passes a valid position to Kodi unchanged."""
    await setup_integration(hass, mock_config_entry)

    await media_player_action(hass, "media_seek", {"seek_position": position})

    mock_kodi.media_seek.assert_awaited_once_with(position)


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("name_by_user", "name"),
    [
        pytest.param(None, "name", id="name"),
        pytest.param("Living room", "Living room", id="name_by_user"),
    ],
)
async def test_media_seek_without_a_player(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    name_by_user: str | None,
    name: str,
) -> None:
    """Test a seek while Kodi plays nothing names the device."""
    await setup_integration(hass, mock_config_entry)
    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    device_registry.async_update_device(device.id, name_by_user=name_by_user)
    mock_kodi.media_seek.return_value = False

    with pytest.raises(ServiceValidationError) as exc_info:
        await media_player_action(hass, "media_seek", {"seek_position": 10})

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_active_player_seek"
    assert exc_info.value.translation_placeholders == {"name": name}
    mock_kodi.media_seek.assert_awaited_once_with(10)


def _artist(artist_id: int, name: str) -> dict[str, Any]:
    return {"artist": name, "artistid": artist_id, "label": name}


def _album(album_id: int, title: str, artist_id: int) -> dict[str, Any]:
    return {"albumid": album_id, "artistid": [artist_id], "label": title}


def _song(song_id: int, title: str, artist_id: int) -> dict[str, Any]:
    return {"artistid": [artist_id], "label": title, "songid": song_id}


LIBRARY = {
    "artists": [
        _artist(1, "MrX Lamp"),
        _artist(2, "Mr. Lamp"),
        _artist(3, "[Missing Tag]"),
        _artist(4, "The Lanterns"),
        _artist(6, "Blue Band"),
        _artist(5, "Blue  Band"),
    ],
    "albums": [
        _album(10, "Harbour Lights", 4),
        _album(11, "Night Drive", 4),
        _album(12, "Night Drive", 2),
        _album(13, "Unknown", 3),
        _album(15, "Quiet Harbour", 6),
        _album(14, "Quiet  Harbour", 5),
    ],
    "songs": [
        _song(20, "Night Drive", 4),
        _song(21, "Night Drive (Live)", 4),
        _song(22, "Morning Light", 2),
        _song(23, "Night Drive", 2),
        _song(24, "Lamp Post", 2),
        _song(28, "Lamp Light", 2),
        _song(25, "Lamp\u00a0Light", 2),
        _song(19, "Blue Moon", 6),
        _song(26, "Blue  Moon", 5),
        _song(27, "Radio X", 6),
        _song(31, "Maße", 6),
        _song(32, "Masse", 6),
        _song(33, "  ", 6),
        _song(34, "Twin", 6),
        _song(35, "Twin", 6),
        _song(36, "Sea Wind (Live)", 6),
        _song(37, "Sea Wind", 6),
        _song(38, "10 \u00b5m (Live)", 6),
        _song(39, "10 \u03bcm", 6),
    ],
}
EMPTY_LIBRARY: dict[str, list[dict[str, Any]]] = {
    "artists": [],
    "albums": [],
    "songs": [],
}


def set_library(mock_kodi: MagicMock, library: dict[str, list[dict[str, Any]]]) -> None:
    """Answer the library queries of the client like Kodi does."""

    def result(key: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        limits = {"limits": {"end": len(items), "start": 0, "total": len(items)}}
        return {key: items, **limits} if items else limits

    def by_artist(key: str, artist_id: int | None) -> dict[str, Any]:
        # Without properties Kodi only returns the ID and the label
        return result(
            key,
            [
                {field: value for field, value in item.items() if field != "artistid"}
                for item in library[key]
                if not artist_id or artist_id in item["artistid"]
            ],
        )

    mock_kodi.get_artists.side_effect = lambda properties=None: result(
        "artists", library["artists"]
    )
    mock_kodi.get_albums.side_effect = (
        lambda artist_id=None, album_id=None, properties=None: by_artist(
            "albums", artist_id
        )
    )
    mock_kodi.get_songs.side_effect = (
        lambda artist_id=None, album_id=None, properties=None: by_artist(
            "songs", artist_id
        )
    )


def playlist_writes(mock_kodi: MagicMock) -> list[Any]:
    """Return the calls of the client that add to the playlist."""
    return [
        client_call
        for client_call in mock_kodi.mock_calls
        if client_call[0].startswith("add_")
    ]


async def add_to_playlist(hass: HomeAssistant, **data: str) -> None:
    """Call the add_to_playlist action on the Kodi media player."""
    await hass.services.async_call(
        DOMAIN,
        "add_to_playlist",
        {ATTR_ENTITY_ID: ENTITY_ID, **data},
        blocking=True,
    )


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("data", "method", "item_id"),
    [
        pytest.param(
            {"media_type": "SONG", "media_id": "22"},
            "add_song_to_playlist",
            22,
            id="song_id",
        ),
        pytest.param(
            {"media_type": "SONG", "media_id": "22", "media_name": "Night Drive"},
            "add_song_to_playlist",
            22,
            id="song_id_before_name",
        ),
        pytest.param(
            {"media_type": "ALBUM", "media_id": "12"},
            "add_album_to_playlist",
            12,
            id="album_id",
        ),
        pytest.param(
            {"media_type": "ALBUM", "media_id": "12", "media_name": "Harbour Lights"},
            "add_album_to_playlist",
            12,
            id="album_id_before_name",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "night drive"},
            "add_song_to_playlist",
            20,
            id="first_best_song",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "Night Drive (Live)"},
            "add_song_to_playlist",
            21,
            id="song_name_with_parentheses",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "Lamp\u00a0Light"},
            "add_song_to_playlist",
            25,
            id="song_name_with_no_break_space",
        ),
        pytest.param(
            {
                "media_type": "SONG",
                "media_name": "Night Drive",
                "artist_name": "Mr. Lamp",
            },
            "add_song_to_playlist",
            23,
            id="song_of_artist_with_dot",
        ),
        pytest.param(
            {
                "media_type": "SONG",
                "media_name": "Night Drive",
                "artist_name": "Mr. Lamps",
            },
            "add_song_to_playlist",
            23,
            id="dot_in_word_search",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "morning  drive "},
            "add_song_to_playlist",
            20,
            id="partial_song_name",
        ),
        pytest.param(
            {
                "media_type": "ALBUM",
                "media_name": "Night Drive",
                "artist_name": "Mr. Lamp",
            },
            "add_album_to_playlist",
            12,
            id="album_of_artist",
        ),
        pytest.param(
            {"media_type": "ALBUM", "media_name": "harbour"},
            "add_album_to_playlist",
            10,
            id="partial_album_name",
        ),
        pytest.param(
            {
                "media_type": "ALBUM",
                "media_id": "11",
                "media_name": "ALL",
                "artist_name": "The Lanterns",
            },
            "add_album_to_playlist",
            11,
            id="album_id_before_all",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "blue  moon"},
            "add_song_to_playlist",
            26,
            id="exact_song_name_with_two_spaces",
        ),
        pytest.param(
            {"media_type": "ALBUM", "media_name": "Quiet  Harbour"},
            "add_album_to_playlist",
            14,
            id="exact_album_name_with_two_spaces",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "X"},
            "add_song_to_playlist",
            27,
            id="one_letter_word",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "masse"},
            "add_song_to_playlist",
            32,
            id="exact_name_keeps_letters",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "Maße"},
            "add_song_to_playlist",
            31,
            id="exact_name_with_sharp_s",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "10 \u00b5m"},
            "add_song_to_playlist",
            39,
            id="exact_name_with_the_case_rule_of_the_words",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "Twin"},
            "add_song_to_playlist",
            34,
            id="first_of_two_exact_names",
        ),
        pytest.param(
            {"media_type": "SONG", "media_name": "Sea Wind"},
            "add_song_to_playlist",
            37,
            id="exact_name_before_longer_title",
        ),
    ],
)
async def test_add_to_playlist(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    data: dict[str, str],
    method: str,
    item_id: int,
) -> None:
    """Test adding a song or an album to the playlist by ID or by name."""
    set_library(mock_kodi, LIBRARY)
    await setup_integration(hass, mock_config_entry)

    await add_to_playlist(hass, **data)

    assert playlist_writes(mock_kodi) == [getattr(call, method)(item_id)]


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("data", "album_ids"),
    [
        pytest.param({"artist_name": "The Lanterns"}, [10, 11], id="no_media_name"),
        pytest.param(
            {"media_name": "ALL", "artist_name": "the lanterns"}, [10, 11], id="all"
        ),
        pytest.param({"artist_name": "[Missing Tag]"}, [13], id="artist_with_brackets"),
        pytest.param(
            {"artist_name": "[Missing Tag] Records"},
            [13],
            id="brackets_in_word_search",
        ),
        pytest.param(
            {"artist_name": "Blue  Band"}, [14], id="exact_artist_with_two_spaces"
        ),
    ],
)
async def test_add_all_albums_to_playlist(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    data: dict[str, str],
    album_ids: list[int],
) -> None:
    """Test adding all albums of an artist to the playlist."""
    set_library(mock_kodi, LIBRARY)
    await setup_integration(hass, mock_config_entry)

    await add_to_playlist(hass, media_type="ALBUM", **data)

    assert playlist_writes(mock_kodi) == [
        call.add_album_to_playlist(album_id) for album_id in album_ids
    ]


@pytest.mark.usefixtures("mock_connection")
@pytest.mark.parametrize(
    ("library", "data", "translation_key", "placeholders"),
    [
        pytest.param(
            LIBRARY,
            {"media_type": "song", "media_id": "22"},
            "invalid_media_type",
            {"media_type": "song"},
            id="media_type",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "SONG", "media_id": "22a"},
            "invalid_media_id",
            {"media_id": "22a"},
            id="song_id",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "SONG", "media_id": ""},
            "invalid_media_id",
            {"media_id": ""},
            id="empty_song_id",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "ALBUM", "media_id": "twelve"},
            "invalid_media_id",
            {"media_id": "twelve"},
            id="album_id",
        ),
        pytest.param(
            LIBRARY, {"media_type": "SONG"}, "missing_media", None, id="no_song"
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "SONG", "media_name": ""},
            "missing_media",
            None,
            id="empty_song_name",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "ALBUM"},
            "missing_artist_name",
            None,
            id="all_albums_without_artist",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "ALBUM", "media_name": ""},
            "missing_media",
            None,
            id="empty_album_name_without_artist",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "ALBUM", "media_name": "", "artist_name": "The Lanterns"},
            "missing_media",
            None,
            id="empty_album_name",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "SONG", "media_name": "Thunder Road"},
            "song_not_found",
            {"media_name": "Thunder Road"},
            id="song",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "SONG", "media_name": "Driv"},
            "song_not_found",
            {"media_name": "Driv"},
            id="part_of_word",
        ),
        pytest.param(
            LIBRARY,
            {
                "media_type": "SONG",
                "media_name": "Morning Light",
                "artist_name": "The Lanterns",
            },
            "song_not_found",
            {"media_name": "Morning Light"},
            id="song_of_other_artist",
        ),
        pytest.param(
            EMPTY_LIBRARY,
            {"media_type": "SONG", "media_name": "Night Drive"},
            "song_not_found",
            {"media_name": "Night Drive"},
            id="song_in_empty_library",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "ALBUM", "media_name": "Thunder Road"},
            "album_not_found",
            {"media_name": "Thunder Road"},
            id="album",
        ),
        pytest.param(
            EMPTY_LIBRARY,
            {"media_type": "ALBUM", "media_name": "Night Drive"},
            "album_not_found",
            {"media_name": "Night Drive"},
            id="album_in_empty_library",
        ),
        pytest.param(
            LIBRARY,
            {
                "media_type": "SONG",
                "media_name": "Night Drive",
                "artist_name": "Mister",
            },
            "artist_not_found",
            {"artist_name": "Mister"},
            id="artist_of_song",
        ),
        pytest.param(
            LIBRARY,
            {
                "media_type": "ALBUM",
                "media_name": "Night Drive",
                "artist_name": "Mister",
            },
            "artist_not_found",
            {"artist_name": "Mister"},
            id="artist_of_album",
        ),
        pytest.param(
            EMPTY_LIBRARY,
            {"media_type": "ALBUM", "artist_name": "The Lanterns"},
            "artist_not_found",
            {"artist_name": "The Lanterns"},
            id="artist_in_empty_library",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "ALBUM", "media_name": "ALL", "artist_name": "MrX Lamp"},
            "no_albums",
            {"artist_name": "MrX Lamp"},
            id="artist_without_albums",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "album", "media_id": "10"},
            "invalid_media_type",
            {"media_type": "album"},
            id="lower_case_media_type",
        ),
        pytest.param(
            LIBRARY,
            {
                "media_type": "ALBUM",
                "media_id": "",
                "media_name": "ALL",
                "artist_name": "The Lanterns",
            },
            "invalid_media_id",
            {"media_id": ""},
            id="empty_album_id_before_all",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "ALBUM", "media_name": "all", "artist_name": "The Lanterns"},
            "album_not_found",
            {"media_name": "all"},
            id="lower_case_all",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "SONG", "media_name": "rive"},
            "song_not_found",
            {"media_name": "rive"},
            id="end_of_word",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "SONG", "media_name": "Ghost "},
            "song_not_found",
            {"media_name": "Ghost "},
            id="song_with_extra_space",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "SONG", "media_name": "Ghost  Road"},
            "song_not_found",
            {"media_name": "Ghost  Road"},
            id="extra_space_between_words",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "ALBUM", "media_name": " Ghost  "},
            "album_not_found",
            {"media_name": " Ghost  "},
            id="album_with_extra_spaces",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "ALBUM", "artist_name": "Ghost "},
            "artist_not_found",
            {"artist_name": "Ghost "},
            id="artist_with_extra_space",
        ),
        pytest.param(
            LIBRARY,
            {"media_type": "SONG", "media_name": "  "},
            "song_not_found",
            {"media_name": "  "},
            id="only_spaces",
        ),
    ],
)
async def test_add_to_playlist_invalid_input(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    library: dict[str, list[dict[str, Any]]],
    data: dict[str, str],
    translation_key: str,
    placeholders: dict[str, str] | None,
) -> None:
    """Test invalid input or media missing from the library adds nothing."""
    set_library(mock_kodi, library)
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as exc_info:
        await add_to_playlist(hass, **data)

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == placeholders
    assert playlist_writes(mock_kodi) == []


ADD_TO_PLAYLIST_KODI_CALLS = [
    pytest.param(
        {"media_type": "SONG", "media_name": "Night Drive", "artist_name": "Mr. Lamp"},
        "get_artists",
        id="find_artist",
    ),
    pytest.param(
        {"media_type": "SONG", "media_name": "Night Drive"},
        "get_songs",
        id="find_song",
    ),
    pytest.param(
        {"media_type": "ALBUM", "media_name": "Night Drive"},
        "get_albums",
        id="find_album",
    ),
    pytest.param(
        {"media_type": "SONG", "media_name": "Night Drive", "artist_name": "Mr. Lamp"},
        "get_songs",
        id="find_song_of_artist",
    ),
    pytest.param(
        {"media_type": "ALBUM", "media_name": "Night Drive", "artist_name": "Mr. Lamp"},
        "get_albums",
        id="find_album_of_artist",
    ),
    pytest.param(
        {"media_type": "ALBUM", "media_name": "ALL", "artist_name": "Mr. Lamp"},
        "get_albums",
        id="all_albums",
    ),
    pytest.param(
        {"media_type": "SONG", "media_id": "22"},
        "add_song_to_playlist",
        id="add_song",
    ),
    pytest.param(
        {"media_type": "ALBUM", "media_id": "12"},
        "add_album_to_playlist",
        id="add_album",
    ),
]


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        pytest.param(TransportError("No reply"), "communication_error", id="transport"),
        pytest.param(
            ProtocolError(-32602, "Invalid params.", {"error": {}}),
            "kodi_error",
            id="protocol",
        ),
    ],
)
@pytest.mark.parametrize(("data", "method"), ADD_TO_PLAYLIST_KODI_CALLS)
async def test_add_to_playlist_kodi_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    data: dict[str, str],
    method: str,
    error: Exception,
    translation_key: str,
) -> None:
    """Test kodi.add_to_playlist reports a failed Kodi request."""
    set_library(mock_kodi, LIBRARY)
    await setup_integration(hass, mock_config_entry)
    await make_kodi_idle(hass, mock_connection, mock_kodi, freezer)
    getattr(mock_kodi, method).side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await add_to_playlist(hass, **data)

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"name": "name"}
    assert exc_info.value.__cause__ is error


async def test_add_to_playlist_fails_between_albums(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test kodi.add_to_playlist reports a failed write after an added album."""
    set_library(mock_kodi, LIBRARY)
    await setup_integration(hass, mock_config_entry)
    await make_kodi_idle(hass, mock_connection, mock_kodi, freezer)
    error = ProtocolError(-32602, "Invalid params.", {"error": {}})
    mock_kodi.add_album_to_playlist.side_effect = [None, error]

    with pytest.raises(HomeAssistantError) as exc_info:
        await add_to_playlist(
            hass, media_type="ALBUM", media_name="ALL", artist_name="The Lanterns"
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "kodi_error"
    assert exc_info.value.translation_placeholders == {"name": "name"}
    assert exc_info.value.__cause__ is error
    assert playlist_writes(mock_kodi) == [
        call.add_album_to_playlist(10),
        call.add_album_to_playlist(11),
    ]


@pytest.mark.parametrize(("data", "method"), ADD_TO_PLAYLIST_KODI_CALLS)
async def test_add_to_playlist_while_kodi_is_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    data: dict[str, str],
    method: str,
) -> None:
    """Test kodi.add_to_playlist reports a failed request while Kodi is off."""
    set_library(mock_kodi, LIBRARY)
    await set_playing(hass, mock_kodi)
    await setup_integration(hass, mock_config_entry)
    await turn_off_by_poll(hass, mock_connection, mock_kodi, freezer)
    error = TransportError("Connection lost")
    getattr(mock_kodi, method).side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await add_to_playlist(hass, **data)

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "kodi_off"
    assert exc_info.value.translation_placeholders == {"name": "name"}
    assert exc_info.value.__cause__ is error


@pytest.mark.usefixtures("mock_connection")
async def test_browse_media_proxies_thumbnails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    hass_ws_client: WebSocketGenerator,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test browse thumbnails use the media player proxy without exposing Kodi URLs."""
    mock_kodi.thumbnail_url.side_effect = lambda thumbnail: (
        f"http://user:pass@1.1.1.1:8080/image/{thumbnail}" if thumbnail else None
    )
    mock_kodi.get_episodes.return_value = {
        "episodes": [
            {
                "episodeid": 42,
                "seasonid": 1,
                "tvshowid": 10,
                "label": "Pilot",
                "art": {"poster": "episode_42.jpg"},
            },
            {
                "episodeid": 43,
                "seasonid": 1,
                "tvshowid": 10,
                "label": "Episode 2",
                "art": {},
                "thumbnail": "",
            },
        ]
    }
    mock_kodi.get_season_details.return_value = {
        "seasondetails": {
            "label": "Season 1",
            "art": {"poster": "season_1.jpg"},
        }
    }
    mock_kodi.get_album_details.return_value = {
        "albumdetails": {
            "label": "Album 5",
            "art": {"poster": "album_5.jpg"},
        }
    }
    mock_kodi.get_songs.return_value = {
        "songs": [
            {
                "songid": 7,
                "albumid": 5,
                "label": "Opening Theme",
                "track": 1,
                "art": {},
                "thumbnail": "song_7.jpg",
            }
        ]
    }

    mock_kodi.call_method.side_effect = [
        {
            "episodedetails": {
                "label": "Pilot",
                "art": {"poster": "episode_42.jpg"},
                "thumbnail": "episode_42_thumb.jpg",
            }
        },
        {
            "songdetails": {
                "label": "Opening Theme",
                "art": {},
                "thumbnail": "song_7.jpg",
            }
        },
    ]

    await setup_integration(hass, mock_config_entry)
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": MediaType.SEASON,
            "media_content_id": "10/1",
        }
    )
    season_msg = await ws_client.receive_json()
    assert season_msg["type"] == TYPE_RESULT
    assert season_msg["success"]
    season_result = season_msg["result"]
    season_thumb = season_result["thumbnail"]
    assert season_thumb is not None
    assert season_thumb.startswith(
        f"/api/media_player_proxy/{ENTITY_ID}/browse_media/season/10/1?token="
    )
    assert "user:pass" not in season_thumb
    episodes_by_id = {
        child["media_content_id"]: child["thumbnail"]
        for child in season_result["children"]
    }
    assert set(episodes_by_id) == {"42", "43"}
    episode_thumb = episodes_by_id["42"]
    assert episode_thumb is not None
    assert episode_thumb.startswith(
        f"/api/media_player_proxy/{ENTITY_ID}/browse_media/episode/42?token="
    )
    assert "user:pass" not in episode_thumb
    assert episodes_by_id["43"] is None

    await ws_client.send_json(
        {
            "id": 2,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": MediaType.ALBUM,
            "media_content_id": "5",
        }
    )
    album_msg = await ws_client.receive_json()
    assert album_msg["type"] == TYPE_RESULT
    assert album_msg["success"]
    track_thumb = album_msg["result"]["children"][0]["thumbnail"]
    assert track_thumb is not None
    assert track_thumb.startswith(
        f"/api/media_player_proxy/{ENTITY_ID}/browse_media/track/7?token="
    )
    assert "user:pass" not in track_thumb

    aioclient_mock.get(
        "http://user:pass@1.1.1.1:8080/image/season_1.jpg",
        content=b"season-bytes",
        headers={"Content-Type": "image/jpeg"},
    )
    aioclient_mock.get(
        "http://user:pass@1.1.1.1:8080/image/episode_42.jpg",
        content=b"episode-bytes",
        headers={"Content-Type": "image/jpeg"},
    )
    aioclient_mock.get(
        "http://user:pass@1.1.1.1:8080/image/song_7.jpg",
        content=b"track-bytes",
        headers={"Content-Type": "image/jpeg"},
    )

    http_client = await hass_client_no_auth()
    season_resp = await http_client.get(season_thumb)
    assert season_resp.status == HTTPStatus.OK
    assert await season_resp.read() == b"season-bytes"

    episode_resp = await http_client.get(episode_thumb)
    assert episode_resp.status == HTTPStatus.OK
    assert await episode_resp.read() == b"episode-bytes"

    track_resp = await http_client.get(track_thumb)
    assert track_resp.status == HTTPStatus.OK
    assert await track_resp.read() == b"track-bytes"

    assert mock_kodi.call_method.await_count == 2
    mock_kodi.call_method.assert_has_awaits(
        [
            call(
                "VideoLibrary.GetEpisodeDetails",
                episodeid=42,
                properties=["thumbnail", "art"],
            ),
            call(
                "AudioLibrary.GetSongDetails",
                songid=7,
                properties=["thumbnail", "art"],
            ),
        ]
    )
