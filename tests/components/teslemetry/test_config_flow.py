"""Test the Teslemetry config flow."""

import asyncio
from collections.abc import Generator
from copy import deepcopy
from ipaddress import IPv4Network
import logging
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch
from urllib.parse import parse_qs, urlparse

from aiohttp import ClientConnectionError, ClientError
from bleak.backends.device import BLEDevice
from bleak.exc import BleakDeviceNotFoundError, BleakError
from bleak_retry_connector import (
    BleakConnectionError,
    BleakNotFoundError,
    BleakOutOfConnectionSlotsError,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.bluetooth import (
    FakeScanner,
    generate_advertisement_data,
    generate_ble_device,
    inject_advertisement,
    inject_advertisement_with_time_and_source_connectable,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator
from tesla_fleet_api.const import AuthorizedClientState
from tesla_fleet_api.exceptions import (
    KEY_REJECTED_FAULTS,
    BadGateway,
    BluetoothTimeout,
    BluetoothTransportError,
    EnergyGatewayUnreachable,
    InvalidResponse,
    InvalidToken,
    NotOnWhitelistFault,
    PrivateKeyError,
    SessionInfoAuthenticationFault,
    SubscriptionRequired,
    TeslaFleetError,
    WhitelistOperationAttemptingToAddExistingKey,
    WhitelistOperationCouldNotStartLocalEntityAuth,
    WhitelistOperationLocalEntityAuthFailedCancelled,
    WhitelistOperationLocalEntityAuthFailedTimedOutWaitingForTap,
    WhitelistOperationLocalEntityAuthFailedTimedOutWaitingForUIAck,
    WhitelistOperationLocalEntityAuthFailedUIDenied,
)
from tesla_fleet_api.tesla import VehicleRouter
from tesla_fleet_api.tesla.bluetooth import TeslaBluetooth
from tesla_fleet_api.tesla.powerwall import (
    PowerwallAuthenticationError,
    PowerwallConnectionError,
    PowerwallFaultError,
)
from tesla_fleet_api.teslemetry.energysite import AuthorizedClient, AuthorizedClients

from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.bluetooth import (
    BluetoothScanningMode,
    async_register_scanner,
)
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.teslemetry.const import (
    AUTHORIZE_URL,
    CLIENT_ID,
    CONF_LEGACY_GATEWAY,
    CONF_SITE_ID,
    CONF_VIN,
    DOMAIN,
    SUBENTRY_TYPE_ENERGY_SITE,
    SUBENTRY_TYPE_VEHICLE,
    TOKEN_URL,
    VEHICLE_KEY_FILE,
)
from homeassistant.components.teslemetry.coordinator import METADATA_INTERVAL
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_IGNORE,
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryData,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_HOST,
    CONF_PASSWORD,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.helpers import (
    config_entry_oauth2_flow,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.setup import async_setup_component

from . import mock_config_entry, setup_platform
from .const import (
    ADDRESS,
    CONFIG_V1,
    GATEWAY_DIN,
    METADATA,
    PRODUCTS,
    SITE_INFO,
    UNIQUE_ID,
    VIN,
)

REDIRECT = "https://example.com/auth/external/callback"


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_setup_entry")
async def test_oauth_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test we get the form."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.EXTERNAL_STEP

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )

    assert result["url"].startswith(AUTHORIZE_URL)
    parsed_url = urlparse(result["url"])
    parsed_query = parse_qs(parsed_url.query)
    assert parsed_query["response_type"][0] == "code"
    assert parsed_query["client_id"][0] == CLIENT_ID
    assert parsed_query["redirect_uri"][0] == REDIRECT
    assert parsed_query["state"][0] == state
    assert parsed_query["code_challenge"][0]

    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == 200
    assert resp.headers["content-type"] == "text/html; charset=utf-8"

    response = {
        "refresh_token": "test_refresh_token",
        "access_token": "test_access_token",
        "type": "Bearer",
        "expires_in": 60,
    }

    aioclient_mock.clear_requests()
    aioclient_mock.post(
        TOKEN_URL,
        json=response,
    )

    # Complete OAuth
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == UNIQUE_ID
    assert result["data"]["auth_implementation"] == "teslemetry"
    assert result["data"]["token"]["refresh_token"] == response["refresh_token"]
    assert result["data"]["token"]["access_token"] == response["access_token"]
    assert result["data"]["token"]["type"] == response["type"]
    assert result["data"]["token"]["expires_in"] == response["expires_in"]
    assert "expires_at" in result["result"].data["token"]


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test reauth flow."""

    mock_entry = await setup_platform(hass, [])

    result = await mock_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1

    # Progress from reauth_confirm to external OAuth step
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )
    client = await hass_client_no_auth()
    await client.get(f"/auth/external/callback?code=abcd&state={state}")

    aioclient_mock.post(
        TOKEN_URL,
        json={
            "refresh_token": "test_refresh_token",
            "access_token": "test_access_token",
            "type": "Bearer",
            "expires_in": 60,
        },
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


async def _complete_reauth(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> MagicMock:
    """Drive a reauth flow to completion and return the schedule_reload mock."""
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )
    client = await hass_client_no_auth()
    await client.get(f"/auth/external/callback?code=abcd&state={state}")

    aioclient_mock.post(
        TOKEN_URL,
        json={
            "refresh_token": "test_refresh_token",
            "access_token": "test_access_token",
            "type": "Bearer",
            "expires_in": 60,
        },
    )

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_schedule_reload"
    ) as mock_schedule_reload:
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    return mock_schedule_reload


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_loaded_schedules_reload(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A data-only reauth schedules the reload itself to apply the token."""
    mock_entry = await setup_platform(hass, [])
    assert mock_entry.state is ConfigEntryState.LOADED

    mock_schedule_reload = await _complete_reauth(
        hass, hass_client_no_auth, aioclient_mock, mock_entry
    )
    mock_schedule_reload.assert_called_once_with(mock_entry.entry_id)


@pytest.mark.usefixtures("current_request_with_host")
async def test_reauth_not_loaded_schedules_reload(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """An unloaded entry has no update listener, so the flow schedules the reload."""
    mock_entry = mock_config_entry()
    mock_entry.add_to_hass(hass)
    # A failed setup imports the client credential before it aborts, so mirror that
    # while leaving the entry unloaded (and therefore without an update listener).
    assert await async_setup_component(hass, "application_credentials", {})
    await async_import_client_credential(
        hass, DOMAIN, ClientCredential(CLIENT_ID, "", name="Teslemetry")
    )
    assert mock_entry.state is ConfigEntryState.NOT_LOADED

    mock_schedule_reload = await _complete_reauth(
        hass, hass_client_no_auth, aioclient_mock, mock_entry
    )
    mock_schedule_reload.assert_called_once_with(mock_entry.entry_id)


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_account_mismatch(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test Tesla Fleet reauthentication with different account."""
    # Create an entry with a different unique_id to test account mismatch
    old_entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id="baduid",
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "old_access_token",
                "refresh_token": "old_refresh_token",
                "expires_at": int(time.time()) + 3600,
            },
        },
    )
    old_entry.add_to_hass(hass)

    # Setup the integration properly to import client credentials
    await hass.config_entries.async_setup(old_entry.entry_id)
    await hass.async_block_till_done()

    result = await old_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )
    client = await hass_client_no_auth()
    await client.get(f"/auth/external/callback?code=abcd&state={state}")

    aioclient_mock.post(
        TOKEN_URL,
        json={
            "refresh_token": "mock-refresh-token",
            "access_token": "test_access_token",
            "type": "Bearer",
            "expires_in": 60,
        },
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_account_mismatch"


@pytest.mark.usefixtures("current_request_with_host")
async def test_duplicate_unique_id_abort(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test duplicate unique ID aborts flow."""
    # Create existing entry
    await setup_platform(hass, [])

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )

    client = await hass_client_no_auth()
    await client.get(f"/auth/external/callback?code=abcd&state={state}")

    aioclient_mock.post(
        TOKEN_URL,
        json={
            "refresh_token": "mock-refresh-token",
            "access_token": "mock-access-token",
            "type": "Bearer",
            "expires_in": 60,
        },
    )

    # Complete OAuth - should abort due to duplicate unique_id
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.parametrize(
    "exception",
    [
        InvalidToken,
        SubscriptionRequired,
        ClientConnectionError,
        TeslaFleetError("API error"),
    ],
)
async def test_oauth_error_handling(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    exception: Exception,
) -> None:
    """Test OAuth flow with various API errors."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )

    client = await hass_client_no_auth()
    await client.get(f"/auth/external/callback?code=abcd&state={state}")

    aioclient_mock.post(
        TOKEN_URL,
        json={
            "refresh_token": "test_refresh_token",
            "access_token": "test_access_token",
            "type": "Bearer",
            "expires_in": 60,
        },
    )

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        side_effect=exception,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "oauth_error"


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_token_response: dict[str, Any],
) -> None:
    """Test reconfigure flow."""
    mock_entry = await setup_platform(hass, [])
    client = await hass_client_no_auth()

    result = await mock_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.EXTERNAL_STEP

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )
    await client.get(f"/auth/external/callback?code=abcd&state={state}")

    new_token_response = mock_token_response | {
        "refresh_token": "new_refresh_token",
        "access_token": "new_access_token",
    }
    aioclient_mock.post(TOKEN_URL, json=new_token_response)

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Verify entry data was updated
    assert mock_entry.data["auth_implementation"] == DOMAIN
    assert mock_entry.data["token"]["refresh_token"] == "new_refresh_token"
    assert mock_entry.data["token"]["access_token"] == "new_access_token"
    assert mock_entry.data["token"]["type"] == "Bearer"
    assert mock_entry.data["token"]["expires_in"] == 60
    assert "expires_at" in mock_entry.data["token"]


@pytest.mark.usefixtures("current_request_with_host")
async def test_reconfigure_not_loaded_schedules_reload(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_token_response: dict[str, Any],
) -> None:
    """Reconfiguring an unloaded entry has no update listener, so the flow reloads."""
    mock_entry = mock_config_entry()
    mock_entry.add_to_hass(hass)
    # A failed setup imports the client credential before it aborts, so mirror that
    # while leaving the entry unloaded (and therefore without an update listener).
    assert await async_setup_component(hass, "application_credentials", {})
    await async_import_client_credential(
        hass, DOMAIN, ClientCredential(CLIENT_ID, "", name="Teslemetry")
    )
    assert mock_entry.state is ConfigEntryState.NOT_LOADED

    result = await mock_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.EXTERNAL_STEP

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )
    client = await hass_client_no_auth()
    await client.get(f"/auth/external/callback?code=abcd&state={state}")

    new_token_response = mock_token_response | {
        "refresh_token": "new_refresh_token",
        "access_token": "new_access_token",
    }
    aioclient_mock.post(TOKEN_URL, json=new_token_response)

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_schedule_reload"
    ) as mock_schedule_reload:
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_entry.data["token"]["refresh_token"] == "new_refresh_token"
    mock_schedule_reload.assert_called_once_with(mock_entry.entry_id)


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_account_mismatch(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_token_response: dict[str, Any],
) -> None:
    """Test reconfigure with different account."""
    # Create an entry with a different unique_id to test account mismatch
    old_entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id="baduid",
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "old_access_token",
                "refresh_token": "old_refresh_token",
                "expires_at": int(time.time()) + 3600,
            },
        },
    )
    old_entry.add_to_hass(hass)

    # Setup the integration properly to import client credentials
    await hass.config_entries.async_setup(old_entry.entry_id)
    await hass.async_block_till_done()

    client = await hass_client_no_auth()
    result = await old_entry.start_reconfigure_flow(hass)

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )
    await client.get(f"/auth/external/callback?code=abcd&state={state}")
    aioclient_mock.post(TOKEN_URL, json=mock_token_response)

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_account_mismatch"


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.parametrize(
    "exception",
    [
        InvalidToken,
        SubscriptionRequired,
        ClientConnectionError,
        TeslaFleetError("API error"),
    ],
)
async def test_reconfigure_oauth_error_handling(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_token_response: dict[str, Any],
    exception: Exception,
) -> None:
    """Test reconfigure flow with various API errors."""
    mock_entry = await setup_platform(hass, [])
    client = await hass_client_no_auth()

    result = await mock_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.EXTERNAL_STEP

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )
    await client.get(f"/auth/external/callback?code=abcd&state={state}")
    aioclient_mock.post(TOKEN_URL, json=mock_token_response)

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        side_effect=exception,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "oauth_error"


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_oauth_error_recovery(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_token_response: dict[str, Any],
) -> None:
    """Test reconfigure flow can recover from an OAuth error."""
    mock_entry = await setup_platform(hass, [])
    client = await hass_client_no_auth()

    # First attempt - simulate OAuth error
    result = await mock_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.EXTERNAL_STEP

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )
    await client.get(f"/auth/external/callback?code=abcd&state={state}")
    aioclient_mock.post(TOKEN_URL, json=mock_token_response)

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        side_effect=ClientConnectionError,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "oauth_error"

    # Second attempt - should succeed (recovery)
    result = await mock_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.EXTERNAL_STEP

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT,
        },
    )
    await client.get(f"/auth/external/callback?code=abcd&state={state}")

    aioclient_mock.clear_requests()
    new_token_response = mock_token_response | {
        "refresh_token": "new_refresh_token",
        "access_token": "new_access_token",
    }
    aioclient_mock.post(TOKEN_URL, json=new_token_response)

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Verify entry data was updated after recovery
    assert mock_entry.data["token"]["refresh_token"] == "new_refresh_token"
    assert mock_entry.data["token"]["access_token"] == "new_access_token"


async def test_migrate_error_from_future(
    hass: HomeAssistant, mock_metadata: AsyncMock
) -> None:
    """Test a future version isn't migrated."""

    mock_metadata.side_effect = TeslaFleetError

    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=1,
        unique_id="abc-123",
        data=CONFIG_V1,
    )

    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(mock_entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR


NEW_ADDRESS = "11:22:33:44:55:66"


def _entry_with_ble() -> MockConfigEntry:
    """Return a config entry whose vehicle subentry is already BLE-paired."""
    entry = mock_config_entry()
    return MockConfigEntry(
        domain=entry.domain,
        version=entry.version,
        minor_version=entry.minor_version,
        unique_id=entry.unique_id,
        data=dict(entry.data),
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_TYPE_VEHICLE,
                unique_id=VIN,
                title="Test",
                data={CONF_VIN: VIN, CONF_ADDRESS: ADDRESS},
            )
        ],
    )


def _discovered_info() -> MagicMock:
    """Return a fake discovered service info matching the test VIN."""
    info = MagicMock()
    info.name = TeslaBluetooth().get_name(VIN)
    info.address = ADDRESS
    info.device = generate_ble_device(ADDRESS, info.name)
    return info


def _mock_vehicle(*, on_whitelist: bool = True) -> AsyncMock:
    """Return a mock VehicleBluetooth for the pairing flow."""
    vehicle = AsyncMock()
    if on_whitelist:
        vehicle.handshakeVehicleSecurity = AsyncMock()
    else:
        vehicle.handshakeVehicleSecurity = AsyncMock(
            side_effect=[NotOnWhitelistFault(), None]
        )
    return vehicle


def _mock_ble_parent(vehicle: AsyncMock) -> MagicMock:
    """Return a mock shared TeslaBluetooth parent for the pairing flow."""
    parent = MagicMock()
    parent.get_name.return_value = TeslaBluetooth().get_name(VIN)
    parent.vehicles.createBluetooth.return_value = vehicle
    return parent


def _link_calls(vehicle: AsyncMock) -> list[str]:
    """Return the vehicle calls that open, use or close the BLE link, in order."""
    return [
        name
        for name, _, _ in vehicle.mock_calls
        if name in {"connect", "handshakeVehicleSecurity", "pair", "disconnect"}
    ]


async def _setup_account_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up an account entry with no vehicle subentry."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _setup_paired_entry(
    hass: HomeAssistant, platforms: list[Platform] | None = None
) -> MockConfigEntry:
    """Set up an entry whose only account vehicle is already BLE-paired."""
    entry = _entry_with_ble()
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=None,
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", platforms or []),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        ble_vehicle = AsyncMock()
        # set_device is sync; an AsyncMock child would leak an un-awaited coroutine.
        ble_vehicle.set_device = MagicMock()
        ble_vehicle.listen_vehicle_lock_state = MagicMock()
        ble_vehicle.listen_charge_port = MagicMock()
        ble_vehicle.listen_closure_statuses = MagicMock()
        ble_vehicle.listen_gear = MagicMock()
        ble_vehicle.listen_tonneau = MagicMock()
        ble_vehicle.listen_tonneau_percent_open = MagicMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = ble_vehicle
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _start_pairing_at_scan(
    hass: HomeAssistant, entry: MockConfigEntry
) -> SubentryFlowResult:
    """Open the add flow and advance past VIN selection to the scan step."""
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
        context={"source": "user"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_VIN: VIN}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "scan"
    return result


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_pairing_already_whitelisted(hass: HomeAssistant) -> None:
    """The add flow creates the subentry when the key is already whitelisted."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle(on_whitelist=True)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert len(subentries) == 1
    # The subentry is created atomically with its credentials, never identity-only.
    assert subentries[0].unique_id == VIN
    assert subentries[0].data == {CONF_VIN: VIN, CONF_ADDRESS: ADDRESS}
    vehicle.connect.assert_awaited_once()
    vehicle.disconnect.assert_awaited_once()


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_pairing_duplicate_vin_aborts(hass: HomeAssistant) -> None:
    """A second flow racing on the same VIN aborts with already_configured."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle(on_whitelist=True)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        # Simulate a concurrent flow that paired the same VIN first.
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data={CONF_VIN: VIN, CONF_ADDRESS: ADDRESS},
                subentry_type=SUBENTRY_TYPE_VEHICLE,
                title="Test",
                unique_id=VIN,
            ),
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    # The pre-existing subentry from the winning flow is left untouched.
    assert len(entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)) == 1


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_pairing_requires_key_approval(hass: HomeAssistant) -> None:
    """Pairing walks through instructions and key install when not whitelisted."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle(on_whitelist=False)
    release = asyncio.Event()

    async def _pair() -> None:
        await release.wait()

    vehicle.pair = AsyncMock(side_effect=_pair)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "instructions"
        # The link is not held while the form waits on the user.
        assert _link_calls(vehicle) == [
            "connect",
            "handshakeVehicleSecurity",
            "disconnect",
        ]

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["progress_action"] == "pair"

        release.set()
        await hass.async_block_till_done()
        result = await hass.config_entries.subentries.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert len(subentries) == 1
    assert subentries[0].data == {CONF_VIN: VIN, CONF_ADDRESS: ADDRESS}
    # pair() and the follow-up handshake each reconnect on demand and disconnect after.
    assert _link_calls(vehicle) == [
        "connect",
        "handshakeVehicleSecurity",
        "disconnect",
        "pair",
        "disconnect",
        "handshakeVehicleSecurity",
        "disconnect",
    ]


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_handshake_fails_after_pairing(hass: HomeAssistant) -> None:
    """A handshake failure after the key was added says so; retrying finishes without re-pairing."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle()
    vehicle.handshakeVehicleSecurity = AsyncMock(
        side_effect=[NotOnWhitelistFault(), SessionInfoAuthenticationFault(), None]
    )
    release = asyncio.Event()

    async def _pair() -> None:
        await release.wait()

    vehicle.pair = AsyncMock(side_effect=_pair)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "instructions"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS

        release.set()
        await hass.async_block_till_done()
        result = await hass.config_entries.subentries.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "scan"
        assert result["errors"] == {"base": "key_unverified"}
        assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)) == 1
    vehicle.pair.assert_awaited_once()


def _connect_failure(*chain: BaseException) -> BluetoothTransportError:
    """Return the connect error tesla_fleet_api raises, caused by the given chain."""
    error = BluetoothTransportError()
    outer: BaseException = error
    for cause in chain:
        outer.__cause__ = cause
        outer = cause
    return error


async def _connect_fails_then_pairs(
    hass: HomeAssistant, error: BaseException, expected: str
) -> None:
    """Fail the first Bluetooth connect, check the error, then pair on retry."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle()
    vehicle.connect = AsyncMock(side_effect=[error, None])

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "scan"
        assert result["errors"] == {"base": expected}
        # A failed pairing never creates a subentry.
        assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
        vehicle.disconnect.assert_awaited_once()

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert len(subentries) == 1
    assert subentries[0].data == {CONF_VIN: VIN, CONF_ADDRESS: ADDRESS}


@pytest.mark.parametrize(
    ("error", "rssi", "expected"),
    [
        pytest.param(
            _connect_failure(
                BleakOutOfConnectionSlotsError("no slot"), BleakError("no slot")
            ),
            -60,
            "no_connection_slot",
            id="out_of_slots",
        ),
        pytest.param(
            _connect_failure(BleakNotFoundError("timeout"), TimeoutError()),
            -62,
            "vehicle_unreachable",
            id="timeout_strong_signal",
        ),
        pytest.param(
            _connect_failure(BleakNotFoundError("timeout"), TimeoutError()),
            -71,
            "vehicle_unreachable",
            id="timeout_weak_signal",
        ),
        pytest.param(
            _connect_failure(
                BleakNotFoundError("missing"), BleakDeviceNotFoundError(ADDRESS)
            ),
            -60,
            "device_not_found",
            id="device_vanished",
        ),
        pytest.param(
            _connect_failure(BleakConnectionError("failed")),
            -60,
            "cannot_connect",
            id="other_connection_error",
        ),
        pytest.param(BleakError("nope"), -60, "cannot_connect", id="unwrapped_error"),
    ],
)
@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_scan_connect_fails(
    hass: HomeAssistant,
    error: BleakError | BluetoothTransportError,
    rssi: int,
    expected: str,
) -> None:
    """The scan step explains why the Bluetooth connect failed, then pairs on retry."""
    inject_advertisement(
        hass,
        generate_ble_device(ADDRESS, TeslaBluetooth().get_name(VIN)),
        generate_advertisement_data(rssi=rssi),
    )
    await _connect_fails_then_pairs(hass, error, expected)


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            _connect_failure(
                BleakOutOfConnectionSlotsError("no slot"), BleakError("no slot")
            ),
            id="out_of_slots",
        ),
        pytest.param(
            _connect_failure(BleakNotFoundError("timeout"), TimeoutError()),
            id="timeout",
        ),
    ],
)
@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_scan_connect_fails_vehicle_gone(
    hass: HomeAssistant, error: BluetoothTransportError
) -> None:
    """A vehicle no longer advertising when the connect fails is reported not found."""
    await _connect_fails_then_pairs(hass, error, "device_not_found")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (BluetoothTimeout, "timeout"),
        (BluetoothTransportError, "cannot_connect"),
        (WhitelistOperationLocalEntityAuthFailedTimedOutWaitingForTap, "tap_timeout"),
        (
            WhitelistOperationLocalEntityAuthFailedTimedOutWaitingForUIAck,
            "confirm_timeout",
        ),
        (WhitelistOperationLocalEntityAuthFailedUIDenied, "pair_denied"),
        (WhitelistOperationLocalEntityAuthFailedCancelled, "pair_denied"),
        (WhitelistOperationCouldNotStartLocalEntityAuth, "auth_not_started"),
        (TeslaFleetError, "pair_failed"),
    ],
    ids=[
        "timeout",
        "transport",
        "tap_timeout",
        "ui_ack_timeout",
        "denied",
        "cancelled",
        "auth_not_started",
        "rejected",
    ],
)
@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_authorize_failure(
    hass: HomeAssistant, error: type[TeslaFleetError], expected: str
) -> None:
    """Each pairing failure surfaces its own error, not a blanket timeout."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle(on_whitelist=False)
    release = asyncio.Event()

    async def _pair() -> None:
        await release.wait()
        raise error

    vehicle.pair = AsyncMock(side_effect=_pair)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "instructions"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS

        release.set()
        await hass.async_block_till_done()
        result = await hass.config_entries.subentries.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instructions"
    assert result["errors"] == {"base": expected}
    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    # pair() is a single bounded op; it is never re-sent, and its link is dropped
    # before the form is re-shown.
    assert _link_calls(vehicle) == [
        "connect",
        "handshakeVehicleSecurity",
        "disconnect",
        "pair",
        "disconnect",
    ]

    release.clear()
    vehicle.pair = AsyncMock(side_effect=release.wait)
    with patch.object(hass.config_entries, "async_schedule_reload"):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS

        release.set()
        await hass.async_block_till_done()
        result = await hass.config_entries.subentries.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_authorize_unexpected_error_disconnects(
    hass: HomeAssistant,
) -> None:
    """An exception outside the handled set still disconnects before propagating."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle(on_whitelist=False)
    vehicle.pair = AsyncMock(side_effect=ValueError("boom"))

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "instructions"

        with pytest.raises(ValueError, match="boom"):
            await hass.config_entries.subentries.async_configure(result["flow_id"], {})

    assert _link_calls(vehicle) == [
        "connect",
        "handshakeVehicleSecurity",
        "disconnect",
        "pair",
        "disconnect",
    ]
    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_authorize_existing_key_finishes(hass: HomeAssistant) -> None:
    """Approving the key after a timeout, then retrying, completes the pairing."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle(on_whitelist=False)
    releases = [asyncio.Event(), asyncio.Event()]
    attempts = iter(
        zip(
            releases,
            [BluetoothTimeout(), WhitelistOperationAttemptingToAddExistingKey()],
            strict=True,
        )
    )

    async def _pair() -> None:
        release, error = next(attempts)
        await release.wait()
        raise error

    vehicle.pair = AsyncMock(side_effect=_pair)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "instructions"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS

        releases[0].set()
        await hass.async_block_till_done()
        result = await hass.config_entries.subentries.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "timeout"}

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS

        releases[1].set()
        await hass.async_block_till_done()
        result = await hass.config_entries.subentries.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert len(subentries) == 1
    assert subentries[0].data == {CONF_VIN: VIN, CONF_ADDRESS: ADDRESS}
    # The retry runs on a new link: the failed attempt disconnected first.
    assert _link_calls(vehicle) == [
        "connect",
        "handshakeVehicleSecurity",
        "disconnect",
        "pair",
        "disconnect",
        "pair",
        "disconnect",
        "handshakeVehicleSecurity",
        "disconnect",
    ]


@pytest.mark.parametrize(
    "handshake_error",
    [
        pytest.param(TeslaFleetError(), id="tesla_fleet_error"),
        pytest.param(BleakError("boom"), id="bleak_error"),
        pytest.param(TimeoutError(), id="timeout_error"),
    ],
)
@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_handshake_error_recovers(
    hass: HomeAssistant, handshake_error: Exception
) -> None:
    """A handshake failure re-shows the scan form; retrying then pairs."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle()
    vehicle.handshakeVehicleSecurity = AsyncMock(side_effect=[handshake_error, None])
    vehicle.disconnect = AsyncMock(side_effect=BleakError("boom"))

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "scan"
        assert result["errors"] == {"base": "cannot_connect"}
        assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert len(subentries) == 1
    assert subentries[0].data == {CONF_VIN: VIN, CONF_ADDRESS: ADDRESS}
    # The retry connects afresh after the failed attempt disconnected; the disconnect
    # error is swallowed.
    assert _link_calls(vehicle) == [
        "connect",
        "handshakeVehicleSecurity",
        "disconnect",
        "connect",
        "handshakeVehicleSecurity",
        "disconnect",
    ]


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_pairing_abandoned(hass: HomeAssistant) -> None:
    """Abandoning the flow mid-pairing cancels the pair task and disconnects."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle(on_whitelist=False)
    cancelled = asyncio.Event()

    async def _pair() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    vehicle.pair = AsyncMock(side_effect=_pair)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS

        hass.config_entries.subentries.async_abort(result["flow_id"])
        await hass.async_block_till_done()

    assert cancelled.is_set()
    # The cancelled pair task owns the disconnect, so async_remove must not add a second one.
    assert _link_calls(vehicle) == [
        "connect",
        "handshakeVehicleSecurity",
        "disconnect",
        "pair",
        "disconnect",
    ]
    # An abandoned pairing never creates a subentry.
    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_abandoned_during_connect_disconnects(
    hass: HomeAssistant,
) -> None:
    """Closing the dialog while connect is in flight still drops the link it opens."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle(on_whitelist=False)
    connecting = asyncio.Event()
    release = asyncio.Event()

    async def _connect() -> None:
        connecting.set()
        await release.wait()

    vehicle.connect = AsyncMock(side_effect=_connect)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        flow_id = result["flow_id"]
        configure = hass.async_create_task(
            hass.config_entries.subentries.async_configure(flow_id, {})
        )
        await connecting.wait()

        hass.config_entries.subentries.async_abort(flow_id)
        release.set()
        with pytest.raises(UnknownFlow):
            await configure
        await hass.async_block_till_done()

    # The abort's disconnect ran before connect finished, so the step itself must
    # close the link that connect then opened.
    assert _link_calls(vehicle) == [
        "connect",
        "disconnect",
        "handshakeVehicleSecurity",
        "disconnect",
    ]
    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_scan_device_not_found(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """The scan step re-shows the form with an error when no device is found."""
    entry = await _setup_account_entry(hass)
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.teslemetry")

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_request_active_scan",
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(_mock_vehicle()),
        ),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "scan"
    assert result["errors"] == {"base": "device_not_found"}
    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert "No connectable advertisement matched Bluetooth name Sdcdcb1a343110fba" in (
        caplog.text
    )

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(_mock_vehicle()),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "key_error",
    [
        pytest.param(OSError("disk gone"), id="os_error"),
        pytest.param(ValueError("bad key"), id="value_error"),
        # PrivateKeyError is the wrapped existing-key-file shape the scan step must recover from too.
        pytest.param(
            PrivateKeyError("malformed", "Not a valid PEM private key"),
            id="private_key_error",
        ),
    ],
)
@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_scan_key_load_recovers(
    hass: HomeAssistant, key_error: Exception
) -> None:
    """A Bluetooth key-load failure re-shows the scan form; a loadable key then pairs."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle(on_whitelist=True)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            side_effect=[key_error, _mock_ble_parent(vehicle)],
        ) as mock_ble_parent,
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "scan"
        assert result["errors"] == {"base": "key_load_failed"}
        # The error names the key file so the user knows what to fix.
        assert result["description_placeholders"] == {
            "vin": VIN,
            "key_file": hass.config.path(VEHICLE_KEY_FILE),
        }
        assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert len(subentries) == 1
    assert subentries[0].data == {CONF_VIN: VIN, CONF_ADDRESS: ADDRESS}
    # Both attempts ran the key load; only the second one loaded a usable key.
    assert mock_ble_parent.call_count == 2
    vehicle.connect.assert_awaited_once()


def _inject_vehicle_advertisement(hass: HomeAssistant) -> None:
    """Inject an advertisement carrying the test vehicle's BLE name."""
    name = TeslaBluetooth().get_name(VIN)
    inject_advertisement(
        hass,
        generate_ble_device(ADDRESS, name),
        generate_advertisement_data(local_name=name),
    )


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_scan_waits_for_advertisement_after_active_scan(
    hass: HomeAssistant,
) -> None:
    """A vehicle found by the active scan is connected only once it is heard again."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle()
    parent = _mock_ble_parent(vehicle)
    fresh_device = generate_ble_device(ADDRESS)
    events: list[str] = []
    auto_scanner = FakeScanner(
        "AA:BB:CC:00:00:02",
        "hci1",
        connectable=True,
        requested_mode=BluetoothScanningMode.AUTO,
        current_mode=BluetoothScanningMode.ACTIVE,
    )
    unregister_scanner = async_register_scanner(hass, auto_scanner)

    def _advertise(
        source: str, connectable: bool, device: BLEDevice | None = None
    ) -> None:
        inject_advertisement_with_time_and_source_connectable(
            hass,
            device or generate_ble_device(ADDRESS),
            generate_advertisement_data(),
            time.monotonic(),
            source,
            connectable,
        )

    def _advertise_before_window_ends() -> None:
        events.append("proxy advertisement before the active window ends")
        _advertise("AA:BB:CC:00:00:03", True)
        hass.loop.call_soon(_advertise_non_connectable_after_window_ends)

    def _advertise_non_connectable_after_window_ends() -> None:
        events.append("non-connectable advertisement after the active window ends")
        auto_scanner.set_current_mode(BluetoothScanningMode.PASSIVE)
        _advertise("AA:BB:CC:00:00:01", False)
        hass.loop.call_soon(_advertise_after_window_ends)

    def _advertise_after_window_ends() -> None:
        events.append("advertisement after the active window ends")
        _advertise(auto_scanner.source, True, fresh_device)

    async def _active_scan(hass: HomeAssistant) -> None:
        events.append("active scan")
        # The name is only in the scan response, so the vehicle first appears during the active scan.
        _inject_vehicle_advertisement(hass)
        hass.loop.call_soon(_advertise_before_window_ends)

    async def _connect() -> None:
        events.append("connect")

    vehicle.connect = AsyncMock(side_effect=_connect)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_request_active_scan",
            AsyncMock(side_effect=_active_scan),
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=parent,
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    unregister_scanner()
    # Connecting before the active window ends races a local adapter dropping the vehicle.
    assert events == [
        "active scan",
        "proxy advertisement before the active window ends",
        "non-connectable advertisement after the active window ends",
        "advertisement after the active window ends",
        "connect",
    ]
    # The pre-scan handle may be stale, so the connection uses the advertisement heard afterwards.
    parent.vehicles.createBluetooth.assert_called_once_with(VIN, device=fresh_device)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert len(subentries) == 1
    assert subentries[0].data == {CONF_VIN: VIN, CONF_ADDRESS: ADDRESS}


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_scan_connects_when_not_heard_after_active_scan(
    hass: HomeAssistant,
) -> None:
    """The flow still connects when the vehicle is not heard again after the active scan."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle()

    async def _active_scan(hass: HomeAssistant) -> None:
        _inject_vehicle_advertisement(hass)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.BLE_ADVERTISEMENT_TIMEOUT",
            0,
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_request_active_scan",
            AsyncMock(side_effect=_active_scan),
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    vehicle.connect.assert_awaited_once()


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_scan_known_vehicle_skips_active_scan(
    hass: HomeAssistant,
) -> None:
    """A vehicle whose name is already known is connected without an active scan."""
    entry = await _setup_account_entry(hass)
    vehicle = _mock_vehicle()
    _inject_vehicle_advertisement(hass)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_request_active_scan",
        ) as mock_active_scan,
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_pairing_at_scan(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    mock_active_scan.assert_not_called()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert len(subentries) == 1
    assert subentries[0].data == {CONF_VIN: VIN, CONF_ADDRESS: ADDRESS}
    vehicle.connect.assert_awaited_once()


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_add_flow_keeps_device_on_parent(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """The add flow pairs an account vehicle without moving its device off the parent entry."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # No Bluetooth subentry exists until the user adds one.
    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    existing_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VIN), entry.entry_id
    )
    assert existing_device is not None
    # The device and its entities start on the parent entry, owned by no subentry.
    assert existing_device.config_subentry_id is None
    vehicle_entities = er.async_entries_for_device(
        entity_registry, existing_device.id, include_disabled_entities=True
    )
    assert vehicle_entities
    assert all(entity.config_subentry_id is None for entity in vehicle_entities)

    vehicle = _mock_vehicle(on_whitelist=True)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
        context={"source": "user"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    schema = result["data_schema"].schema
    assert next(iter(schema)) == CONF_VIN
    assert schema[CONF_VIN].container == {VIN: "Test"}

    # async_schedule_reload is left unpatched so the real reload runs here with the
    # committed BLE address; keep the setup-time Bluetooth mocks active so it neither
    # writes the vehicle key file nor opens a real connection.
    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = MagicMock()

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_VIN: VIN}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "scan"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        # The subentry commits after the flow step returns; its change listener
        # then schedules the reload, which runs to completion here.
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY

    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert len(subentries) == 1
    subentry = subentries[0]
    assert subentry.unique_id == VIN
    assert subentry.data == {CONF_VIN: VIN, CONF_ADDRESS: ADDRESS}

    # The real reload picked up the stored address: the reloaded vehicle now
    # routes over Bluetooth instead of staying cloud-only.
    assert isinstance(entry.runtime_data.vehicles[0].api, VehicleRouter)

    # The pairing reuses the vehicle's existing device, never a duplicate.
    bound_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VIN), entry.entry_id
    )
    assert bound_device is not None
    # The same device ID is kept and it stays on the parent entry, not the
    # subentry, so removing the pairing never deletes the cloud vehicle.
    assert bound_device.id == existing_device.id
    assert bound_device.config_subentry_id is None

    # The vehicle entities keep their unique IDs and stay on the parent entry;
    # pairing only adds the vehicle's Bluetooth entities.
    bound_entities = er.async_entries_for_device(
        entity_registry, bound_device.id, include_disabled_entities=True
    )
    assert {entity.unique_id for entity in bound_entities} == {
        entity.unique_id for entity in vehicle_entities
    } | {f"{VIN}-bluetooth", f"{VIN}-bluetooth_session"}
    assert all(entity.config_subentry_id is None for entity in bound_entities)


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_add_flow_no_available_vehicles(hass: HomeAssistant) -> None:
    """The add flow aborts when every account vehicle is already added."""
    entry = await _setup_paired_entry(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "all_vehicles_added"


@pytest.mark.usefixtures("enable_bluetooth", "mock_energy_only")
async def test_subentry_add_flow_account_has_no_vehicles(hass: HomeAssistant) -> None:
    """The add flow aborts when the account has no vehicles to add."""
    entry = await _setup_account_entry(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_vehicles"


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_add_flow_hides_unsupported_vehicles(
    hass: HomeAssistant, mock_products: AsyncMock, mock_metadata: AsyncMock
) -> None:
    """Only vehicles that report no command protocol support are left out."""
    products = deepcopy(PRODUCTS)
    metadata = deepcopy(METADATA)
    vehicle_product = products["response"][0]
    vehicle_metadata = metadata["vehicles"][VIN]
    products["response"] = products["response"][1:]
    metadata["vehicles"] = {}
    for vin, name, proxy in (
        ("LRW3F7EK4NC700001", "Supported", True),
        ("LRW3F7EK4NC700002", "Unsupported", False),
        ("LRW3F7EK4NC700003", "Unknown", None),
    ):
        products["response"].append(
            {**vehicle_product, "vin": vin, "display_name": name}
        )
        metadata["vehicles"][vin] = {**vehicle_metadata, "proxy": proxy}
    mock_products.return_value = products
    mock_metadata.return_value = metadata
    entry = await _setup_account_entry(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["data_schema"].schema[CONF_VIN].container == {
        "LRW3F7EK4NC700001": "Supported",
        "LRW3F7EK4NC700003": "Unknown",
    }


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_add_flow_keeps_vehicle_without_metadata(
    hass: HomeAssistant, mock_metadata: AsyncMock, freezer: FrozenDateTimeFactory
) -> None:
    """A vehicle missing from refreshed metadata is offered as unknown support."""
    entry = await _setup_account_entry(hass)
    metadata = deepcopy(METADATA)
    del metadata["vehicles"][VIN]
    mock_metadata.return_value = metadata

    # The flow can open after the metadata refresh but before its reload runs.
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
            context={"source": "user"},
        )

    mock_reload.assert_called_once_with(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["data_schema"].schema[CONF_VIN].container == {VIN: "Test"}


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_add_flow_only_unsupported_vehicles(
    hass: HomeAssistant, mock_metadata: AsyncMock
) -> None:
    """The add flow aborts when no account vehicle supports the command protocol."""
    metadata = deepcopy(METADATA)
    metadata["vehicles"][VIN]["proxy"] = False
    mock_metadata.return_value = metadata
    entry = await _setup_account_entry(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_supported_vehicles"


async def test_subentry_add_flow_no_bluetooth(hass: HomeAssistant) -> None:
    """The add flow aborts immediately when no Bluetooth integration is set up."""
    entry = await _setup_account_entry(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "bluetooth_not_available"


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_add_flow_entry_not_loaded(hass: HomeAssistant) -> None:
    """The add flow aborts when the parent entry is not loaded."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    assert entry.state is ConfigEntryState.NOT_LOADED

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_reconfigure_updates_address(hass: HomeAssistant) -> None:
    """Reconfigure re-scans and re-pairs an already added vehicle, updating its address."""
    entry = await _setup_paired_entry(hass)
    subentry = next(iter(entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)))

    vehicle = _mock_vehicle(on_whitelist=True)
    parent = _mock_ble_parent(vehicle)
    info = _discovered_info()
    info.address = NEW_ADDRESS

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[info],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=parent,
        ),
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "scan"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    updated = entry.subentries[subentry.subentry_id]
    assert updated.unique_id == VIN
    assert updated.data == {CONF_VIN: VIN, CONF_ADDRESS: NEW_ADDRESS}
    # The scan looks for the subentry's own vehicle, not whichever one is nearest.
    parent.get_name.assert_called_once_with(VIN)
    vehicle.connect.assert_awaited_once()
    vehicle.disconnect.assert_awaited_once()


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_reconfigure_reloads_onto_new_address(
    hass: HomeAssistant,
) -> None:
    """Reconfigure re-pairs an already added vehicle and reloads onto its new address."""
    entry = await _setup_paired_entry(hass, [Platform.BUTTON])
    subentry = next(iter(entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)))
    new_address = "11:22:33:44:55:66"

    vehicle = _mock_vehicle(on_whitelist=True)
    info = _discovered_info()
    info.address = new_address

    # async_schedule_reload is left unpatched so the real reload runs here with the
    # committed BLE address; it reuses the parent cached by the initial setup, so no
    # key file is written and no real connection is opened.
    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[info],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=None,
        ) as mock_ble_device,
        patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.BUTTON]),
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "scan"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        # The reconfigure schedules the reload, which runs to completion here.
        await hass.async_block_till_done()

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        updated = entry.subentries[subentry.subentry_id]
        assert updated.unique_id == VIN
        assert updated.data == {CONF_VIN: VIN, CONF_ADDRESS: new_address}
        vehicle.connect.assert_awaited_once()
        vehicle.disconnect.assert_awaited_once()
        assert entry.state is ConfigEntryState.LOADED

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.test_flash_lights"},
            blocking=True,
        )

    # The reloaded vehicle is looked up at the new address, not the one it was set up with.
    mock_ble_device.assert_called_once_with(hass, new_address, connectable=True)


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_reconfigure_requires_key_approval(hass: HomeAssistant) -> None:
    """Reconfigure walks through key approval when the vehicle rejects the key."""
    entry = await _setup_paired_entry(hass)
    subentry = next(iter(entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)))
    vehicle = _mock_vehicle(on_whitelist=False)
    release = asyncio.Event()
    vehicle.pair = AsyncMock(side_effect=release.wait)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "instructions"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["progress_action"] == "pair"

        release.set()
        await hass.async_block_till_done()
        result = await hass.config_entries.subentries.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[subentry.subentry_id].data == {
        CONF_VIN: VIN,
        CONF_ADDRESS: ADDRESS,
    }
    vehicle.pair.assert_awaited_once()
    mock_reload.assert_not_called()


@pytest.mark.usefixtures("enable_bluetooth")
@pytest.mark.parametrize(
    "key_fault",
    [pytest.param(fault(), id=fault.__name__) for fault in KEY_REJECTED_FAULTS],
)
async def test_subentry_reconfigure_key_rejected_fault_offers_pairing(
    hass: HomeAssistant, key_fault: TeslaFleetError
) -> None:
    """Every key-rejected handshake fault offers re-approval instead of cannot_connect."""
    entry = await _setup_paired_entry(hass)
    subentry = next(iter(entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)))
    vehicle = _mock_vehicle()
    vehicle.handshakeVehicleSecurity = AsyncMock(side_effect=key_fault)

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[_discovered_info()],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(vehicle),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instructions"


async def test_subentry_reconfigure_no_bluetooth(hass: HomeAssistant) -> None:
    """Reconfigure aborts immediately when no Bluetooth integration is set up."""
    # No enable_bluetooth fixture here, so the scanner count is zero.
    entry = await _setup_paired_entry(hass)
    subentry = next(iter(entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)))

    result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "bluetooth_not_available"


@pytest.mark.usefixtures("enable_bluetooth")
async def test_subentry_reconfigure_device_not_found(hass: HomeAssistant) -> None:
    """Reconfigure re-shows the scan form when the vehicle cannot be found."""
    entry = await _setup_paired_entry(hass)
    subentry = next(iter(entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)))

    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=MagicMock(),
        ),
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "scan"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "scan"
    assert result["errors"] == {"base": "device_not_found"}
    # The stored address is untouched by a failed re-scan.
    assert entry.subentries[subentry.subentry_id].data == {
        CONF_VIN: VIN,
        CONF_ADDRESS: ADDRESS,
    }

    info = _discovered_info()
    info.address = NEW_ADDRESS
    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[info],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=_mock_ble_parent(_mock_vehicle(on_whitelist=True)),
        ),
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[subentry.subentry_id].data == {
        CONF_VIN: VIN,
        CONF_ADDRESS: NEW_ADDRESS,
    }


SITE_ID = 123456
WALL_CONNECTOR_SITE_ID = 555555
HOST = "192.168.91.1"
PASSWORD = "abcde"
PUBLIC_KEY_DER = b"public-key-der"
PUBLIC_KEY_B64 = "cHVibGljLWtleS1kZXI="

# PowerwallClient parses the PEM at construction time, so tests
# that build one need a real (if undersized, for speed) RSA key rather than
# arbitrary bytes.
_TEST_RSA_KEY_PEM = rsa.generate_private_key(
    public_exponent=65537, key_size=1024
).private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.TraditionalOpenSSL,
    encryption_algorithm=serialization.NoEncryption(),
)


def _entry_with_powerwall() -> MockConfigEntry:
    """Return a config entry whose energy site subentry is already paired."""
    entry = mock_config_entry()
    return MockConfigEntry(
        domain=entry.domain,
        version=entry.version,
        minor_version=entry.minor_version,
        unique_id=entry.unique_id,
        data=dict(entry.data),
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_TYPE_ENERGY_SITE,
                unique_id=str(SITE_ID),
                title="Energy Site",
                data={
                    CONF_SITE_ID: SITE_ID,
                    CONF_HOST: HOST,
                    CONF_PASSWORD: PASSWORD,
                },
            )
        ],
    )


@pytest.fixture(autouse=True)
def mock_gateway_discovery() -> Generator[AsyncMock]:
    """Default gateway-address discovery to no result."""
    with patch(
        "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_gateway_address",
        new=AsyncMock(return_value=None),
    ) as mock_find:
        yield mock_find


@pytest.fixture(autouse=True)
def mock_local_authorized_clients() -> Generator[AsyncMock]:
    """Default a paired gateway's local authorized-clients read to unreachable."""
    with patch(
        "tesla_fleet_api.tesla.powerwall.client.PowerwallClient.list_authorized_clients",
        new=AsyncMock(side_effect=PowerwallConnectionError),
    ) as mock_list:
        yield mock_list


@pytest.fixture
def mock_rsa_key() -> Generator[None]:
    """Mock RSA key generation/loading, avoiding real crypto and disk I/O."""
    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.Teslemetry.get_rsa_private_key",
            new=AsyncMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.Teslemetry.rsa_public_der_pkcs1",
            new_callable=PropertyMock,
            return_value=PUBLIC_KEY_DER,
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.Teslemetry.rsa_public_der_pkcs1_b64",
            new_callable=PropertyMock,
            return_value=PUBLIC_KEY_B64,
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.Path.read_bytes",
            return_value=_TEST_RSA_KEY_PEM,
        ),
    ):
        yield


def _mock_powerwall_client(
    *,
    connect_error: Exception | None = None,
    din: str = GATEWAY_DIN,
    status_error: Exception | None = None,
) -> MagicMock:
    """Return a mock PowerwallClient async context manager."""
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.connect = AsyncMock(return_value=din, side_effect=connect_error)
    client.get_status = AsyncMock(side_effect=status_error)
    return client


def _own_key_clients(
    state: AuthorizedClientState | int | str | None,
) -> AuthorizedClients:
    """Return a typed client list carrying our key in the given state."""
    return AuthorizedClients(
        clients=[
            AuthorizedClient(
                public_key="some-other-key",
                state=AuthorizedClientState.VERIFIED,
                roles=None,
                verification=None,
                raw={},
            ),
            AuthorizedClient(
                public_key=PUBLIC_KEY_B64,
                state=state,
                roles=None,
                verification=None,
                raw={},
            ),
        ],
        raw=None,
    )


def _empty_clients() -> AuthorizedClients:
    """Return a typed client list that is authoritatively empty."""
    return AuthorizedClients(clients=[], raw=None)


def _local_client(public_key: str, state: str) -> dict[str, Any]:
    """Return one client entry as the gateway's local read reports it."""
    return {
        "public_key": public_key,
        "state": state,
        "type": "CUSTOMER_MOBILE_APP",
        "description": "Home Assistant",
        "key_type": "RSA",
        "roles": ["CUSTOMER"],
        "verification": "PRESENCE_PROOF",
        "added_time": None,
        "identifier": None,
        "authorized_by_public_key": None,
    }


async def _start_add_flow_select_site(
    hass: HomeAssistant, entry: MockConfigEntry
) -> SubentryFlowResult:
    """Start the add flow and select the battery site, returning the next step."""
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_ENERGY_SITE),
        context={"source": "user"},
    )
    assert result["step_id"] == "user"
    return await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_SITE_ID: str(SITE_ID)}
    )


async def _setup_account_no_subentry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up an account entry with no local-control subentry (nothing opted in)."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _credentials_host_default(result: SubentryFlowResult) -> str:
    """Return the CONF_HOST field's schema default from a credentials form result."""
    for key in result["data_schema"].schema:
        if key == CONF_HOST:
            return key.default()
    raise AssertionError("CONF_HOST field not found in credentials schema")


def _credentials_host_is_blank(result: SubentryFlowResult) -> bool:
    """Return whether the CONF_HOST field carries no schema default (left blank)."""
    for key in result["data_schema"].schema:
        if key == CONF_HOST:
            return key.default is probatio.UNDEFINED
    raise AssertionError("CONF_HOST field not found in credentials schema")


@pytest.mark.usefixtures("mock_rsa_key")
async def test_energy_subentry_pairing_requires_key_approval(
    hass: HomeAssistant,
) -> None:
    """Pairing registers the key, then advances to credentials once approved."""
    entry = await _setup_account_no_subentry(hass)

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                side_effect=[
                    _empty_clients(),
                    _own_key_clients(AuthorizedClientState.PENDING_VERIFICATION),
                    _own_key_clients(AuthorizedClientState.VERIFIED),
                ]
            ),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=AsyncMock(),
        ) as mock_add,
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_add_flow_select_site(hass, entry)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "pair"
        mock_add.assert_awaited_once()

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "pair"
        assert result["errors"] == {"base": "key_pending"}

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == HOST


@pytest.mark.usefixtures("mock_rsa_key")
@pytest.mark.parametrize(
    ("error", "expected_error"),
    [
        pytest.param(InvalidResponse, "cannot_connect", id="null_body"),
        pytest.param(BadGateway, "cannot_connect", id="bad_gateway"),
        pytest.param(
            EnergyGatewayUnreachable,
            "powerwall_unreachable",
            id="gateway_unreachable",
        ),
    ],
)
async def test_subentry_lookup_failure_recovers(
    hass: HomeAssistant, error: type[BaseException], expected_error: str
) -> None:
    """A failed authorized-clients read re-shows the form; a retry recovers."""
    entry = await _setup_account_no_subentry(hass)

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                side_effect=[
                    error,
                    _own_key_clients(AuthorizedClientState.VERIFIED),
                ]
            ),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=AsyncMock(),
        ) as mock_add,
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_add_flow_select_site(hass, entry)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {"base": expected_error}
        # A failed lookup must not register the key.
        mock_add.assert_not_awaited()

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_SITE_ID: str(SITE_ID)}
        )
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == HOST


@pytest.mark.usefixtures("mock_rsa_key")
@pytest.mark.parametrize(
    ("client_kwargs", "expected_error"),
    [
        pytest.param(
            {"connect_error": PowerwallAuthenticationError()},
            "invalid_password",
            id="wrong_gateway_password",
        ),
        pytest.param(
            {"connect_error": PowerwallConnectionError()},
            "cannot_connect",
            id="gateway_unreachable",
        ),
        pytest.param(
            {"status_error": PowerwallAuthenticationError()},
            "key_not_approved",
            id="signed_read_rejects_unapproved_key",
        ),
        pytest.param(
            {"status_error": PowerwallFaultError("MESSAGEFAULT_ERROR_BUSY")},
            "cannot_connect",
            id="signed_read_generic_gateway_fault",
        ),
        pytest.param(
            {"status_error": PowerwallConnectionError()},
            "cannot_connect",
            id="signed_read_unreachable",
        ),
    ],
)
async def test_subentry_credentials_errors(
    hass: HomeAssistant,
    client_kwargs: dict[str, Exception],
    expected_error: str,
) -> None:
    """The credentials step reports each local verification failure distinctly."""
    entry = await _setup_account_no_subentry(hass)

    client = _mock_powerwall_client(**client_kwargs)
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
    ):
        result = await _start_add_flow_select_site(hass, entry)
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": expected_error}
    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)

    with (
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=_mock_powerwall_client(),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_rsa_key")
async def test_subentry_credentials_prefills_discovered_host(
    hass: HomeAssistant,
) -> None:
    """A discovered gateway address pre-fills the credentials CONF_HOST default."""
    entry = await _setup_account_no_subentry(hass)
    discovered_host = "192.168.1.138"

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_gateway_address",
            new=AsyncMock(return_value=discovered_host),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
    ):
        result = await _start_add_flow_select_site(hass, entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert _credentials_host_default(result) == discovered_host


@pytest.mark.usefixtures("mock_rsa_key")
async def test_add_flow_lists_only_not_added_sites(hass: HomeAssistant) -> None:
    """The add flow offers battery sites that have not already been added."""
    entry = await _setup_account_no_subentry(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_ENERGY_SITE),
        context={"source": "user"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    schema = result["data_schema"].schema
    site_field = next(iter(schema))
    assert site_field == CONF_SITE_ID
    # Only the battery-capable site is selectable; the componentless site is not.
    assert set(schema[site_field].container) == {str(SITE_ID)}


async def test_add_flow_aborts_when_all_sites_added(hass: HomeAssistant) -> None:
    """The add flow aborts when every battery site is already paired."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_ENERGY_SITE),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "all_sites_added"


async def test_add_flow_aborts_when_no_powerwall(hass: HomeAssistant) -> None:
    """The add flow aborts when the account has no Powerwall-capable site."""
    products = deepcopy(PRODUCTS)
    products["response"] = [
        product
        for product in products["response"]
        if product.get("energy_site_id") != SITE_ID
    ]
    products["response"].append(
        {
            "energy_site_id": WALL_CONNECTOR_SITE_ID,
            "site_name": "Wall Connector Site",
            "components": {
                "battery": False,
                "solar": False,
                "grid": True,
                "wall_connectors": [{"device_id": "wc-1", "din": "WC-DIN-1"}],
            },
        }
    )
    metadata = deepcopy(METADATA)
    del metadata["energy_sites"][str(SITE_ID)]
    metadata["energy_sites"][str(WALL_CONNECTOR_SITE_ID)] = {
        "access": True,
        "name": "Wall Connector Site",
    }

    entry = mock_config_entry()
    entry.add_to_hass(hass)
    with (
        patch("tesla_fleet_api.teslemetry.Teslemetry.products", return_value=products),
        patch("tesla_fleet_api.teslemetry.Teslemetry.metadata", return_value=metadata),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_ENERGY_SITE),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_powerwall"


@pytest.mark.usefixtures("mock_rsa_key")
async def test_add_flow_creates_subentry_bound_to_existing_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The add flow creates a subentry for the site and reuses its device."""
    entry = await _setup_account_no_subentry(hass)
    devices_before = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    site_device = next(
        device
        for device in devices_before
        if (DOMAIN, str(SITE_ID)) in device.identifiers
    )

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, SUBENTRY_TYPE_ENERGY_SITE),
            context={"source": "user"},
        )
        assert result["step_id"] == "user"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_SITE_ID: str(SITE_ID)}
        )
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.unique_id == str(SITE_ID)
    assert subentry.data[CONF_SITE_ID] == SITE_ID
    assert subentry.data[CONF_HOST] == HOST
    assert subentry.data[CONF_PASSWORD] == PASSWORD

    # No duplicate device: the same site device is reused.
    site_devices = [
        device
        for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        if (DOMAIN, str(SITE_ID)) in device.identifiers
    ]
    assert [device.id for device in site_devices] == [site_device.id]


def _site_info_with_gateway(din: str, gateways: list[dict[str, Any]]) -> dict[str, Any]:
    """Return site_info with the given site DIN and gateway components."""
    site_info = deepcopy(SITE_INFO)
    site_info["response"]["id"] = din
    site_info["response"]["components"]["gateways"] = gateways
    return site_info


@pytest.mark.parametrize(
    ("site_info", "step_id", "stored_password", "legacy_gateway"),
    [
        pytest.param(SITE_INFO, "credentials", "sword", False, id="gateway_2"),
        pytest.param(
            _site_info_with_gateway(
                SITE_INFO["response"]["id"],
                [
                    {
                        **SITE_INFO["response"]["components"]["gateways"][0],
                        "din": "1118431-01-F--TG000000000000",
                        "part_number": "1118431-01-F",
                    }
                ],
            ),
            "legacy_credentials",
            "long-wifi-password",
            True,
            id="gateway_1_part_number",
        ),
        pytest.param(
            _site_info_with_gateway("1118431-01-F--TG000000000000", []),
            "legacy_credentials",
            "long-wifi-password",
            True,
            id="gateway_1_site_din",
        ),
        pytest.param(
            _site_info_with_gateway(
                SITE_INFO["response"]["id"],
                [
                    {
                        key: value
                        for key, value in SITE_INFO["response"]["components"][
                            "gateways"
                        ][0].items()
                        if key != "part_number"
                    }
                ],
            ),
            "credentials",
            "sword",
            False,
            id="gateway_without_part_number",
        ),
    ],
)
@pytest.mark.usefixtures("mock_rsa_key")
async def test_subentry_credentials_password_by_gateway(
    hass: HomeAssistant,
    mock_site_info: AsyncMock,
    site_info: dict[str, Any],
    step_id: str,
    stored_password: str,
    legacy_gateway: bool,
) -> None:
    """A Gateway 1 keeps the full password; other gateways keep its last 5 characters."""
    mock_site_info.side_effect = lambda: deepcopy(site_info)
    entry = await _setup_account_no_subentry(hass)

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ) as mock_client,
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        mock_client.legacy_gateway.return_value = client
        result = await _start_add_flow_select_site(hass, entry)
        assert result["step_id"] == step_id

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: "long-wifi-password"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data == {
        CONF_SITE_ID: SITE_ID,
        CONF_HOST: HOST,
        CONF_PASSWORD: stored_password,
        CONF_LEGACY_GATEWAY: legacy_gateway,
    }
    assert mock_client.legacy_gateway.called is legacy_gateway
    assert [
        call.kwargs["gateway_password"]
        for call in (
            *mock_client.call_args_list,
            *mock_client.legacy_gateway.call_args_list,
        )
    ] == [stored_password]


@pytest.mark.usefixtures("mock_rsa_key")
async def _setup_account_with_wall_connector_site(
    hass: HomeAssistant,
) -> MockConfigEntry:
    """Set up an account with the Powerwall site and a wall-connector-only site."""
    products = deepcopy(PRODUCTS)
    products["response"].append(
        {
            "energy_site_id": WALL_CONNECTOR_SITE_ID,
            "site_name": "Wall Connector Site",
            "components": {
                "battery": False,
                "solar": False,
                "grid": True,
                "wall_connectors": [{"device_id": "wc-1", "din": "WC-DIN-1"}],
            },
        }
    )
    metadata = deepcopy(METADATA)
    metadata["energy_sites"][str(WALL_CONNECTOR_SITE_ID)] = {
        "access": True,
        "name": "Wall Connector Site",
    }

    entry = mock_config_entry()
    entry.add_to_hass(hass)
    with (
        patch("tesla_fleet_api.teslemetry.Teslemetry.products", return_value=products),
        patch("tesla_fleet_api.teslemetry.Teslemetry.metadata", return_value=metadata),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_wall_connector_only_site_not_offered_for_local_control(
    hass: HomeAssistant,
) -> None:
    """A wall-connector-only site can't do local control; only a Powerwall can."""
    entry = await _setup_account_with_wall_connector_site(hass)

    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_ENERGY_SITE),
        context={"source": "user"},
    )
    schema = result["data_schema"].schema
    site_field = next(iter(schema))
    assert set(schema[site_field].container) == {str(SITE_ID)}


async def test_add_flow_aborts_when_entry_not_loaded(hass: HomeAssistant) -> None:
    """The add flow aborts when the account entry is not loaded."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_ENERGY_SITE),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ClientError, id="client_error"),
        pytest.param(TimeoutError, id="timeout"),
    ],
)
@pytest.mark.usefixtures("mock_rsa_key")
async def test_gateway_discovery_failure_leaves_host_blank(
    hass: HomeAssistant, error: type[Exception]
) -> None:
    """A failed gateway-address discovery leaves the host field blank and proceeds."""
    entry = await _setup_account_no_subentry(hass)

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_gateway_address",
            new=AsyncMock(side_effect=error),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
    ):
        result = await _start_add_flow_select_site(hass, entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert _credentials_host_is_blank(result)


@pytest.mark.usefixtures("mock_rsa_key")
async def test_gateway_discovery_empty_leaves_host_blank(
    hass: HomeAssistant,
) -> None:
    """Discovery returning no address (without raising) leaves the host blank and proceeds."""
    entry = await _setup_account_no_subentry(hass)

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_gateway_address",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
    ):
        result = await _start_add_flow_select_site(hass, entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert _credentials_host_is_blank(result)


@pytest.mark.usefixtures("mock_rsa_key")
async def test_pending_key_resumes_without_reregister(hass: HomeAssistant) -> None:
    """A key already pending on the gateway resumes pairing without re-adding it."""
    entry = await _setup_account_no_subentry(hass)

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(
                    AuthorizedClientState.PENDING_VERIFICATION
                )
            ),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=AsyncMock(),
        ) as mock_add,
    ):
        result = await _start_add_flow_select_site(hass, entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pair"
    mock_add.assert_not_awaited()


@pytest.mark.usefixtures("mock_rsa_key")
async def test_timed_out_key_reregisters_for_a_fresh_window(
    hass: HomeAssistant,
) -> None:
    """A key whose approval window expired is re-registered, not left stuck."""
    entry = await _setup_account_no_subentry(hass)

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(
                    AuthorizedClientState.PENDING_VERIFICATION_TIMEOUT
                )
            ),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=AsyncMock(),
        ) as mock_add,
    ):
        result = await _start_add_flow_select_site(hass, entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pair"
    mock_add.assert_awaited_once()


@pytest.mark.usefixtures("mock_rsa_key")
async def test_unrecognized_state_recovers(hass: HomeAssistant) -> None:
    """An unrecognized authorized-client state re-shows the form; a retry recovers."""
    entry = await _setup_account_no_subentry(hass)

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                side_effect=[
                    _own_key_clients("gremlin"),
                    _own_key_clients(AuthorizedClientState.VERIFIED),
                ]
            ),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=AsyncMock(),
        ) as mock_add,
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_add_flow_select_site(hass, entry)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {"base": "cannot_connect"}
        # An unrecognized state must not re-register the key.
        mock_add.assert_not_awaited()

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_SITE_ID: str(SITE_ID)}
        )
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == HOST


@pytest.mark.usefixtures("mock_rsa_key")
@pytest.mark.parametrize(
    ("error", "expected_error"),
    [
        pytest.param(ClientError, "cannot_connect", id="client_error"),
        pytest.param(TeslaFleetError, "cannot_connect", id="tesla_fleet_error"),
        pytest.param(BadGateway, "cannot_connect", id="bad_gateway"),
        pytest.param(
            EnergyGatewayUnreachable,
            "powerwall_unreachable",
            id="gateway_unreachable",
        ),
    ],
)
async def test_add_authorized_client_failure_recovers(
    hass: HomeAssistant, error: type[BaseException], expected_error: str
) -> None:
    """A failure registering the key re-shows the form; a retry pairs and recovers."""
    entry = await _setup_account_no_subentry(hass)

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                side_effect=[
                    _empty_clients(),
                    _empty_clients(),
                    _own_key_clients(AuthorizedClientState.VERIFIED),
                ]
            ),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=AsyncMock(side_effect=[error, None]),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_add_flow_select_site(hass, entry)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {"base": expected_error}

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_SITE_ID: str(SITE_ID)}
        )
        assert result["step_id"] == "pair"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == HOST


@pytest.mark.usefixtures("mock_rsa_key")
@pytest.mark.parametrize(
    ("second_lookup", "expected_error"),
    [
        pytest.param(InvalidResponse(), "cannot_connect", id="lookup_failure"),
        pytest.param(BadGateway(), "cannot_connect", id="bad_gateway"),
        pytest.param(
            EnergyGatewayUnreachable(),
            "powerwall_unreachable",
            id="gateway_unreachable",
        ),
        pytest.param(_empty_clients(), "key_not_registered", id="key_not_registered"),
        pytest.param(
            _own_key_clients(AuthorizedClientState.PENDING_VERIFICATION_TIMEOUT),
            "key_expired",
            id="key_expired",
        ),
        pytest.param(_own_key_clients("gremlin"), "cannot_connect", id="unknown_state"),
    ],
)
async def test_pair_step_second_lookup_errors(
    hass: HomeAssistant,
    second_lookup: BaseException | AuthorizedClients,
    expected_error: str,
) -> None:
    """Re-checking the pending key reports each non-approval outcome on the form."""
    entry = await _setup_account_no_subentry(hass)

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(side_effect=[_empty_clients(), second_lookup]),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=AsyncMock(),
        ),
    ):
        result = await _start_add_flow_select_site(hass, entry)
        assert result["step_id"] == "pair"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pair"
    assert result["errors"] == {"base": expected_error}

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=AsyncMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=_mock_powerwall_client(),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_rsa_key")
async def test_pair_step_timeout_retry_reopens_window_and_succeeds(
    hass: HomeAssistant,
) -> None:
    """Submitting the expired form reopens the window and pairing can complete."""
    entry = await _setup_account_no_subentry(hass)

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                side_effect=[
                    _empty_clients(),
                    _own_key_clients(
                        AuthorizedClientState.PENDING_VERIFICATION_TIMEOUT
                    ),
                    _own_key_clients(
                        AuthorizedClientState.PENDING_VERIFICATION_TIMEOUT
                    ),
                    _own_key_clients(AuthorizedClientState.VERIFIED),
                ]
            ),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=AsyncMock(),
        ) as mock_add,
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_add_flow_select_site(hass, entry)
        assert result["step_id"] == "pair"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "pair"
        assert result["errors"] == {"base": "key_expired"}

        # Submitting the expired form re-registers to open a fresh window.
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "pair"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_add.await_count == 2


@pytest.mark.usefixtures("mock_rsa_key")
@pytest.mark.parametrize(
    ("error", "expected_error"),
    [
        pytest.param(ClientError, "cannot_connect", id="client_error"),
        pytest.param(BadGateway, "cannot_connect", id="bad_gateway"),
        pytest.param(
            EnergyGatewayUnreachable,
            "powerwall_unreachable",
            id="gateway_unreachable",
        ),
    ],
)
async def test_pair_step_timeout_retry_failure_recovers(
    hass: HomeAssistant, error: type[BaseException], expected_error: str
) -> None:
    """A failed re-registration after expiry re-shows the form; a retry recovers."""
    entry = await _setup_account_no_subentry(hass)

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                side_effect=[
                    _empty_clients(),
                    _own_key_clients(
                        AuthorizedClientState.PENDING_VERIFICATION_TIMEOUT
                    ),
                    _own_key_clients(
                        AuthorizedClientState.PENDING_VERIFICATION_TIMEOUT
                    ),
                    _own_key_clients(
                        AuthorizedClientState.PENDING_VERIFICATION_TIMEOUT
                    ),
                    _own_key_clients(AuthorizedClientState.VERIFIED),
                ]
            ),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=AsyncMock(side_effect=[None, error, None]),
        ) as mock_add,
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_add_flow_select_site(hass, entry)
        assert result["step_id"] == "pair"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["errors"] == {"base": "key_expired"}

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "pair"
        assert result["errors"] == {"base": expected_error}

        # The next submit retries re-registration rather than re-checking state.
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "pair"
        assert not result["errors"]

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_add.await_count == 3


@pytest.mark.usefixtures("mock_rsa_key")
@pytest.mark.parametrize(
    ("patch_target", "error"),
    [
        pytest.param(
            "homeassistant.components.teslemetry.config_flow.Teslemetry.get_rsa_private_key",
            OSError,
            id="key_fetch_oserror",
        ),
        pytest.param(
            "homeassistant.components.teslemetry.config_flow.Path.read_bytes",
            ValueError,
            id="key_read_valueerror",
        ),
        # An encrypted existing key file surfaces as PrivateKeyError("encrypted").
        pytest.param(
            "homeassistant.components.teslemetry.config_flow.Teslemetry.get_rsa_private_key",
            PrivateKeyError("encrypted", "Private key file is encrypted"),
            id="key_fetch_private_key_error",
        ),
    ],
)
async def test_rsa_key_load_failure_recovers(
    hass: HomeAssistant,
    patch_target: str,
    error: type[Exception] | Exception,
) -> None:
    """A failure loading the RSA key re-shows the form; a retry recovers."""
    entry = await _setup_account_no_subentry(hass)

    client = _mock_powerwall_client()
    with (
        patch(patch_target, side_effect=error) as mock_key,
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await _start_add_flow_select_site(hass, entry)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {"base": "cannot_connect"}

        mock_key.side_effect = None
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_SITE_ID: str(SITE_ID)}
        )
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == HOST


async def _setup_paired_account(hass: HomeAssistant) -> MockConfigEntry:
    """Set up an account whose battery site is already paired for local control."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _setup_cloud_only_account(hass: HomeAssistant) -> MockConfigEntry:
    """Set up a paired account whose local control failed to initialize at setup.

    The RSA key the local gateway client needs cannot be loaded, so the integration
    falls back to the bare cloud api for the site.
    """
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            side_effect=OSError,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


@pytest.mark.usefixtures("mock_rsa_key")
async def test_reconfigure_updates_credentials_and_schedules_reload(
    hass: HomeAssistant,
) -> None:
    """Reconfiguring a paired site updates its credentials and reloads the entry."""
    entry = await _setup_paired_account(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id
    new_host = "192.168.1.50"

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: new_host, CONF_PASSWORD: "wxyz9"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries[subentry_id]
    assert subentry.data[CONF_HOST] == new_host
    assert subentry.data[CONF_PASSWORD] == "wxyz9"
    assert subentry.data[CONF_LEGACY_GATEWAY] is False
    # The subentry-change reload listener fires only on membership changes, so the
    # step must schedule the reload itself for the new credentials to take effect.
    mock_reload.assert_called_once_with(entry.entry_id)


@pytest.mark.usefixtures("mock_rsa_key")
async def test_reconfigure_unchanged_credentials_still_schedules_reload(
    hass: HomeAssistant,
) -> None:
    """Reconfiguring with unchanged credentials still reloads the entry."""
    entry = await _setup_paired_account(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
        assert result["step_id"] == "credentials"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries[subentry_id]
    assert subentry.data[CONF_HOST] == HOST
    assert subentry.data[CONF_PASSWORD] == PASSWORD
    # The stored data is unchanged, but a re-verify must still re-enable local
    # control after an earlier cloud fallback, so the reload is scheduled anyway.
    mock_reload.assert_called_once_with(entry.entry_id)


async def test_reconfigure_aborts_when_entry_not_loaded(hass: HomeAssistant) -> None:
    """Reconfigure aborts when the account entry is not loaded."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id

    result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


@pytest.mark.usefixtures("mock_rsa_key")
async def test_reconfigure_aborts_when_site_not_resolved(hass: HomeAssistant) -> None:
    """Reconfigure aborts when no resolved energy site matches the subentry."""
    entry = await _setup_paired_account(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id
    # Drop the resolved sites so the subentry matches no runtime energy site.
    entry.runtime_data.energysites = []

    result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.usefixtures("mock_rsa_key")
async def test_reconfigure_prefills_existing_host_when_discovery_fails(
    hass: HomeAssistant,
) -> None:
    """A failed discovery on reconfigure keeps the subentry's known host default.

    Otherwise a password-only change would default to the setup-AP address and
    be verified against the wrong gateway.
    """
    entry = await _setup_paired_account(hass)
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    # The fixture host equals DEFAULT_GATEWAY_HOST, so set a distinct known host
    # to prove the default is the subentry's value and not the setup-AP fallback.
    known_host = "192.168.1.50"
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, CONF_HOST: known_host}
    )

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_gateway_address",
            new=AsyncMock(side_effect=ClientError),
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert _credentials_host_default(result) == known_host


@pytest.mark.usefixtures("mock_rsa_key")
async def test_reconfigure_aborts_when_rsa_key_load_fails(hass: HomeAssistant) -> None:
    """Reconfigure aborts when the integration's RSA key cannot be loaded."""
    entry = await _setup_paired_account(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id

    with patch(
        "homeassistant.components.teslemetry.config_flow.Teslemetry.get_rsa_private_key",
        side_effect=OSError,
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.usefixtures("mock_rsa_key")
@pytest.mark.parametrize(
    ("error", "expected_reason"),
    [
        pytest.param(TeslaFleetError, "cannot_connect", id="tesla_fleet_error"),
        pytest.param(BadGateway, "cannot_connect", id="bad_gateway"),
        pytest.param(
            EnergyGatewayUnreachable,
            "powerwall_unreachable",
            id="gateway_unreachable",
        ),
    ],
)
async def test_reconfigure_aborts_when_local_and_cloud_lookups_fail(
    hass: HomeAssistant,
    mock_local_authorized_clients: AsyncMock,
    error: type[BaseException],
    expected_reason: str,
) -> None:
    """Reconfigure aborts when both the local and the cloud lookup fail."""
    entry = await _setup_paired_account(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id

    cloud_lookup = AsyncMock(side_effect=error)
    add_client = AsyncMock(return_value={})
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=cloud_lookup,
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.add_authorized_client",
            new=add_client,
        ),
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
    mock_local_authorized_clients.assert_awaited_once()
    cloud_lookup.assert_awaited_once()
    # A failed lookup must not be mistaken for an unregistered key.
    add_client.assert_not_awaited()


@pytest.mark.usefixtures("mock_rsa_key")
async def test_reconfigure_reads_authorized_clients_locally(
    hass: HomeAssistant,
    mock_local_authorized_clients: AsyncMock,
) -> None:
    """A paired site's verified key is confirmed on the gateway, not the cloud.

    The router reads local-first, so a reachable gateway answers the lookup and
    the flow reaches the credentials step without asking the cloud.
    """
    entry = await _setup_paired_account(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id
    mock_local_authorized_clients.side_effect = None
    mock_local_authorized_clients.return_value = {
        "clients": [
            _local_client("some-other-key", "VERIFIED"),
            _local_client(PUBLIC_KEY_B64, "VERIFIED"),
        ],
        "enable_line_switch_off": False,
    }

    cloud_lookup = AsyncMock(return_value=_empty_clients())
    with patch(
        "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
        new=cloud_lookup,
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    mock_local_authorized_clients.assert_awaited_once()
    cloud_lookup.assert_not_awaited()


@pytest.mark.usefixtures("mock_rsa_key")
async def test_reconfigure_cloud_only_site_skips_local_lookup(
    hass: HomeAssistant,
    mock_local_authorized_clients: AsyncMock,
) -> None:
    """A site whose local control failed at setup is looked up only in the cloud."""
    entry = await _setup_cloud_only_account(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id

    cloud_lookup = AsyncMock(
        return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
    )
    with patch(
        "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
        new=cloud_lookup,
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    cloud_lookup.assert_awaited_once()
    mock_local_authorized_clients.assert_not_awaited()


@pytest.mark.usefixtures("mock_rsa_key")
async def test_reconfigure_registers_key_via_cloud_not_local_gateway(
    hass: HomeAssistant,
    mock_local_authorized_clients: AsyncMock,
) -> None:
    """Registering an unknown key goes to the cloud site, not the local gateway.

    A paired site's api is a local-first router, so registration must be unwrapped
    to the cloud secondary. The local backend is given a working
    add_authorized_client here so that a routed registration would land on the
    Powerwall and fail this test.
    """
    entry = await _setup_paired_account(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id
    energy_data = entry.runtime_data.energysites[0]
    # An empty local read means our key is not registered yet.
    mock_local_authorized_clients.side_effect = None
    mock_local_authorized_clients.return_value = {"clients": []}

    cloud_add = AsyncMock(return_value={})
    local_add = AsyncMock(return_value={})
    with (
        patch.object(energy_data.api.secondary, "add_authorized_client", cloud_add),
        patch.object(energy_data.api.primary, "add_authorized_client", local_add),
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pair"
    cloud_add.assert_awaited_once()
    local_add.assert_not_awaited()


DHCP_DISCOVERY = DhcpServiceInfo(
    ip=HOST, hostname="teslapw_abcdef", macaddress="009b08a3c371"
)
MOVED_HOST = "192.168.91.5"


async def _start_dhcp_flow(hass: HomeAssistant) -> ConfigFlowResult:
    """Start a flow for the gateway discovered by DHCP."""
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP_DISCOVERY
    )


GATEWAY_1_SITE_INFO = _site_info_with_gateway("1118431-01-F--TG000000000000", [])
LOCAL_NETWORK = IPv4Network("192.168.91.0/24")


@pytest.mark.parametrize(
    ("site_info", "step_id", "stored_password", "legacy_gateway"),
    [
        pytest.param(SITE_INFO, "credentials", "sword", False, id="gateway_2"),
        pytest.param(
            GATEWAY_1_SITE_INFO,
            "legacy_credentials",
            "long-wifi-password",
            True,
            id="gateway_1",
        ),
    ],
)
@pytest.mark.usefixtures("mock_rsa_key")
async def test_dhcp_discovery_adds_energy_site(
    hass: HomeAssistant,
    mock_gateway_discovery: AsyncMock,
    mock_site_info: AsyncMock,
    site_info: dict[str, Any],
    step_id: str,
    stored_password: str,
    legacy_gateway: bool,
) -> None:
    """A loaded account's own discovered gateway is paired into a subentry."""
    mock_site_info.side_effect = lambda: deepcopy(site_info)
    entry = await _setup_account_no_subentry(hass)
    mock_gateway_discovery.return_value = HOST

    with patch(
        "homeassistant.components.teslemetry.config_flow.async_get_local_networks",
        return_value=[LOCAL_NETWORK],
    ):
        result = await _start_dhcp_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "dhcp_confirm"
    # The cloud reports every gateway interface; the local networks pick the reachable one.
    mock_gateway_discovery.assert_awaited_once_with([LOCAL_NETWORK])

    client = _mock_powerwall_client()
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=client,
        ) as mock_client,
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        mock_client.legacy_gateway.return_value = client
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == step_id
        assert _credentials_host_default(result) == HOST

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: "long-wifi-password"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "local_control_successful"
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.unique_id == str(SITE_ID)
    assert subentry.title == "Energy Site"
    assert dict(subentry.data) == {
        CONF_SITE_ID: SITE_ID,
        CONF_HOST: HOST,
        CONF_PASSWORD: stored_password,
        CONF_LEGACY_GATEWAY: legacy_gateway,
    }
    mock_reload.assert_called_once_with(entry.entry_id)


@pytest.mark.usefixtures("mock_rsa_key")
async def test_dhcp_discovery_account_removed_during_pairing(
    hass: HomeAssistant, mock_gateway_discovery: AsyncMock
) -> None:
    """Removing the account while the discovery flow is open ends it cleanly."""
    entry = await _setup_account_no_subentry(hass)
    mock_gateway_discovery.return_value = HOST
    result = await _start_dhcp_flow(hass)

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                return_value=_own_key_clients(AuthorizedClientState.VERIFIED)
            ),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=_mock_powerwall_client(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["step_id"] == "credentials"

        await hass.config_entries.async_remove(entry.entry_id)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "account_removed"


@pytest.mark.parametrize(
    "lookup",
    [
        pytest.param({"return_value": "192.168.91.2"}, id="other_gateway"),
        pytest.param({"return_value": None}, id="no_address"),
        pytest.param({"side_effect": ClientError}, id="client_error"),
        pytest.param({"side_effect": TeslaFleetError}, id="fleet_error"),
        pytest.param({"side_effect": TimeoutError}, id="timeout"),
    ],
)
async def test_dhcp_discovery_gateway_not_on_account(
    hass: HomeAssistant, mock_gateway_discovery: AsyncMock, lookup: dict[str, Any]
) -> None:
    """A gateway the account's sites do not report is not offered."""
    await _setup_account_no_subentry(hass)
    mock_gateway_discovery.configure_mock(**lookup)

    result = await _start_dhcp_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_matching_site"
    # Only the battery site can be controlled locally, so only it is looked up.
    mock_gateway_discovery.assert_awaited_once()


async def test_dhcp_discovery_skips_site_without_local_control(
    hass: HomeAssistant, mock_gateway_discovery: AsyncMock
) -> None:
    """A wall-connector-only site has no gateway, so its address is never looked up."""
    await _setup_account_with_wall_connector_site(hass)

    result = await _start_dhcp_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_matching_site"
    mock_gateway_discovery.assert_awaited_once()


async def test_dhcp_discovery_without_loaded_account(
    hass: HomeAssistant, mock_gateway_discovery: AsyncMock
) -> None:
    """Nothing is offered unless a Teslemetry account is loaded."""
    mock_config_entry().add_to_hass(hass)
    mock_gateway_discovery.return_value = HOST

    result = await _start_dhcp_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_matching_site"
    mock_gateway_discovery.assert_not_awaited()


@pytest.mark.parametrize(
    ("discovered_ip", "cloud_address", "reason", "host", "lookups", "reloads"),
    [
        pytest.param(HOST, None, "already_configured", HOST, 0, 0, id="same_address"),
        pytest.param(
            MOVED_HOST,
            MOVED_HOST,
            "already_configured",
            MOVED_HOST,
            1,
            1,
            id="moved_gateway",
        ),
        pytest.param(
            MOVED_HOST, HOST, "no_matching_site", HOST, 1, 0, id="other_gateway"
        ),
    ],
)
async def test_dhcp_discovery_site_already_added(
    hass: HomeAssistant,
    mock_gateway_discovery: AsyncMock,
    discovered_ip: str,
    cloud_address: str | None,
    reason: str,
    host: str,
    lookups: int,
    reloads: int,
) -> None:
    """A site that already has local control follows its gateway's new address."""
    entry = await _setup_paired_account(hass)
    mock_gateway_discovery.reset_mock()
    mock_gateway_discovery.return_value = cloud_address

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=discovered_ip,
                hostname=DHCP_DISCOVERY.hostname,
                macaddress=DHCP_DISCOVERY.macaddress,
            ),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == host
    assert mock_gateway_discovery.await_count == lookups
    assert mock_reload.call_count == reloads


async def test_dhcp_discovery_ignored_gateway(
    hass: HomeAssistant, mock_gateway_discovery: AsyncMock
) -> None:
    """A gateway the user ignored is not offered again."""
    MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id="00:9b:08:a3:c3:71"
    ).add_to_hass(hass)
    await _setup_account_no_subentry(hass)
    mock_gateway_discovery.return_value = HOST

    result = await _start_dhcp_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_gateway_discovery.assert_not_awaited()


@pytest.mark.usefixtures("mock_rsa_key")
@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(
            EnergyGatewayUnreachable, "powerwall_unreachable", id="unreachable"
        ),
        pytest.param(TeslaFleetError, "cannot_connect", id="lookup_failed"),
    ],
)
async def test_dhcp_confirm_pairing_error(
    hass: HomeAssistant,
    mock_gateway_discovery: AsyncMock,
    side_effect: type[Exception],
    error: str,
) -> None:
    """A failure to start pairing keeps the confirm form open to retry."""
    entry = await _setup_account_no_subentry(hass)
    mock_gateway_discovery.return_value = HOST
    result = await _start_dhcp_flow(hass)

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_authorized_clients",
            new=AsyncMock(
                side_effect=[
                    side_effect,
                    _own_key_clients(AuthorizedClientState.VERIFIED),
                ]
            ),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            return_value=_mock_powerwall_client(),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "dhcp_confirm"
        assert result["errors"] == {"base": error}

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["step_id"] == "credentials"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "local_control_successful"
    assert entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)
