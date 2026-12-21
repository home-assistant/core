"""Tests for the Honeywell Lyric integration."""

from collections.abc import Generator
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from aiolyric.exceptions import LyricAuthenticationException
from aiolyric.objects.location import LyricLocation
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
)

from homeassistant.components.climate import HVACMode
from homeassistant.components.lyric.api import OAuth2SessionLyric
from homeassistant.components.lyric.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)

from . import setup_integration
from .conftest import build_mock_lyric, location_json, lyric_exception, thermostat_json

LCC_ENTITY_ID = "climate.hallway_thermostat"
LCC_MAC_ID = "AABBCC000011"
LOCATION_ID = 1


def _set_locations(lyric: MagicMock, locations: list[LyricLocation]) -> None:
    """Replace locations in place, matching aiolyric's get_locations behavior."""
    lyric.locations = locations
    lyric.locations_dict = {location.location_id: location for location in locations}


async def test_oauth_implementation_not_available(
    hass: HomeAssistant,
) -> None:
    """Test that unavailable OAuth implementation raises ConfigEntryNotReady."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "mock-access-token",
                "refresh_token": "mock-refresh-token",
                "expires_at": 9999999999,
                "token_type": "Bearer",
            },
        },
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("setup_credentials")
async def test_setup_retry_on_room_priority_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A non-400 error fetching room priority data should mark the entry as not ready."""
    location = LyricLocation(
        MagicMock(),
        location_json(1, [thermostat_json("AABBCC000001", "LCC-AABBCC000001")]),
    )
    lyric = build_mock_lyric([location])
    lyric.get_thermostat_rooms.side_effect = lyric_exception(500)

    mock_config_entry.add_to_hass(hass)
    with patch("homeassistant.components.lyric.Lyric", return_value=lyric):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("setup_credentials")
async def test_setup_retry_on_unexpected_bad_request_reason(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A 400 for a reason other than GetPriorityFailed should mark the entry as not ready."""
    location = LyricLocation(
        MagicMock(),
        location_json(1, [thermostat_json("AABBCC000001", "LCC-AABBCC000001")]),
    )
    lyric = build_mock_lyric([location])
    lyric.get_thermostat_rooms.side_effect = lyric_exception(400, code="SomeOtherError")

    mock_config_entry.add_to_hass(hass)
    with patch("homeassistant.components.lyric.Lyric", return_value=lyric):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("setup_credentials")
async def test_setup_error_starts_reauth_on_authentication_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Authentication errors should fail setup and start a reauth flow."""
    location = LyricLocation(
        MagicMock(),
        location_json(1, [thermostat_json("AABBCC000001", "LCC-AABBCC000001")]),
    )
    lyric = build_mock_lyric([location])
    lyric.get_thermostat_rooms.side_effect = LyricAuthenticationException(
        {"request": {}, "response": {}, "status": 401}
    )

    mock_config_entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.lyric.Lyric", return_value=lyric),
        patch.object(OAuth2SessionLyric, "force_refresh_token", new=AsyncMock()),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == SOURCE_REAUTH for flow in flows)


@pytest.mark.usefixtures("setup_credentials")
async def test_setup_retry_on_empty_locations(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An empty locations list on first refresh should mark the entry as not ready."""
    lyric = build_mock_lyric([])
    lyric.get_locations = AsyncMock(side_effect=lambda: _set_locations(lyric, []))

    mock_config_entry.add_to_hass(hass)
    with patch("homeassistant.components.lyric.Lyric", return_value=lyric):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.fixture
def climate_only() -> Generator[None]:
    """Only set up the climate platform."""
    with patch("homeassistant.components.lyric.PLATFORMS", [Platform.CLIMATE]):
        yield


@pytest.mark.usefixtures("setup_credentials", "climate_only")
@pytest.mark.parametrize(
    ("replacement_locations", "key_error_fragments"),
    [
        pytest.param(
            [],
            [f"KeyError: {LOCATION_ID}", f"KeyError: '{LCC_MAC_ID}'"],
            id="empty-list",
        ),
        pytest.param(
            [
                LyricLocation(
                    MagicMock(),
                    location_json(
                        2,
                        [load_json_object_fixture("thermostat_tcc.json", DOMAIN)],
                    ),
                )
            ],
            [f"KeyError: {LOCATION_ID}"],
            id="omitted-location",
        ),
        pytest.param(
            [
                LyricLocation(
                    MagicMock(),
                    location_json(
                        LOCATION_ID,
                        [load_json_object_fixture("thermostat_tcc.json", DOMAIN)],
                    ),
                )
            ],
            [f"KeyError: '{LCC_MAC_ID}'"],
            id="omitted-device",
        ),
    ],
)
async def test_entities_unavailable_and_recover_when_location_data_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lyric_thermostats: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    replacement_locations: list[LyricLocation],
    key_error_fragments: list[str],
) -> None:
    """Missing location data should make entities unavailable without KeyError, then recover."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(LCC_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.HEAT

    original_locations = list(mock_lyric_thermostats.locations)
    mock_lyric_thermostats.get_locations = AsyncMock(
        side_effect=lambda: _set_locations(
            mock_lyric_thermostats, replacement_locations
        )
    )

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(LCC_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    for fragment in key_error_fragments:
        assert fragment not in caplog.text

    mock_lyric_thermostats.get_locations = AsyncMock(
        side_effect=lambda: _set_locations(mock_lyric_thermostats, original_locations)
    )
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(LCC_ENTITY_ID).state == HVACMode.HEAT
