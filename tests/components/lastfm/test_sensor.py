"""Tests for the lastfm sensor."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pylast import LastFMNetwork, PyLastError, WSError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lastfm.const import (
    ATTR_ALBUM,
    ATTR_ARTIST,
    ATTR_LAST_PLAYED,
    ATTR_TIMESTAMP,
    ATTR_TITLE,
    CONF_API_SECRET,
    CONF_ENABLE_AUTHENTICATION,
    DOMAIN,
    SERVICE_SCROBBLE,
    STATE_NOT_SCROBBLING,
)
from homeassistant.const import ATTR_ENTITY_ID, CONF_API_KEY, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import (
    API_KEY,
    API_SECRET,
    SESSION_KEY,
    USER_SESSION_KEY,
    USERNAME_1,
    USERNAME_2,
    MockUser,
)
from .conftest import ComponentSetup

SENSOR_1 = "sensor.lastfm_testaccount1"
SENSOR_2 = "sensor.lastfm_testaccount2"
SCROBBLE_DATA = {ATTR_ARTIST: "Queen", ATTR_TITLE: "Bohemian Rhapsody"}


@pytest.mark.parametrize(
    ("fixture"),
    [
        ("not_found_user"),
        ("first_time_user"),
        ("default_user"),
        ("hidden_user"),
        ("recent_tracks_error_user"),
    ],
)
async def test_sensors(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    fixture: str,
    request: pytest.FixtureRequest,
) -> None:
    """Test sensors."""
    user = request.getfixturevalue(fixture)
    await setup_integration(config_entry, user)

    entity_id = "sensor.lastfm_testaccount1"

    state = hass.states.get(entity_id)

    assert state == snapshot


async def test_sensor_without_avatar(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    config_entry: MockConfigEntry,
    default_user: MockUser,
) -> None:
    """Test a user without an avatar has no entity picture."""
    with patch.object(default_user, "get_image", return_value=None):
        await setup_integration(config_entry, default_user)

    state = hass.states.get("sensor.lastfm_testaccount1")
    assert state.state == "artist - title"
    assert EntityStateAttribute.ENTITY_PICTURE not in state.attributes


async def test_sensor_hidden_listening_information(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    config_entry: MockConfigEntry,
    hidden_user: MockUser,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensor stays available when the user hides recent listening info."""
    await setup_integration(config_entry, hidden_user)

    state = hass.states.get("sensor.lastfm_testaccount1")
    assert state.state == STATE_NOT_SCROBBLING
    assert state.attributes[ATTR_LAST_PLAYED] is None
    warnings = caplog.text.count("has hidden their recent listening information")
    assert warnings > 0

    with patch("pylast.User", return_value=hidden_user) as mock_user:
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_user.assert_called()
    assert config_entry.runtime_data.last_update_success
    assert (
        caplog.text.count("has hidden their recent listening information") == warnings
    )


async def test_sensor_now_playing_with_hidden_listening_information(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    config_entry: MockConfigEntry,
    hidden_now_playing_user: MockUser,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test now playing stays available when the recent tracks request fails."""
    await setup_integration(config_entry, hidden_now_playing_user)

    state = hass.states.get("sensor.lastfm_testaccount1")
    assert state.state == "artist - title"
    assert state.attributes[ATTR_LAST_PLAYED] is None
    warning = (
        "Last.fm user testaccount1 has hidden their recent listening information "
        "(https://www.last.fm/settings/privacy)"
    )
    assert warning in caplog.messages

    with patch("pylast.User", return_value=hidden_now_playing_user) as mock_user:
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_user.assert_called()
    assert config_entry.runtime_data.last_update_success

    assert caplog.messages.count(warning) == 1


@pytest.mark.usefixtures("mock_session_key_generator")
async def test_reconfigure_unlocks_hidden_listening_information(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_integration: ComponentSetup,
    config_entry: MockConfigEntry,
    hidden_user: MockUser,
    default_user: MockUser,
) -> None:
    """Reload the existing sensor with authenticated access to private tracks."""
    await setup_integration(config_entry, hidden_user)
    entity_id = "sensor.lastfm_testaccount1"
    assert hass.states.get(entity_id).attributes[ATTR_LAST_PLAYED] is None
    original_entity = entity_registry.async_get(entity_id)

    with (
        patch("pylast.User", return_value=default_user),
        patch(
            "homeassistant.components.lastfm.coordinator.LastFMNetwork",
            wraps=LastFMNetwork,
        ) as network,
    ):
        result = await config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_API_KEY: API_KEY,
                CONF_API_SECRET: API_SECRET,
                CONF_ENABLE_AUTHENTICATION: True,
            },
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    network.assert_called_once_with(
        api_key=API_KEY, api_secret=API_SECRET, session_key=SESSION_KEY
    )
    assert hass.states.get(entity_id).attributes[ATTR_LAST_PLAYED] == "artist - title"
    entity = entity_registry.async_get(entity_id)
    assert entity.id == original_entity.id
    assert entity.device_id == original_entity.device_id
    assert hass.config_entries.async_entries(DOMAIN) == [config_entry]


@pytest.mark.parametrize(
    "error_kwarg",
    [
        pytest.param("thrown_error", id="user_info"),
        pytest.param("recent_tracks_error", id="recent_tracks"),
    ],
)
@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(
            WSError(
                LastFMNetwork(
                    api_key=API_KEY,
                    api_secret=API_SECRET,
                    session_key=SESSION_KEY,
                ),
                "8",
                "Operation failed",
            ),
            "8: Operation failed",
            id="api_error",
        ),
        pytest.param(
            PyLastError("Something strange"),
            "Something strange",
            id="library_error",
        ),
    ],
)
async def test_error_log_does_not_include_credentials(
    setup_integration: ComponentSetup,
    authenticated_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    error_kwarg: str,
    error: PyLastError,
    message: str,
) -> None:
    """Test API and library error logs exclude authenticated client credentials."""
    await setup_integration(
        authenticated_config_entry, MockUser(**{error_kwarg: error})
    )

    description = "play count" if error_kwarg == "thrown_error" else "recent tracks"
    assert f"Last.fm {description} for testaccount1 failed: {message}" in caplog.text
    assert API_KEY not in caplog.text
    assert API_SECRET not in caplog.text
    assert SESSION_KEY not in caplog.text


@pytest.fixture(name="scrobble")
def mock_scrobble() -> Generator[MagicMock]:
    """Patch the scrobble call of pylast, checking the call signature."""
    with patch.object(LastFMNetwork, "scrobble", autospec=True) as mock:
        yield mock


@pytest.mark.parametrize(
    ("entity_id", "session_key"),
    [(SENSOR_1, SESSION_KEY), (SENSOR_2, USER_SESSION_KEY)],
    ids=["main_user", "additional_user"],
)
async def test_scrobble_action(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    scrobble_config_entry: MockConfigEntry,
    default_user: MockUser,
    scrobble: MagicMock,
    freezer: FrozenDateTimeFactory,
    entity_id: str,
    session_key: str,
) -> None:
    """Test scrobbling with the credentials of the targeted user."""
    freezer.move_to("2026-11-19 12:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    await setup_integration(scrobble_config_entry, default_user)

    await hass.services.async_call(
        DOMAIN,
        SERVICE_SCROBBLE,
        {ATTR_ENTITY_ID: entity_id, **SCROBBLE_DATA, ATTR_ALBUM: "A Night"},
        blocking=True,
    )

    scrobble.assert_called_once()
    assert scrobble.call_args.args[0].session_key == session_key
    assert scrobble.call_args.kwargs == {
        "artist": "Queen",
        "title": "Bohemian Rhapsody",
        "timestamp": int(datetime(2026, 11, 19, 12, 0, tzinfo=UTC).timestamp()),
        "album": "A Night",
    }


@pytest.mark.parametrize(
    ("time_zone", "timestamp", "expected"),
    [
        ("UTC", None, datetime(2026, 11, 19, 12, 0, tzinfo=UTC)),
        (
            "Europe/Stockholm",
            "2026-11-18 12:00:00",
            datetime(2026, 11, 18, 11, 0, tzinfo=UTC),
        ),
    ],
    ids=["default_now", "naive_local_time"],
)
async def test_scrobble_action_timestamp(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    authenticated_config_entry: MockConfigEntry,
    default_user: MockUser,
    scrobble: MagicMock,
    freezer: FrozenDateTimeFactory,
    time_zone: str,
    timestamp: str | None,
    expected: datetime,
) -> None:
    """Test the timestamp default and its time zone handling."""
    freezer.move_to("2026-11-19 12:00:00+00:00")
    await hass.config.async_set_time_zone(time_zone)
    await setup_integration(authenticated_config_entry, default_user)

    data = {ATTR_ENTITY_ID: SENSOR_1, **SCROBBLE_DATA}
    if timestamp:
        data[ATTR_TIMESTAMP] = timestamp
    await hass.services.async_call(DOMAIN, SERVICE_SCROBBLE, data, blocking=True)

    assert scrobble.call_args.kwargs["timestamp"] == int(expected.timestamp())


@pytest.mark.parametrize(
    "timestamp",
    ["2026-11-19 13:00:00", "2026-11-04 11:00:00"],
    ids=["future", "too_old"],
)
async def test_scrobble_action_timestamp_out_of_range(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    authenticated_config_entry: MockConfigEntry,
    default_user: MockUser,
    scrobble: MagicMock,
    freezer: FrozenDateTimeFactory,
    timestamp: str,
) -> None:
    """Test timestamps in the future or older than 14 days are rejected."""
    freezer.move_to("2026-11-19 12:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    await setup_integration(authenticated_config_entry, default_user)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SCROBBLE,
            {ATTR_ENTITY_ID: SENSOR_1, **SCROBBLE_DATA, ATTR_TIMESTAMP: timestamp},
            blocking=True,
        )

    assert exc_info.value.translation_key == "timestamp_out_of_range"
    scrobble.assert_not_called()


@pytest.mark.parametrize(
    ("entry_fixture", "entity_id", "username"),
    [
        ("config_entry", SENSOR_1, USERNAME_1),
        ("authenticated_config_entry", SENSOR_2, USERNAME_2),
    ],
    ids=["main_user_not_authenticated", "additional_user_not_authorized"],
)
async def test_scrobble_action_user_not_authorized(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    default_user: MockUser,
    scrobble: MagicMock,
    request: pytest.FixtureRequest,
    entry_fixture: str,
    entity_id: str,
    username: str,
) -> None:
    """Test scrobbling for a user without a session key."""
    await setup_integration(request.getfixturevalue(entry_fixture), default_user)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SCROBBLE,
            {ATTR_ENTITY_ID: entity_id, **SCROBBLE_DATA},
            blocking=True,
        )

    assert exc_info.value.translation_key == "user_not_authorized"
    assert exc_info.value.translation_placeholders == {"username": username}
    scrobble.assert_not_called()


async def test_scrobble_action_error(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    authenticated_config_entry: MockConfigEntry,
    default_user: MockUser,
    scrobble: MagicMock,
) -> None:
    """Test a pylast error becomes a translated action error."""
    await setup_integration(authenticated_config_entry, default_user)
    error = PyLastError("network", "status", "Operation failed")
    scrobble.side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SCROBBLE,
            {ATTR_ENTITY_ID: SENSOR_1, **SCROBBLE_DATA},
            blocking=True,
        )

    assert exc_info.value.translation_key == "scrobble_failed"
    assert exc_info.value.__cause__ is error
