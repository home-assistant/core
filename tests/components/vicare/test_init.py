"""Test ViCare initialization and migration."""

from datetime import timedelta
from itertools import chain, repeat
from unittest.mock import Mock, call, patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from PyViCare.PyViCareUtils import (
    PyViCareDeviceCommunicationError,
    PyViCareInternalServerError,
    PyViCareInvalidConfigurationError,
    PyViCareInvalidCredentialsError,
    PyViCareInvalidDataError,
    PyViCareNotSupportedFeatureError,
    PyViCareRateLimitError,
)
import requests

from homeassistant.components.vicare.const import DEFAULT_CACHE_DURATION, DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from . import MODULE, setup_integration
from .conftest import Fixture, MockPyViCare

# From a real rate limit response: 2026-09-09T00:00:04.144Z.
QUOTA_RESET_MS = 1788912004144

SENSOR_ID = "sensor.model0_outside_temperature"

# 16-character zigbee IEEE address shared by the FHT fixtures.
ZIGBEE_IEEE = "#" * 16


@pytest.mark.usefixtures("mock_setup_entry")
async def test_migrate_entry_v1_1_to_v2_1(hass: HomeAssistant) -> None:
    """Test migration of config entry from v1.1 through to v2.1."""
    mock_token = {
        "access_token": "mock-access-token",
        "refresh_token": "mock-refresh-token",
        "expires_at": 9999999999.0,
        "token_type": "Bearer",
    }
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="ViCare",
        data={
            CONF_USERNAME: "foo@bar.com",
            CONF_PASSWORD: "1234",
            CONF_CLIENT_ID: "5678",
            "heating_type": "auto",
        },
        version=1,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)

    with patch(
        f"{MODULE}.obtain_token_via_basic_auth_pkce",
        return_value=mock_token,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.version == 2
    assert config_entry.minor_version == 1
    assert "heating_type" not in config_entry.data
    assert "username" not in config_entry.data
    assert "password" not in config_entry.data
    assert "client_id" not in config_entry.data
    assert config_entry.data["auth_implementation"] == DOMAIN
    assert config_entry.data["token"]["refresh_token"] == "mock-refresh-token"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_migrate_entry_v1_2_to_v2_1(hass: HomeAssistant) -> None:
    """Test migration of config entry from v1.2 to v2.1."""
    mock_token = {
        "access_token": "mock-access-token",
        "refresh_token": "mock-refresh-token",
        "expires_at": 9999999999.0,
        "token_type": "Bearer",
    }
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="ViCare",
        data={
            CONF_USERNAME: "foo@bar.com",
            CONF_PASSWORD: "1234",
            CONF_CLIENT_ID: "5678",
        },
        version=1,
        minor_version=2,
    )
    config_entry.add_to_hass(hass)

    with patch(
        f"{MODULE}.obtain_token_via_basic_auth_pkce",
        return_value=mock_token,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.version == 2
    assert config_entry.minor_version == 1
    assert "username" not in config_entry.data
    assert "password" not in config_entry.data
    assert "client_id" not in config_entry.data
    assert config_entry.data["auth_implementation"] == DOMAIN
    assert config_entry.data["token"]["refresh_token"] == "mock-refresh-token"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_migrate_entry_token_failure(hass: HomeAssistant) -> None:
    """Test migration completes even when token cannot be obtained."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="ViCare",
        data={
            CONF_USERNAME: "foo@bar.com",
            CONF_PASSWORD: "1234",
            CONF_CLIENT_ID: "5678",
        },
        version=1,
        minor_version=2,
    )
    config_entry.add_to_hass(hass)

    with patch(
        f"{MODULE}.obtain_token_via_basic_auth_pkce",
        return_value={},
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.version == 2
    assert config_entry.minor_version == 1
    assert "username" not in config_entry.data
    assert "password" not in config_entry.data
    assert "client_id" not in config_entry.data
    assert config_entry.data["auth_implementation"] == DOMAIN
    assert config_entry.data["token"] == {}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_migrate_entry_creates_repair_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test migration creates a repair issue linked to the entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="ViCare",
        data={
            CONF_USERNAME: "foo@bar.com",
            CONF_PASSWORD: "1234",
            CONF_CLIENT_ID: "5678",
        },
        version=1,
        minor_version=2,
    )
    config_entry.add_to_hass(hass)

    with patch(
        f"{MODULE}.obtain_token_via_basic_auth_pkce",
        return_value={
            "access_token": "a",
            "refresh_token": "r",
            "expires_at": 9999999999.0,
            "token_type": "Bearer",
        },
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, "update_redirect_uri")
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.config_entry_id == config_entry.entry_id

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, "update_redirect_uri") is None


@pytest.mark.usefixtures("mock_setup_entry")
async def test_migrate_entry_v1_3_stamp_bump(hass: HomeAssistant) -> None:
    """Test pre-merge v1.3 entries are promoted to v2.1 without re-running migration."""
    token = {
        "access_token": "a",
        "refresh_token": "r",
        "expires_at": 9999999999.0,
        "token_type": "Bearer",
    }
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="ViCare",
        data={"auth_implementation": DOMAIN, "token": token},
        version=1,
        minor_version=3,
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.version == 2
    assert config_entry.minor_version == 1
    assert config_entry.data["auth_implementation"] == DOMAIN
    assert config_entry.data["token"] == token


async def test_setup_entry_token_invalid(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup raises ConfigEntryAuthFailed on invalid token."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        side_effect=KeyError("token"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_entry_implementation_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup raises ConfigEntryAuthFailed when OAuth2 implementation is missing."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow.async_get_config_entry_implementation",
        side_effect=ValueError("Implementation not available"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_entry_token_refresh_transient(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup raises ConfigEntryNotReady on transient token refresh error."""
    mock_config_entry.add_to_hass(hass)

    request_info = Mock()
    request_info.real_url = "https://example.com"
    transient = OAuth2TokenRequestTransientError(
        domain=DOMAIN, request_info=request_info, status=503
    )
    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        side_effect=transient,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_entry_token_refresh_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup raises ConfigEntryAuthFailed when token refresh requires re-auth."""
    mock_config_entry.add_to_hass(hass)

    request_info = Mock()
    request_info.real_url = "https://example.com"
    reauth = OAuth2TokenRequestReauthError(
        domain=DOMAIN, request_info=request_info, status=401
    )
    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        side_effect=reauth,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_entry_transient_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup raises ConfigEntryNotReady on transient auth error."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        side_effect=ClientError("connection failed"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_coordinator_backs_off_until_the_quota_resets(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a rate limited refresh defers the next one to the reset time."""
    freezer.move_to("2026-09-08 20:00:04+00:00")
    fixtures: list[Fixture] = [Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]
    mock_vicare = MockPyViCare(fixtures)
    service = mock_vicare.devices[0].service

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
    ):
        await setup_integration(hass, mock_config_entry)

    service.fetch_all_features.side_effect = PyViCareRateLimitError(
        {
            "extendedPayload": {
                "name": "development portal",
                "requestCountLimit": 1450,
                "limitReset": QUOTA_RESET_MS,
            }
        }
    )
    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION * 2))
    async_fire_time_changed(hass, fire_all=True)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(SENSOR_ID).state == STATE_UNAVAILABLE
    calls = service.fetch_all_features.call_count

    # The quota resets four hours out, so nothing may go out at the ordinary
    # interval in between.
    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls

    freezer.tick(timedelta(hours=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count > calls


async def test_coordinator_backs_off_when_the_reset_has_passed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a reset time in the past still defers, instead of retrying at once."""
    freezer.move_to("2026-09-09 01:00:04+00:00")
    fixtures: list[Fixture] = [Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]
    mock_vicare = MockPyViCare(fixtures)
    service = mock_vicare.devices[0].service

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
    ):
        await setup_integration(hass, mock_config_entry)

    service.fetch_all_features.side_effect = PyViCareRateLimitError(
        {
            "extendedPayload": {
                "name": "development portal",
                "requestCountLimit": 1450,
                "limitReset": QUOTA_RESET_MS,
            }
        }
    )
    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION * 2))
    async_fire_time_changed(hass, fire_all=True)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(SENSOR_ID).state == STATE_UNAVAILABLE
    calls = service.fetch_all_features.call_count

    # A zero delay would reschedule at once and hammer a quota that is still
    # spent, so the wait stays at the ordinary interval.
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls

    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count > calls


async def test_setup_entry_invalid_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup raises ConfigEntryAuthFailed on PyViCare credentials error."""
    mock_config_entry.add_to_hass(hass)
    client = MockPyViCare([])
    client.initWithExternalOAuth.side_effect = PyViCareInvalidCredentialsError

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=client),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_entry_rate_limited(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup retries when the daily API quota is spent."""
    mock_config_entry.add_to_hass(hass)

    rate_limit_error = PyViCareRateLimitError(
        {
            "extendedPayload": {
                "name": "development portal",
                "requestCountLimit": 1450,
                "limitReset": 1757376004000,
            }
        }
    )
    client = MockPyViCare([])
    client.initWithExternalOAuth.side_effect = rate_limit_error

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=client),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    client.initWithExternalOAuth.assert_called_once()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    # SETUP_RETRY alone would also match an unrelated ConfigEntryNotReady.
    assert "rate limit" in mock_config_entry.reason
    assert str(rate_limit_error.limitResetDate) in mock_config_entry.reason


@pytest.mark.parametrize(
    "error",
    [
        # From a real response, 2026-10-09T17:05:26Z.
        PyViCareInternalServerError(
            {"statusCode": 502, "message": "Non-JSON 502 response", "viErrorId": "n/a"}
        ),
        PyViCareDeviceCommunicationError(
            {"extendedPayload": {"reason": "GATEWAY_OFFLINE"}}
        ),
        PyViCareInvalidDataError({"error": "no data"}),
        requests.ConnectionError,
    ],
)
async def test_setup_entry_transient_api_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    error: Exception | type[Exception],
) -> None:
    """Test setup retries on a ViCare API error that resolves on its own."""
    mock_config_entry.add_to_hass(hass)
    client = MockPyViCare([])
    client.initWithExternalOAuth.side_effect = error

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=client),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.reason == "Unable to reach the ViCare API"


async def test_setup_entry_invalid_configuration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup raises ConfigEntryAuthFailed on PyViCare config error."""
    mock_config_entry.add_to_hass(hass)
    client = MockPyViCare([])
    client.initWithExternalOAuth.side_effect = PyViCareInvalidConfigurationError

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=client),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


# Device migration test can be removed in 2025.4.0
async def test_device_and_entity_migration(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the device registry is updated correctly."""
    fixtures: list[Fixture] = [
        Fixture({"type:boiler"}, "vicare/Vitodens300W.json"),
        Fixture({"type:boiler"}, "vicare/dummy-device-no-serial.json"),
    ]
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
        patch(f"{MODULE}.PLATFORMS", [Platform.CLIMATE]),
    ):
        mock_config_entry.add_to_hass(hass)

        # device with serial data point
        device0 = device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={
                (DOMAIN, "gateway0"),
            },
            model="model0",
        )
        entry0 = entity_registry.async_get_or_create(
            domain=Platform.CLIMATE,
            platform=DOMAIN,
            config_entry=mock_config_entry,
            unique_id="gateway0-0",
            translation_key="heating",
            device_id=device0.id,
        )
        entry1 = entity_registry.async_get_or_create(
            domain=Platform.CLIMATE,
            platform=DOMAIN,
            config_entry=mock_config_entry,
            unique_id="gateway0_deviceSerialVitodens300W-heating-1",
            translation_key="heating",
            device_id=device0.id,
        )
        # device without serial data point
        device1 = device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={
                (DOMAIN, "gateway1"),
            },
            model="model1",
        )
        entry2 = entity_registry.async_get_or_create(
            domain=Platform.CLIMATE,
            platform=DOMAIN,
            config_entry=mock_config_entry,
            unique_id="gateway1-0",
            translation_key="heating",
            device_id=device1.id,
        )
        # device is not provided by api
        device2 = device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={
                (DOMAIN, "gateway2"),
            },
            model="model2",
        )
        entry3 = entity_registry.async_get_or_create(
            domain=Platform.CLIMATE,
            platform=DOMAIN,
            config_entry=mock_config_entry,
            unique_id="gateway2-0",
            translation_key="heating",
            device_id=device2.id,
        )

        await hass.config_entries.async_setup(mock_config_entry.entry_id)

        await hass.async_block_till_done()

    assert (
        entity_registry.async_get(entry0.entity_id).unique_id
        == "gateway0_deviceSerialVitodens300W-heating-0"
    )
    assert (
        entity_registry.async_get(entry1.entity_id).unique_id
        == "gateway0_deviceSerialVitodens300W-heating-1"
    )
    assert (
        entity_registry.async_get(entry2.entity_id).unique_id
        == "gateway1_deviceId1-heating-0"
    )
    assert entity_registry.async_get(entry3.entity_id).unique_id == "gateway2-0"


async def test_coordinator_recovers_after_transient_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A transient fetch failure flips sensors unavailable, recovery restores them."""
    fixtures: list[Fixture] = [Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]
    mock_vicare = MockPyViCare(fixtures)
    service = mock_vicare.devices[0].service

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        sensor_id = "sensor.model0_outside_temperature"
        state = hass.states.get(sensor_id)
        assert state is not None, f"{sensor_id} not found in states"
        assert state.state != STATE_UNAVAILABLE

        service.fetch_all_features.side_effect = PyViCareInternalServerError(
            {
                "statusCode": 500,
                "errorType": "INTERNAL_SERVER_ERROR",
                "message": "Internal Server Error",
                "viErrorId": "0",
            }
        )
        freezer.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, fire_all=True)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(sensor_id)
        assert state.state == STATE_UNAVAILABLE

        service.fetch_all_features.side_effect = None
        freezer.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, fire_all=True)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(sensor_id)
        assert state.state != STATE_UNAVAILABLE


async def test_coordinator_handles_invalid_data(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A malformed payload fails the refresh without an unexpected error."""
    fixtures: list[Fixture] = [Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]
    mock_vicare = MockPyViCare(fixtures)
    service = mock_vicare.devices[0].service

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        sensor_id = "sensor.model0_outside_temperature"
        service.fetch_all_features.side_effect = PyViCareInvalidDataError(
            {"error": "no data"}
        )
        caplog.clear()
        freezer.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, fire_all=True)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert hass.states.get(sensor_id).state == STATE_UNAVAILABLE
        assert "Unexpected error fetching" not in caplog.text


async def test_per_gateway_failure_isolation(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A transient failure on one gateway must not affect another gateway's sensors."""
    fixtures: list[Fixture] = [
        Fixture({"type:climateSensor"}, "vicare/RoomSensor1.json"),
        Fixture({"type:climateSensor"}, "vicare/RoomSensor2.json"),
    ]
    mock_vicare = MockPyViCare(fixtures)
    service0 = mock_vicare.devices[0].service

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    # The first room sensor is named "Office" in the ViCare app, the second
    # has no name there and falls back to its model.
    sensor_device0 = "sensor.office_temperature"
    sensor_device1 = "sensor.model1_temperature"

    assert hass.states.get(sensor_device0) is not None, f"{sensor_device0} not found"
    assert hass.states.get(sensor_device1) is not None, f"{sensor_device1} not found"
    assert hass.states.get(sensor_device0).state != STATE_UNAVAILABLE
    assert hass.states.get(sensor_device1).state != STATE_UNAVAILABLE

    service0.fetch_all_features.side_effect = PyViCareInternalServerError(
        {
            "statusCode": 500,
            "errorType": "INTERNAL_SERVER_ERROR",
            "message": "Internal Server Error",
            "viErrorId": "0",
        }
    )

    # Coordinator interval scales by gateway count (60 * 2 = 120s); tick past it.
    freezer.tick(timedelta(seconds=300))
    async_fire_time_changed(hass, fire_all=True)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(sensor_device0).state == STATE_UNAVAILABLE
    assert hass.states.get(sensor_device1).state != STATE_UNAVAILABLE


async def test_devices_on_same_gateway_share_coordinator(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Two devices behind one gateway share one coordinator and one fetch."""
    fixtures: list[Fixture] = [
        Fixture({"type:climateSensor"}, "vicare/RoomSensor1.json", gateway_id="gwA"),
        Fixture({"type:climateSensor"}, "vicare/RoomSensor2.json", gateway_id="gwA"),
    ]
    mock_vicare = MockPyViCare(fixtures)
    service0 = mock_vicare.devices[0].service

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        sensor_device0 = "sensor.office_temperature"
        sensor_device1 = "sensor.model1_temperature"
        assert hass.states.get(sensor_device0).state != STATE_UNAVAILABLE
        assert hass.states.get(sensor_device1).state != STATE_UNAVAILABLE

        # The gateway's single fetch failing takes every device on it offline.
        service0.fetch_all_features.side_effect = PyViCareInternalServerError(
            {
                "statusCode": 500,
                "errorType": "INTERNAL_SERVER_ERROR",
                "message": "Internal Server Error",
                "viErrorId": "0",
            }
        )
        # One gateway -> interval 60s; tick past it.
        freezer.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, fire_all=True)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert hass.states.get(sensor_device0).state == STATE_UNAVAILABLE
        assert hass.states.get(sensor_device1).state == STATE_UNAVAILABLE


async def test_coordinator_auth_failure_triggers_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An auth error during coordinator refresh starts a reauth flow."""
    fixtures: list[Fixture] = [Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]
    mock_vicare = MockPyViCare(fixtures)
    service = mock_vicare.devices[0].service

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert not [
            flow
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if flow["context"]["source"] == SOURCE_REAUTH
        ]

        service.fetch_all_features.side_effect = PyViCareInvalidCredentialsError(
            "invalid_grant"
        )
        freezer.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, fire_all=True)
        await hass.async_block_till_done(wait_background_tasks=True)

        reauth_flows = [
            flow
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if flow["context"]["source"] == SOURCE_REAUTH
        ]
        assert len(reauth_flows) == 1


async def test_device_via_device_links(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that a zigbee sub-device links to its gateway via via_device_id."""
    fixtures: list[Fixture] = [
        Fixture({"type:fhtMain"}, "vicare/FHTMain.json", gateway_id="gateway0"),
        Fixture(
            {"type:fhtChannel"},
            "vicare/FHTChannel.json",
            gateway_id="gateway0",
            device_id=f"zigbee-{ZIGBEE_IEEE}-2",
        ),
    ]
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
    ):
        await setup_integration(hass, mock_config_entry)

    gateway_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"gateway0_zigbee_{ZIGBEE_IEEE}"), mock_config_entry.entry_id
    )
    assert gateway_device is not None

    channel_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"gateway0_zigbee_{ZIGBEE_IEEE}_2"), mock_config_entry.entry_id
    )
    assert channel_device is not None
    assert channel_device.via_device_id == gateway_device.id


async def test_device_via_device_missing_gateway(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a zigbee channel without its gateway sets up and stays unlinked."""
    fixtures: list[Fixture] = [
        Fixture(
            {"type:fhtChannel"},
            "vicare/FHTChannel.json",
            gateway_id="gateway0",
            device_id=f"zigbee-{ZIGBEE_IEEE}-2",
        ),
    ]
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
    ):
        await setup_integration(hass, mock_config_entry)

    channel_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"gateway0_zigbee_{ZIGBEE_IEEE}_2"), mock_config_entry.entry_id
    )
    assert channel_device is not None
    assert channel_device.via_device_id is None


async def test_zigbee_device_without_serial_keeps_identifier(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a zigbee device whose serial cannot be read keeps its identifier."""
    fixtures: list[Fixture] = [
        Fixture(
            {"type:fhtMain"},
            "vicare/FHTMain.json",
            gateway_id="gateway0",
            device_id=f"zigbee-{ZIGBEE_IEEE}",
        ),
        Fixture(
            {"type:fhtChannel"},
            "vicare/FHTChannel.json",
            gateway_id="gateway0",
            device_id=f"zigbee-{ZIGBEE_IEEE}-2",
        ),
    ]
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
        patch(f"{MODULE}.get_device_serial", return_value=None),
    ):
        await setup_integration(hass, mock_config_entry)

    gateway_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"gateway0_zigbee_{ZIGBEE_IEEE}"), mock_config_entry.entry_id
    )
    assert gateway_device is not None

    channel_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"gateway0_zigbee_{ZIGBEE_IEEE}_2"), mock_config_entry.entry_id
    )
    assert channel_device is not None
    assert channel_device.via_device_id == gateway_device.id


async def test_setup_runs_pyvicare_init_and_fetches_once_per_gateway(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the via-gateway init, the cache duration and one fetch per gateway."""
    # Two devices behind gwA, one behind gwB: two gateways, three devices.
    fixtures: list[Fixture] = [
        Fixture({"type:climateSensor"}, "vicare/RoomSensor1.json", gateway_id="gwA"),
        Fixture({"type:climateSensor"}, "vicare/RoomSensor2.json", gateway_id="gwA"),
        Fixture({"type:climateSensor"}, "vicare/RoomSensor1.json", gateway_id="gwB"),
    ]
    client = MockPyViCare(fixtures)
    # viaGateway has to be set before init, the services are wired during init.
    setup_calls: list[str] = []
    client.loadViaGateway.side_effect = lambda _: setup_calls.append("gateway")
    client.initWithExternalOAuth.side_effect = lambda _: setup_calls.append("init")

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=client),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    # viaGateway mode enabled, cache duration scaled to the gateway count.
    client.loadViaGateway.assert_called_with(True)
    # Setup re-inits once to apply the gateway-based cache duration.
    assert setup_calls == ["gateway", "init", "gateway", "init"]
    assert call(DEFAULT_CACHE_DURATION * 2) in client.setCacheDuration.call_args_list

    # One refresh per gateway, and the two devices behind gwA share that one
    # service, so the second device is served without a fetch of its own.
    assert client.services["gwA"].fetch_all_features.call_count == 1
    assert client.services["gwB"].fetch_all_features.call_count == 1
    assert hass.states.get("sensor.office_temperature").state == "17.5"
    assert hass.states.get("sensor.model1_temperature").state == "16.9"


async def test_offline_gateway_does_not_stretch_the_cache(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An unreachable gateway is skipped, so it must not size the cache."""
    fixtures: list[Fixture] = [
        Fixture({"type:climateSensor"}, "vicare/RoomSensor1.json", gateway_id="gwA"),
        Fixture({"type:climateSensor"}, "vicare/RoomSensor2.json", gateway_id="gwB"),
        Fixture(
            {"type:climateSensor"},
            "vicare/RoomSensor1.json",
            gateway_id="gwC",
            online=False,
        ),
    ]
    client = MockPyViCare(fixtures)
    client.services[
        "gwC"
    ].fetch_all_features.side_effect = PyViCareDeviceCommunicationError(
        {"extendedPayload": {"reason": "GATEWAY_OFFLINE"}}
    )

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=client),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    # Two reachable gateways out of three, so the cache matches the coordinator
    # interval instead of being stretched to 3 x 60s.
    assert call(DEFAULT_CACHE_DURATION * 2) in client.setCacheDuration.call_args_list
    assert (
        call(DEFAULT_CACHE_DURATION * 3) not in client.setCacheDuration.call_args_list
    )
    # Probed once, not again after the cache adjustment.
    assert client.services["gwC"].fetch_all_features.call_count == 1


async def test_device_reported_offline_with_data_is_set_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A device reported offline is set up when its gateway delivers data."""
    fixtures: list[Fixture] = [
        Fixture({"type:climateSensor"}, "vicare/RoomSensor1.json", gateway_id="gwA"),
        Fixture(
            {"type:climateSensor"},
            "vicare/RoomSensor2.json",
            gateway_id="gwB",
            online=False,
        ),
    ]
    client = MockPyViCare(fixtures)

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=client),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.model1_temperature").state == "16.9"


async def test_setup_retries_until_a_device_is_online(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Setup retries while every device is offline and loads once one is back."""
    fixtures: list[Fixture] = [
        Fixture({"type:boiler"}, "vicare/Vitodens300W.json", online=False)
    ]
    client = MockPyViCare(fixtures)
    service = client.services["gateway0"]
    service.fetch_all_features.side_effect = PyViCareDeviceCommunicationError(
        {"extendedPayload": {"reason": "GATEWAY_OFFLINE"}}
    )

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=client),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert mock_config_entry.reason == "No ViCare device is online"

        client.devices[0].status = "Online"
        service.fetch_all_features.side_effect = service._fetch_all_features
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(SENSOR_ID).state != STATE_UNAVAILABLE


async def test_setup_loads_with_unpaid_package_gateway(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A gateway whose bulk fetch raises PACKAGE_NOT_PAID_FOR still loads."""
    fixtures: list[Fixture] = [
        Fixture({"type:climateSensor"}, "vicare/RoomSensor1.json")
    ]
    mock_vicare = MockPyViCare(fixtures)
    mock_vicare.devices[
        0
    ].service.fetch_all_features.side_effect = PyViCareNotSupportedFeatureError(
        "PACKAGE_NOT_PAID_FOR"
    )

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_coordinator_backs_off_on_gateway_offline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test coordinator sequential backoff (300s, 600s, 900s) on GATEWAY_OFFLINE errors."""
    fixtures: list[Fixture] = [Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]
    mock_vicare = MockPyViCare(fixtures)
    service = mock_vicare.devices[0].service

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
    ):
        await setup_integration(hass, mock_config_entry)

    assert hass.states.get(SENSOR_ID).state != STATE_UNAVAILABLE

    # 1st failure: GATEWAY_OFFLINE -> backoff 300s
    service.fetch_all_features.side_effect = PyViCareDeviceCommunicationError(
        {"extendedPayload": {"reason": "GATEWAY_OFFLINE"}}
    )
    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(SENSOR_ID).state == STATE_UNAVAILABLE
    calls = service.fetch_all_features.call_count

    # Ordinary interval (60s) does not trigger fetch before 300s deadline
    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls

    # Advance to 300s (remaining 240s) -> triggers fetch
    freezer.tick(timedelta(seconds=240))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls + 1

    # 2nd failure: backoff is 600s
    calls = service.fetch_all_features.call_count
    freezer.tick(timedelta(seconds=300))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls

    freezer.tick(timedelta(seconds=300))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls + 1

    # 3rd failure: backoff is 900s
    calls = service.fetch_all_features.call_count
    freezer.tick(timedelta(seconds=600))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls

    # Recovery: gateway is back online before 900s retry
    service.fetch_all_features.side_effect = None
    freezer.tick(timedelta(seconds=300))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls + 1
    assert hass.states.get(SENSOR_ID).state != STATE_UNAVAILABLE

    # Subsequent refresh happens at regular interval (60s)
    calls = service.fetch_all_features.call_count
    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls + 1
    assert hass.states.get(SENSOR_ID).state != STATE_UNAVAILABLE

    # A second offline episode restarts backoff at 300s
    service.fetch_all_features.side_effect = PyViCareDeviceCommunicationError(
        {"extendedPayload": {"reason": "GATEWAY_OFFLINE"}}
    )
    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(SENSOR_ID).state == STATE_UNAVAILABLE
    calls = service.fetch_all_features.call_count

    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls

    freezer.tick(timedelta(seconds=240))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert service.fetch_all_features.call_count == calls + 1


async def _setup_devices_with_children(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Set up devices with child devices and a gateway with an unsupported device."""
    assert await async_setup_component(hass, "config", {})
    fixtures: list[Fixture] = [
        Fixture({"type:virtual;smartRoomControl"}, "vicare/RoomControl.json"),
        Fixture({"type:boiler"}, "vicare/Vitodens300W.json"),
        Fixture({"type:boiler"}, "vicare/Vitodens300W.json", gateway_id="gwU"),
        Fixture({"type:heatpump"}, "vicare/Vitocal250A.json"),
        Fixture({"type:heatpump"}, "vicare/Vitocal262A.json"),
    ]
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
    ):
        await setup_integration(hass, config_entry)


async def test_remove_reported_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test a device ViCare still reports cannot be removed."""
    monkeypatch.setattr(f"{MODULE}.UNSUPPORTED_DEVICES", ["model2"])
    await _setup_devices_with_children(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "gateway0_deviceId0"), mock_config_entry.entry_id
    )
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert response["success"] is False


@pytest.mark.parametrize(
    "identifier",
    [
        "gateway0_deviceId0_room_0",
        "gateway1_deviceSerialVitodens300W_circuit_1",
        "gateway3_deviceSerialVitocal250A_compressor_0",
        "gateway3_deviceSerialVitocal250A_dhw",
        # has hot water but no heating circuit
        "gateway4_################_dhw",
    ],
)
async def test_remove_reported_child_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
    identifier: str,
) -> None:
    """Test a child device ViCare still reports cannot be removed."""
    monkeypatch.setattr(f"{MODULE}.UNSUPPORTED_DEVICES", ["model2"])
    await _setup_devices_with_children(hass, mock_config_entry)

    device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, identifier), mock_config_entry.entry_id
    )
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert response["success"] is False


@pytest.mark.parametrize(
    "identifier",
    [
        "gateway0_deviceId0_room_9",
        "gateway0_deviceId1",
        "gateway1_deviceSerialVitodens300W_circuit_9",
        "gateway3_deviceSerialVitocal250A_compressor_9",
        "gateway0_deviceId0_dhw",
        # the gateway only reports a device the integration does not support
        "gwU_deviceSerialVitodens300W",
    ],
)
async def test_remove_stale_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
    identifier: str,
) -> None:
    """Test a device or child device ViCare no longer reports can be removed."""
    monkeypatch.setattr(f"{MODULE}.UNSUPPORTED_DEVICES", ["model2"])
    await _setup_devices_with_children(hass, mock_config_entry)

    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, identifier)},
    )
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert response["success"] is True
    assert device_registry.async_get(device.id) is None


async def test_remove_device_behind_offline_gateway(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device ViCare reports but skipped as offline cannot be removed."""
    assert await async_setup_component(hass, "config", {})
    fixtures: list[Fixture] = [
        Fixture({"type:climateSensor"}, "vicare/RoomSensor1.json", gateway_id="gwA"),
        Fixture(
            {"type:climateSensor"},
            "vicare/RoomSensor2.json",
            gateway_id="gwB",
            online=False,
        ),
        # online, so set up without probing, while its sibling above is skipped
        Fixture({"type:climateSensor"}, "vicare/RoomSensor1.json", gateway_id="gwC"),
        Fixture(
            {"type:climateSensor"},
            "vicare/RoomSensor2.json",
            gateway_id="gwC",
            online=False,
        ),
    ]
    client = MockPyViCare(fixtures)
    client.services[
        "gwB"
    ].fetch_all_features.side_effect = PyViCareDeviceCommunicationError(
        {"extendedPayload": {"reason": "GATEWAY_OFFLINE"}}
    )
    # the probe for the offline device fails, later fetches succeed
    fetch_gwc = client.services["gwC"].fetch_all_features
    fetch_gwc.side_effect = chain(
        [
            PyViCareDeviceCommunicationError(
                {"extendedPayload": {"reason": "GATEWAY_OFFLINE"}}
            )
        ],
        repeat(fetch_gwc.side_effect(None)),
    )
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=client),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        await setup_integration(hass, mock_config_entry)
    assert len(mock_config_entry.runtime_data.devices) == 2

    client_ws = await hass_ws_client(hass)
    for identifier, removable in (
        ("gwB_deviceId1", False),
        ("gwC_deviceId3", False),
        ("gwD_deviceId4", True),
    ):
        device = device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, identifier)},
        )
        response = await client_ws.remove_device(device.id)
        assert response["success"] is removable


async def test_remove_device_api_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test only an API error on the device's own gateway rejects the removal."""
    assert await async_setup_component(hass, "config", {})
    fixtures: list[Fixture] = [
        Fixture({"type:boiler"}, "vicare/Vitodens300W.json", gateway_id="gwA"),
        Fixture({"type:boiler"}, "vicare/Vitodens300W.json", gateway_id="gwB"),
    ]
    client = MockPyViCare(fixtures)
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=client),
        patch(f"{MODULE}.PLATFORMS", [Platform.SENSOR]),
    ):
        await setup_integration(hass, mock_config_entry)

    error = PyViCareDeviceCommunicationError(
        {"extendedPayload": {"reason": "GATEWAY_OFFLINE"}}
    )
    client.services["gwB"].getProperty = Mock(side_effect=error)
    client_ws = await hass_ws_client(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "gwA_deviceSerialVitodens300W_circuit_9")},
    )
    response = await client_ws.remove_device(device.id)
    assert response["success"] is True

    client.services["gwA"].getProperty = Mock(side_effect=error)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "gwA_deviceSerialVitodens300W_circuit_8")},
    )
    response = await client_ws.remove_device(device.id)
    assert response["error"]["message"] == (
        "Failed to remove device entry, rejected by integration"
    )


async def test_remove_device_entry_not_loaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test no device can be removed while the entry is not loaded."""
    assert await async_setup_component(hass, "config", {})
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        side_effect=KeyError("token"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR

    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "gateway0_deviceId0")},
    )
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert response["error"]["message"] == (
        "Failed to remove device entry, rejected by integration"
    )
