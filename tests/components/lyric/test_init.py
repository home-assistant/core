"""Tests for the Honeywell Lyric integration."""

from collections.abc import Generator
from datetime import timedelta
from http import HTTPStatus
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientConnectionError
from aiolyric.exceptions import LyricAuthenticationException
from aiolyric.objects.location import LyricLocation
from aiolyric.objects.priority import LyricRoom
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
    load_json_object_fixture,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN, HVACMode
from homeassistant.components.lyric.api import OAuth2SessionLyric
from homeassistant.components.lyric.const import DOMAIN, OAUTH2_TOKEN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import (
    LIVING_ROOM_JSON,
    build_mock_lyric,
    location_json,
    lyric_exception,
    thermostat_json,
    user_json,
)

GATEWAY_MAC_ID = "AABBCC000021"
GATEWAY_IDENTIFIER = (dr.CONNECTION_NETWORK_MAC, GATEWAY_MAC_ID)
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


@pytest.mark.parametrize(
    "token_expires_in",
    [
        pytest.param(0, id="token_expired"),
        pytest.param(3600, id="token_refused"),
    ],
)
@pytest.mark.parametrize(
    ("token_response", "expected_state", "expected_flow_sources"),
    [
        pytest.param(
            {"status": HTTPStatus.BAD_REQUEST},
            ConfigEntryState.SETUP_ERROR,
            [SOURCE_REAUTH],
            id="bad_request",
        ),
        pytest.param(
            {"status": HTTPStatus.UNAUTHORIZED},
            ConfigEntryState.SETUP_ERROR,
            [SOURCE_REAUTH],
            id="unauthorized",
        ),
        pytest.param(
            {"status": HTTPStatus.FORBIDDEN},
            ConfigEntryState.SETUP_ERROR,
            [SOURCE_REAUTH],
            id="forbidden",
        ),
        pytest.param(
            {"status": HTTPStatus.TOO_MANY_REQUESTS},
            ConfigEntryState.SETUP_RETRY,
            [],
            id="too_many_requests",
        ),
        pytest.param(
            {"status": HTTPStatus.INTERNAL_SERVER_ERROR},
            ConfigEntryState.SETUP_RETRY,
            [],
            id="server_error",
        ),
        pytest.param(
            {"exc": ClientConnectionError()},
            ConfigEntryState.SETUP_RETRY,
            [],
            id="no_connection",
        ),
    ],
)
@pytest.mark.usefixtures("setup_credentials")
async def test_setup_token_refresh_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lyric_thermostats: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    token_response: dict[str, Any],
    expected_state: ConfigEntryState,
    expected_flow_sources: list[str],
) -> None:
    """Only a refused token refresh should fail setup and start a reauth flow."""
    mock_lyric_thermostats.get_locations.side_effect = LyricAuthenticationException(
        {"request": {}, "response": {}, "status": 401}
    )
    aioclient_mock.post(OAUTH2_TOKEN, **token_response)

    await setup_integration(hass, mock_config_entry)

    assert aioclient_mock.call_count == 1
    assert mock_config_entry.state is expected_state
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == expected_flow_sources


@pytest.mark.parametrize(
    "token_expires_in",
    [
        pytest.param(60, id="token_expired"),
        pytest.param(3600, id="token_refused"),
    ],
)
@pytest.mark.parametrize(
    ("token_response", "expected_flow_sources"),
    [
        pytest.param(
            {"status": HTTPStatus.BAD_REQUEST}, [SOURCE_REAUTH], id="bad_request"
        ),
        pytest.param(
            {"status": HTTPStatus.UNAUTHORIZED}, [SOURCE_REAUTH], id="unauthorized"
        ),
        pytest.param({"status": HTTPStatus.FORBIDDEN}, [SOURCE_REAUTH], id="forbidden"),
        pytest.param(
            {"status": HTTPStatus.TOO_MANY_REQUESTS}, [], id="too_many_requests"
        ),
        pytest.param(
            {"status": HTTPStatus.INTERNAL_SERVER_ERROR}, [], id="server_error"
        ),
        pytest.param({"exc": ClientConnectionError()}, [], id="no_connection"),
    ],
)
@pytest.mark.usefixtures("setup_credentials")
async def test_update_token_refresh_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lyric_thermostats: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    token_response: dict[str, Any],
    expected_flow_sources: list[str],
) -> None:
    """Only a refused token refresh should start a reauth flow while running."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(LCC_ENTITY_ID).state == HVACMode.HEAT

    mock_lyric_thermostats.get_locations.side_effect = LyricAuthenticationException(
        {"request": {}, "response": {}, "status": 401}
    )
    aioclient_mock.post(OAUTH2_TOKEN, **token_response)
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert aioclient_mock.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(LCC_ENTITY_ID).state == STATE_UNAVAILABLE
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == expected_flow_sources


@pytest.mark.parametrize(
    "device_fixture",
    [
        pytest.param("leak_detector.json", id="leak_detector_without_mac"),
        pytest.param("security_gateway.json", id="security_gateway_with_mac"),
    ],
)
@pytest.mark.usefixtures("setup_credentials")
async def test_setup_skips_devices_that_are_not_thermostats(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    device_fixture: str,
) -> None:
    """Only the thermostat should be set up, whether or not the other device has a MAC address."""
    location = LyricLocation(
        MagicMock(),
        location_json(
            LOCATION_ID,
            [
                await async_load_json_object_fixture(hass, device_fixture, DOMAIN),
                await async_load_json_object_fixture(
                    hass, "thermostat_lcc.json", DOMAIN
                ),
            ],
        ),
    )

    with patch(
        "homeassistant.components.lyric.Lyric",
        return_value=build_mock_lyric([location]),
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Not adding entity" not in caplog.text

    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert [device.identifiers for device in devices] == [
        {(dr.CONNECTION_NETWORK_MAC, LCC_MAC_ID)}
    ]

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {entity.device_id for entity in entities} == {devices[0].id}
    assert hass.states.async_entity_ids(CLIMATE_DOMAIN) == [LCC_ENTITY_ID]


@pytest.fixture
async def old_gateway_pairing_sensor(
    hass: HomeAssistant,
    setup_credentials: None,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> er.RegistryEntry:
    """Set up Lyric with a security gateway left in the registries by an older version."""
    location = LyricLocation(
        MagicMock(),
        location_json(
            LOCATION_ID,
            [
                await async_load_json_object_fixture(hass, fixture, DOMAIN)
                for fixture in (
                    "leak_detector.json",
                    "security_gateway.json",
                    "thermostat_lcc.json",
                )
            ],
        ),
    )
    lyric = build_mock_lyric([location], {LCC_MAC_ID: {0: LyricRoom(LIVING_ROOM_JSON)}})

    mock_config_entry.add_to_hass(hass)
    gateway = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={GATEWAY_IDENTIFIER},
        connections={GATEWAY_IDENTIFIER},
        manufacturer="Honeywell",
        name="Security Thermostat",
    )
    pairing_sensor = entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        f"{GATEWAY_MAC_ID}_device_pairing_enabled",
        config_entry=mock_config_entry,
        device_id=gateway.id,
    )

    with patch("homeassistant.components.lyric.Lyric", return_value=lyric):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert await async_setup_component(hass, "config", {})
    return pairing_sensor


async def test_remove_old_security_gateway(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    old_gateway_pairing_sensor: er.RegistryEntry,
) -> None:
    """An old security gateway can be deleted along with its pairing sensor."""
    gateway = device_registry.async_get_device_by_identifier(
        GATEWAY_IDENTIFIER, mock_config_entry.entry_id
    )
    assert gateway is not None

    client = await hass_ws_client(hass)
    response = await client.remove_device(gateway.id)

    assert response["success"]
    assert device_registry.async_get(gateway.id) is None
    assert entity_registry.async_get(old_gateway_pairing_sensor.entity_id) is None


@pytest.mark.parametrize(
    "identifier",
    [
        pytest.param((dr.CONNECTION_NETWORK_MAC, LCC_MAC_ID), id="thermostat"),
        pytest.param(
            (
                f"{dr.CONNECTION_NETWORK_MAC}_room_accessory",
                f"{LCC_MAC_ID}_room0_accessory0",
            ),
            id="room_sensor",
        ),
    ],
)
@pytest.mark.usefixtures("old_gateway_pairing_sensor")
async def test_remove_device_refused(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    identifier: tuple[str, str],
) -> None:
    """Thermostats and their room sensors can't be deleted."""
    device = device_registry.async_get_device_by_identifier(
        identifier, mock_config_entry.entry_id
    )
    assert device is not None

    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)

    assert not response["success"]
    assert response["error"]["message"] == (
        "Failed to remove device entry, rejected by integration"
    )
    assert device_registry.async_get(device.id) is not None


@pytest.mark.usefixtures("old_gateway_pairing_sensor")
async def test_remove_device_refused_when_not_loaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Without Lyric data to check against, the security gateway can't be deleted."""
    gateway = device_registry.async_get_device_by_identifier(
        GATEWAY_IDENTIFIER, mock_config_entry.entry_id
    )
    assert gateway is not None
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)

    client = await hass_ws_client(hass)
    response = await client.remove_device(gateway.id)

    assert not response["success"]
    assert response["error"]["message"] == (
        "Failed to remove device entry, rejected by integration"
    )
    assert device_registry.async_get(gateway.id) is not None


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


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize(
    ("unique_id", "users", "expected_unique_id"),
    [
        pytest.param(
            DOMAIN,
            [user_json(1001, False), user_json(1002, True)],
            "1002",
            id="moves_to_account_id",
        ),
        pytest.param(DOMAIN, [user_json(1003, True)], DOMAIN, id="account_id_taken"),
        pytest.param(DOMAIN, [user_json(1001, False)], DOMAIN, id="no_current_user"),
        pytest.param("1001", [user_json(1002, True)], "1001", id="already_moved"),
    ],
)
async def test_unique_id_on_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    unique_id: str,
    users: list[dict[str, Any]],
    expected_unique_id: str,
) -> None:
    """Test an entry with the old shared unique ID moves to its account's ID."""
    lyric = build_mock_lyric(
        [LyricLocation(MagicMock(), location_json(LOCATION_ID, [], users))]
    )
    other_entry = MockConfigEntry(
        domain=DOMAIN, unique_id="1003", data=mock_config_entry.data
    )
    other_entry.add_to_hass(hass)
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=unique_id)

    with patch("homeassistant.components.lyric.Lyric", return_value=lyric):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.unique_id == expected_unique_id
    assert other_entry.unique_id == "1003"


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
