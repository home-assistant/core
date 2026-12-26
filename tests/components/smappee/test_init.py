"""Tests for the Smappee component init module."""

from datetime import timedelta
from http import HTTPStatus
import re
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from requests import Response
from requests.exceptions import HTTPError, ReadTimeout
import requests_mock

from homeassistant.components.smappee.const import DOMAIN, TOKEN_URL
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_USER,
    SOURCE_ZEROCONF,
    ConfigEntryState,
)
from homeassistant.const import CONF_CLIENT_ID, CONF_CLIENT_SECRET
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    OAuth2TokenRequestConnectionError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)
from homeassistant.setup import async_setup_component

MOCK_TOKEN_RESPONSE = {
    "refresh_token": "mock-refresh-token",
    "access_token": "mock-access-token",
    "type": "Bearer",
    "expires_in": 60,
}


@pytest.fixture
async def cloud_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up the Smappee component and return a cloud entry with expired token."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {CONF_CLIENT_ID: "1234", CONF_CLIENT_SECRET: "5678"}},
    )
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="smappeeCloud",
        source=SOURCE_USER,
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "mock-access-token",
                "refresh_token": "mock-refresh-token",
                "expires_at": 0,
                "token_type": "Bearer",
            },
        },
    )
    config_entry.add_to_hass(hass)
    return config_entry


async def test_unload_config_entry(hass: HomeAssistant) -> None:
    """Test unload config entry flow."""
    with (
        patch("pysmappee.api.SmappeeLocalApi.logon", return_value={}),
        patch(
            "pysmappee.api.SmappeeLocalApi.load_advanced_config",
            return_value=[{"key": "mdnsHostName", "value": "Smappee1006000212"}],
        ),
        patch(
            "pysmappee.api.SmappeeLocalApi.load_command_control_config", return_value=[]
        ),
        patch(
            "pysmappee.api.SmappeeLocalApi.load_instantaneous",
            return_value=[{"key": "phase0ActivePower", "value": 0}],
        ),
    ):
        config_entry = MockConfigEntry(
            domain=DOMAIN,
            data={"host": "1.2.3.4"},
            unique_id="smappee1006000212",
            source=SOURCE_ZEROCONF,
        )
        config_entry.add_to_hass(hass)
        assert len(hass.config_entries.async_entries(DOMAIN)) == 1

        entry = hass.config_entries.async_entries(DOMAIN)[0]
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert not hass.data.get(DOMAIN)


async def test_oauth_implementation_not_available(hass: HomeAssistant) -> None:
    """Test that unavailable OAuth implementation raises ConfigEntryNotReady."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="smappeeCloud",
        source=SOURCE_USER,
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
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_token_refresh_auth_failure_on_setup(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a token refresh auth failure during setup starts a reauth flow."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], status=HTTPStatus.UNAUTHORIZED)

    with patch("pysmappee.Smappee.load_service_locations") as mock_load:
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()

    assert cloud_entry.state is ConfigEntryState.SETUP_ERROR
    mock_load.assert_not_called()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == cloud_entry.entry_id


async def test_token_refresh_server_error_on_setup(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a token refresh server error during setup retries setup."""
    aioclient_mock.post(
        TOKEN_URL["PRODUCTION"], status=HTTPStatus.INTERNAL_SERVER_ERROR
    )

    with patch("pysmappee.Smappee.load_service_locations") as mock_load:
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()

    assert cloud_entry.state is ConfigEntryState.SETUP_RETRY
    mock_load.assert_not_called()
    assert not hass.config_entries.flow.async_progress()


async def test_token_refresh_auth_failure_after_setup(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    requests_mock: requests_mock.Mocker,
) -> None:
    """Test a token refresh auth failure after an API 401 starts a reauth flow."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    with patch("pysmappee.Smappee.load_service_locations"):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()
    assert cloud_entry.state is ConfigEntryState.LOADED

    hass.config_entries.async_update_entry(
        cloud_entry,
        data={
            **cloud_entry.data,
            "token": {**cloud_entry.data["token"], "expires_at": 0},
        },
    )
    aioclient_mock.clear_requests()
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], status=HTTPStatus.UNAUTHORIZED)
    requests_mock.get(re.compile("servicelocation"), status_code=401)

    smappee_api = cloud_entry.runtime_data.smappee.smappee_api
    with pytest.raises(OAuth2TokenRequestReauthError):
        await hass.async_add_executor_job(smappee_api.get_service_locations)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == cloud_entry.entry_id


async def test_update_request_error_retries(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test entities update again on the next poll after a failed cloud update."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    service_location = MagicMock(
        service_location_id=1,
        service_location_name="Home",
        device_serial_number="1006000212",
        device_model="Smappee 1",
        firmware_version="1.0",
        local_polling=False,
        has_reactive_value=False,
        has_solar_production=False,
        has_voltage_values=False,
        is_present=True,
        total_power=100,
        alwayson=50,
        aggregated_values={"power_today": 1000},
        measurements={},
        sensors={},
        actuators={},
        appliances={},
    )
    smappee = MagicMock(local_polling=False, service_locations={1: service_location})
    with patch("homeassistant.components.smappee.Smappee", return_value=smappee):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()
    assert cloud_entry.state is ConfigEntryState.LOADED

    entity_id = "sensor.home_total_consumption_today"
    assert (state := hass.states.get(entity_id))
    assert state.state == "1000"

    mock_update = smappee.update_trends_and_appliance_states
    mock_update.reset_mock()
    mock_update.side_effect = ReadTimeout("read timed out")
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_update.assert_called_once_with()
    assert "Error while updating Smappee data" in caplog.text

    def _update() -> None:
        service_location.aggregated_values["power_today"] = 1100

    mock_update.reset_mock()
    mock_update.side_effect = _update
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_update.assert_called_once_with()
    assert (state := hass.states.get(entity_id))
    assert state.state == "1100"


@pytest.mark.parametrize(
    ("error", "expected_state"),
    [
        (ReadTimeout("read timed out"), ConfigEntryState.SETUP_RETRY),
        (
            ConnectionRefusedError("MQTT connection refused"),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            OAuth2TokenRequestConnectionError(domain=DOMAIN),
            ConfigEntryState.SETUP_RETRY,
        ),
        (TypeError("unexpected response"), ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_setup_error_closes_connections(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    error: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test an error during setup closes the MQTT connections."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    with (
        patch("pysmappee.Smappee.load_service_locations", side_effect=error),
        patch("pysmappee.Smappee.close") as mock_close,
    ):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()

    assert cloud_entry.state is expected_state
    mock_close.assert_called_once_with()


async def test_setup_rejected_token_starts_reauth(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a token rejected by the Smappee API starts a reauth flow."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    response = Response()
    response.status_code = HTTPStatus.UNAUTHORIZED
    with patch(
        "pysmappee.Smappee.load_service_locations",
        side_effect=HTTPError(response=response),
    ):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()

    assert cloud_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == cloud_entry.entry_id


async def test_platform_setup_error_closes_connections(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test an error while forwarding the platforms closes the MQTT connections."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    with (
        patch("pysmappee.Smappee.load_service_locations"),
        patch("pysmappee.Smappee.close") as mock_close,
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            side_effect=RuntimeError("platform error"),
        ),
    ):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()

    assert cloud_entry.state is ConfigEntryState.SETUP_ERROR
    mock_close.assert_called_once_with()


async def test_unload_closes_connections(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test unloading a cloud entry closes its MQTT connections."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    with patch("pysmappee.Smappee.load_service_locations"):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()
    assert cloud_entry.state is ConfigEntryState.LOADED

    with patch("pysmappee.Smappee.close") as mock_close:
        await hass.config_entries.async_unload(cloud_entry.entry_id)
        await hass.async_block_till_done()

    assert cloud_entry.state is ConfigEntryState.NOT_LOADED
    mock_close.assert_called_once_with()
