"""Test the Teslemetry init."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from http import HTTPStatus
from ipaddress import IPv4Network
import logging
import time
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from aiohttp import ClientConnectionError, ClientError, ClientResponseError
from bleak.exc import BleakError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.const import EnergyExportMode
from tesla_fleet_api.exceptions import (
    BadGateway,
    BluetoothCommandFailed,
    BluetoothTransportError,
    BluetoothUnconfirmedCommand,
    Forbidden,
    InsufficientCredits,
    InvalidResponse,
    InvalidToken,
    LoginRequired,
    OAuthExpired,
    PrivateKeyError,
    RateLimited,
    ServiceUnavailable,
    SubscriptionRequired,
    TeslaFleetError,
)
from tesla_fleet_api.tesla import EnergySiteRouter, VehicleRouter
from tesla_fleet_api.tesla.powerwall import (
    PowerwallAuthenticationError,
    PowerwallClient,
    PowerwallConnectionError,
    PowerwallError,
    PowerwallProtocolError,
    PowerwallRateLimitError,
)
from tesla_fleet_api.tesla.vehicle.bluetooth import VehicleBluetooth
from tesla_fleet_api.tesla.vehicle.stream_glue import BleBroadcastStreamGlue
from tesla_fleet_api.teslemetry import EnergySite, Teslemetry, Vehicle
from tesla_protocol.command import vcsec_pb2
from teslemetry_stream import TeslemetryStream, TeslemetryStreamAuthenticationError

from homeassistant.components.bluetooth import BluetoothReachabilityIntent
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.labs import async_update_preview_feature
from homeassistant.components.lock import LockState
from homeassistant.components.network import Adapter
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.teslemetry import (
    ENERGY_SITE_RETRY_MIN,
    STREAM_TOPICS,
    _async_get_rsa_key_pem,
    _get_access_token,
)
from homeassistant.components.teslemetry.const import (
    CLIENT_ID,
    CONF_LEGACY_GATEWAY,
    CONF_SITE_ID,
    CONF_VIN,
    DOMAIN,
    LABS_CHARGE_ON_SOLAR_FEATURE,
    STREAM_DISCONNECT_GRACE,
    SUBENTRY_TYPE_ENERGY_SITE,
    SUBENTRY_TYPE_VEHICLE,
    TOKEN_URL,
)

# Coordinator constants
from homeassistant.components.teslemetry.coordinator import (
    ENERGY_CONFIG_INTERVAL,
    ENERGY_LIVE_INTERVAL,
    ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD,
    ENERGY_LIVE_STREAM_TIMEOUT,
    INSUFFICIENT_CREDITS_RETRY_AFTER,
    METADATA_INTERVAL,
    VEHICLE_INTERVAL,
)
from homeassistant.components.teslemetry.helpers import (
    async_get_ble_parent,
    energy_site_not_paired_issue_id,
    gateway_issue_id,
    remote_services_disabled_issue_id,
)
from homeassistant.components.teslemetry.models import TeslemetryData
from homeassistant.components.teslemetry.oauth import TeslemetryImplementation
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryData,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_HOST,
    CONF_PASSWORD,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    CommonServiceArgument,
    Platform,
    TargetKey,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component
from homeassistant.util.json import JsonObjectType

from . import mock_ble_config_entry, mock_config_entry, setup_platform
from .const import (
    ADDRESS,
    COMMAND_OK,
    CONFIG_V1,
    GATEWAY_DIN,
    LIVE_STATUS,
    METADATA,
    METADATA_NOSCOPE,
    PRODUCTS,
    PRODUCTS_ENERGY,
    PRODUCTS_MODERN,
    SITE_INFO,
    UNIQUE_ID,
    VEHICLE_DATA,
    VEHICLE_DATA_ALT,
    VEHICLE_DATA_ASLEEP,
    VIN,
)

LIVE_STATUS_ENTITY_ID = "sensor.energy_site_battery_power"
STREAMING_ALLOWANCE_ISSUE_ID = f"streaming_allowance_{VIN}"


async def _async_update_live_status(hass: HomeAssistant) -> None:
    """Ask for a live status update, as a user would."""
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: LIVE_STATUS_ENTITY_ID},
        blocking=True,
    )


ERRORS = [
    (InvalidToken, ConfigEntryState.SETUP_ERROR),
    (LoginRequired, ConfigEntryState.SETUP_ERROR),
    (SubscriptionRequired, ConfigEntryState.SETUP_ERROR),
    (TeslaFleetError, ConfigEntryState.SETUP_RETRY),
]

CONNECTION_ERRORS = [
    pytest.param(
        ClientConnectionError(), ConfigEntryState.SETUP_RETRY, id="connection_error"
    ),
    pytest.param(TimeoutError(), ConfigEntryState.SETUP_RETRY, id="timeout"),
]

# Errors about the sign-in, the account or the connection rather than one energy site.
ENERGY_ACCOUNT_ERRORS = [
    (InvalidToken, ConfigEntryState.SETUP_ERROR),
    (LoginRequired, ConfigEntryState.SETUP_ERROR),
    (SubscriptionRequired, ConfigEntryState.SETUP_ERROR),
    (OAuthExpired, ConfigEntryState.SETUP_RETRY),
    (InsufficientCredits, ConfigEntryState.SETUP_RETRY),
    (RateLimited, ConfigEntryState.SETUP_RETRY),
    *CONNECTION_ERRORS,
]

VEHICLE_ERRORS = [
    *ERRORS,
    (InsufficientCredits, ConfigEntryState.SETUP_RETRY),
    (Forbidden, ConfigEntryState.SETUP_RETRY),
]


def _reauth_started(hass: HomeAssistant) -> bool:
    """Return whether the user is being asked to sign in again."""
    return any(
        flow["context"]["source"] == SOURCE_REAUTH
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    )


async def test_load_unload(hass: HomeAssistant) -> None:
    """Test load and unload."""

    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert isinstance(entry.runtime_data, TeslemetryData)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not hasattr(entry, "runtime_data")


@pytest.mark.parametrize(("side_effect", "state"), [*ERRORS, *CONNECTION_ERRORS])
async def test_init_error(
    hass: HomeAssistant,
    mock_products: AsyncMock,
    side_effect: BaseException,
    state: ConfigEntryState,
) -> None:
    """Test init with errors."""

    mock_products.side_effect = side_effect
    entry = await setup_platform(hass)
    assert entry.state is state


# Test devices
async def test_devices(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, snapshot: SnapshotAssertion
) -> None:
    """Test device registry."""
    entry = await setup_platform(hass)
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)

    for device in devices:
        assert device == snapshot(name=f"{device.identifiers}")


@pytest.mark.parametrize(("side_effect", "state"), VEHICLE_ERRORS)
async def test_vehicle_refresh_error(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    side_effect: TeslaFleetError,
    state: ConfigEntryState,
    mock_legacy: AsyncMock,
) -> None:
    """Test coordinator refresh with an error."""
    mock_vehicle_data.side_effect = side_effect
    entry = await setup_platform(hass)
    assert entry.state is state


# Test Energy Live Coordinator
@pytest.mark.parametrize(("side_effect", "state"), ENERGY_ACCOUNT_ERRORS)
async def test_energy_live_refresh_error(
    hass: HomeAssistant,
    mock_live_status: AsyncMock,
    side_effect: BaseException,
    state: ConfigEntryState,
) -> None:
    """Test an account-wide live status error fails setup, or asks to sign in."""
    mock_live_status.side_effect = side_effect
    entry = await setup_platform(hass)
    assert entry.state is state
    assert _reauth_started(hass) is (state is ConfigEntryState.SETUP_ERROR)


async def test_stream_config_error(
    hass: HomeAssistant,
    mock_stream_get_config: AsyncMock,
) -> None:
    """Test a failed stream config fetch does not block setup."""
    mock_stream_get_config.side_effect = ClientResponseError(
        request_info=MagicMock(), history=(), status=503
    )
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED


# Test Energy Site Coordinator
@pytest.mark.parametrize(("side_effect", "state"), ENERGY_ACCOUNT_ERRORS)
async def test_energy_site_refresh_error(
    hass: HomeAssistant,
    mock_site_info: AsyncMock,
    side_effect: BaseException,
    state: ConfigEntryState,
) -> None:
    """Test an account-wide site info error fails setup, or asks to sign in."""
    mock_site_info.side_effect = side_effect
    entry = await setup_platform(hass)
    assert entry.state is state
    assert _reauth_started(hass) is (state is ConfigEntryState.SETUP_ERROR)


@pytest.mark.usefixtures("mock_energy_only")
async def test_only_energy_site_failing_retries_setup(
    hass: HomeAssistant, mock_site_info: AsyncMock
) -> None:
    """Test setup is retried when the failing energy site is all there is to load."""
    mock_site_info.side_effect = BadGateway
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize("failing_read", ["site_info", "live_status"])
async def test_one_energy_site_failing(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_products: AsyncMock,
    mock_metadata: AsyncMock,
    freezer: FrozenDateTimeFactory,
    failing_read: str,
) -> None:
    """Test one failing energy site is retried alone while the rest is loaded."""
    products = deepcopy(PRODUCTS)
    second_site = deepcopy(PRODUCTS_ENERGY["response"][0])
    second_site["energy_site_id"] = 654321
    second_site["site_name"] = "Second Site"
    del second_site["components"]["wall_connectors"]
    products["response"].append(second_site)
    metadata = deepcopy(METADATA)
    metadata["energy_sites"]["654321"] = {"access": True, "name": "Second Site"}
    mock_products.return_value = products
    mock_metadata.return_value = metadata

    failing = False
    reads: list[tuple[str, int]] = []

    def answer(site: EnergySite, read: str, response: JsonObjectType) -> JsonObjectType:
        reads.append((read, site.energy_site_id))
        if failing and read == failing_read and site.energy_site_id == SITE_ID:
            raise BadGateway
        return response

    async def site_info(site: EnergySite) -> JsonObjectType:
        response = deepcopy(SITE_INFO)
        if site.energy_site_id != SITE_ID:
            del response["response"]["components"]["wall_connectors"]
        return answer(site, "site_info", response)

    async def live_status(site: EnergySite) -> JsonObjectType:
        response = deepcopy(LIVE_STATUS)
        if site.energy_site_id != SITE_ID:
            del response["response"]["wall_connectors"]
        return answer(site, "live_status", response)

    def registered() -> tuple[set[str], set[str]]:
        return (
            {
                identifier
                for device in dr.async_entries_for_config_entry(
                    device_registry, entry.entry_id
                )
                for _, identifier in device.identifiers
            },
            {
                entity.entity_id
                for entity in er.async_entries_for_config_entry(
                    entity_registry, entry.entry_id
                )
            },
        )

    with (
        patch("tesla_fleet_api.tesla.energysite.EnergySite.site_info", new=site_info),
        patch(
            "tesla_fleet_api.tesla.energysite.EnergySite.live_status", new=live_status
        ),
    ):
        entry = await setup_platform(hass)
        # A battery unit of a paired gateway, which the product list does not name.
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, f"{SITE_ID}-TG123456789012")},
            manufacturer="Tesla",
            name="Powerwall",
            via_device_id=device_registry.async_get_device_by_identifier(
                (DOMAIN, str(SITE_ID)), entry.entry_id
            ).id,
        )
        before = registered()

        failing = True
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        assert hass.states.get("lock.test_lock").state != STATE_UNAVAILABLE
        assert hass.states.get("sensor.second_site_battery_power").state == "5.06"
        assert hass.states.get(LIVE_STATUS_ENTITY_ID).state == STATE_UNAVAILABLE
        assert registered() == before

        # Only the failing site is read again, and nothing is reloaded for it.
        reads.clear()
        mock_products.reset_mock()
        freezer.tick(ENERGY_SITE_RETRY_MIN)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert (failing_read, SITE_ID) in reads
        assert {site_id for _, site_id in reads} == {SITE_ID}
        mock_products.assert_not_called()
        assert hass.states.get(LIVE_STATUS_ENTITY_ID).state == STATE_UNAVAILABLE

        failing = False
        freezer.tick(ENERGY_SITE_RETRY_MIN * 2)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert entry.state is ConfigEntryState.LOADED
        assert hass.states.get(LIVE_STATUS_ENTITY_ID).state == "5.06"


@pytest.mark.parametrize("polling_disabled", [False, True])
async def test_energy_site_retry_backoff(
    hass: HomeAssistant,
    mock_site_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
    polling_disabled: bool,
) -> None:
    """Test the retry starts at 5 seconds and slows to 10 minutes, polling on or off."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=polling_disabled)
    mock_site_info.side_effect = BadGateway
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    async def wait(seconds: int) -> None:
        freezer.tick(seconds)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    for delay in (5, 10, 20, 40, 80, 160, 320, 600, 600):
        mock_site_info.reset_mock()
        await wait(delay - 1)
        mock_site_info.assert_not_called()
        await wait(1)
        mock_site_info.assert_called_once()

    mock_site_info.side_effect = None
    await wait(600)
    assert hass.states.get(LIVE_STATUS_ENTITY_ID).state == "5.06"


@pytest.mark.parametrize(
    ("after", "wait"),
    [
        pytest.param(900, 900, id="requested"),
        pytest.param(172800, 86400, id="capped_at_one_day"),
    ],
)
async def test_energy_site_retry_after(
    hass: HomeAssistant,
    mock_site_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
    after: int,
    wait: int,
) -> None:
    """Test a wait the API asks for delays the first retry and the ones after it."""
    mock_site_info.side_effect = ServiceUnavailable(data={"after": after})
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    for _ in range(2):
        mock_site_info.reset_mock()
        freezer.tick(wait - 1)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        mock_site_info.assert_not_called()
        freezer.tick(1)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        mock_site_info.assert_called_once()


async def test_energy_site_retry_stops_on_unload(
    hass: HomeAssistant,
    mock_site_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a read that succeeds after the entry is unloaded does not load it again."""
    mock_site_info.side_effect = BadGateway
    entry = await setup_platform(hass)

    async def unload_during_read() -> JsonObjectType:
        assert await hass.config_entries.async_unload(entry.entry_id)
        return deepcopy(SITE_INFO)

    mock_site_info.side_effect = unload_during_read
    freezer.tick(ENERGY_SITE_RETRY_MIN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.fixture
def bluetooth_vehicle() -> Generator[AsyncMock]:
    """Return the Bluetooth backend of a paired vehicle, loaded without platforms."""
    vehicle = AsyncMock(spec=VehicleBluetooth)
    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = vehicle
        yield vehicle


async def test_energy_site_retry_during_unload(
    hass: HomeAssistant,
    mock_site_info: AsyncMock,
    bluetooth_vehicle: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a read that succeeds while the entry unloads does not load it again."""
    mock_site_info.side_effect = BadGateway
    reading = asyncio.Event()
    disconnecting = asyncio.Event()
    site_read = asyncio.Event()

    async def disconnect() -> None:
        disconnecting.set()
        await site_read.wait()

    async def site_info() -> JsonObjectType:
        reading.set()
        await disconnecting.wait()
        site_read.set()
        return deepcopy(SITE_INFO)

    bluetooth_vehicle.disconnect = disconnect
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    mock_site_info.side_effect = site_info
    freezer.tick(ENERGY_SITE_RETRY_MIN)
    async_fire_time_changed(hass)
    await reading.wait()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert site_read.is_set()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_energy_sites_recovering_together_reload_once(
    hass: HomeAssistant,
    mock_products: AsyncMock,
    mock_metadata: AsyncMock,
    mock_site_info: AsyncMock,
    bluetooth_vehicle: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a site read again while another's recovery reloads adds no reload."""
    products = deepcopy(PRODUCTS)
    second_site = deepcopy(PRODUCTS_ENERGY["response"][0])
    second_site["energy_site_id"] = 654321
    products["response"].append(second_site)
    metadata = deepcopy(METADATA)
    metadata["energy_sites"]["654321"] = {"access": True, "name": "Second Site"}
    mock_products.return_value = products
    mock_metadata.return_value = metadata
    mock_site_info.side_effect = BadGateway

    disconnecting = asyncio.Event()
    second_site_read = asyncio.Event()

    async def disconnect() -> None:
        disconnecting.set()
        await second_site_read.wait()

    async def site_info(site: EnergySite) -> JsonObjectType:
        if site.energy_site_id != SITE_ID:
            await disconnecting.wait()
            second_site_read.set()
        return deepcopy(SITE_INFO)

    bluetooth_vehicle.disconnect = disconnect
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    mock_products.reset_mock()
    with patch("tesla_fleet_api.tesla.energysite.EnergySite.site_info", new=site_info):
        freezer.tick(ENERGY_SITE_RETRY_MIN)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert second_site_read.is_set()
    assert entry.state is ConfigEntryState.LOADED
    # Setup reads the product list once, so one call is one reload.
    mock_products.assert_called_once()


@pytest.mark.parametrize(
    ("failing_read", "side_effect", "reauth", "later_reads"),
    [
        pytest.param("mock_site_info", LoginRequired(), True, 0, id="sign_in_rejected"),
        pytest.param(
            "mock_live_status",
            OAuth2TokenRequestReauthError(
                request_info=MagicMock(), status=400, domain=DOMAIN
            ),
            True,
            0,
            id="token_revoked",
        ),
        pytest.param(
            "mock_live_status", Forbidden(), True, 0, id="live_status_refused"
        ),
        pytest.param("mock_site_info", Forbidden(), False, 1, id="site_info_refused"),
    ],
)
async def test_energy_site_retry_reauth(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    mock_live_status: AsyncMock,
    mock_site_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
    failing_read: str,
    side_effect: Exception,
    reauth: bool,
    later_reads: int,
) -> None:
    """Test a failed sign-in on a retry starts reauth and stops the retries."""
    mock_site_info.side_effect = BadGateway
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert not _reauth_started(hass)

    request.getfixturevalue(failing_read).side_effect = side_effect
    freezer.tick(ENERGY_SITE_RETRY_MIN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _reauth_started(hass) is reauth

    mock_live_status.reset_mock()
    freezer.tick(ENERGY_SITE_RETRY_MIN * 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_live_status.call_count == later_reads


@pytest.mark.parametrize(
    "issue_id",
    [
        gateway_issue_id,
        energy_site_not_paired_issue_id,
        remote_services_disabled_issue_id,
    ],
    ids=["gateway_not_found", "not_paired", "remote_services_disabled"],
)
async def test_failing_energy_site_keeps_repairs(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_live_status: AsyncMock,
    issue_id: Callable[[str, int], str],
) -> None:
    """Test the repairs of an energy site that cannot be read are kept."""
    entry = await setup_platform(hass)
    _create_gateway_issue(
        hass,
        SITE_ID,
        entry.entry_id,
        entry.entry_id,
        issue_id=issue_id(entry.entry_id, SITE_ID),
    )

    mock_live_status.side_effect = BadGateway
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id(entry.entry_id, SITE_ID))


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_vehicle_stream(
    hass: HomeAssistant,
    mock_add_listener: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test vehicle stream events."""

    await setup_platform(hass, [Platform.BINARY_SENSOR])
    mock_add_listener.assert_called()

    state = hass.states.get("binary_sensor.test_status")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "vehicle_data": VEHICLE_DATA_ALT["response"],
            "state": "online",
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.test_status")
    assert state is not None
    assert state.state == STATE_ON

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "state": "offline",
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.test_status")
    assert state is not None
    assert state.state == STATE_OFF


async def test_vehicle_asleep_polling(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
) -> None:
    """Polling an offline/asleep vehicle loads and reports disconnected."""

    mock_vehicle_data.return_value = VEHICLE_DATA_ASLEEP
    entry = await setup_platform(hass, [Platform.BINARY_SENSOR])

    assert entry.state is ConfigEntryState.LOADED

    state = hass.states.get("binary_sensor.test_status")
    assert state is not None
    assert state.state == STATE_OFF


async def test_no_live_status(
    hass: HomeAssistant,
    mock_live_status: AsyncMock,
) -> None:
    """Test coordinator refresh with an error."""
    mock_live_status.side_effect = AsyncMock({"response": ""})
    await setup_platform(hass)

    assert hass.states.get("sensor.energy_site_grid_power") is None


async def test_modern_no_poll(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    mock_products: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that modern vehicles do not poll vehicle_data."""

    mock_products.return_value = PRODUCTS_MODERN
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert mock_vehicle_data.called is False
    freezer.tick(VEHICLE_INTERVAL)
    assert mock_vehicle_data.called is False
    freezer.tick(VEHICLE_INTERVAL)
    assert mock_vehicle_data.called is False


async def test_stale_device_removal(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_products: AsyncMock,
) -> None:
    """Test removal of stale devices."""

    # Setup the entry first to get a valid config_entry_id
    entry = await setup_platform(hass)

    # Create a device that should be removed (with the valid entry_id)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "stale-vin")},
        manufacturer="Tesla",
        name="Stale Vehicle",
    )

    # Verify the stale device exists
    pre_devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    stale_identifiers = {
        identifier for device in pre_devices for identifier in device.identifiers
    }
    assert (DOMAIN, "stale-vin") in stale_identifiers

    # Update products with an empty response (no devices) and reload entry
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.products",
        return_value={"response": []},
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

        # Get updated devices after reload
        post_devices = dr.async_entries_for_config_entry(
            device_registry, entry.entry_id
        )
        post_identifiers = {
            identifier for device in post_devices for identifier in device.identifiers
        }

        # Verify the stale device has been removed
        assert (DOMAIN, "stale-vin") not in post_identifiers

        # Verify the device itself has been completely removed from the registry
        # since it had no other config entries
        updated_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, "stale-vin"), entry.entry_id
        )
        assert updated_device is None


async def test_skipped_energy_site_is_removed_as_stale_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test skipped energy sites do not block stale device removal."""
    entry = await setup_platform(hass)

    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "98765")},
        manufacturer="Tesla",
        name="Skipped Energy Site",
    )

    refreshed_metadata = deepcopy(METADATA)
    refreshed_metadata["energy_sites"]["98765"] = {
        "access": True,
        "name": "Skipped Energy Site",
    }

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=refreshed_metadata,
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    updated_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "98765"), entry.entry_id
    )
    assert updated_device is None


async def test_device_retention_during_reload(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_products: AsyncMock,
) -> None:
    """Test that valid devices are retained during a config entry reload."""
    # Setup entry with normal devices
    entry = await setup_platform(hass)

    # Get initial device count and identifiers
    pre_devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    pre_count = len(pre_devices)
    pre_identifiers = {
        identifier for device in pre_devices for identifier in device.identifiers
    }

    # Make sure we have some devices
    assert pre_count > 0

    # Save the original identifiers to compare after reload
    original_identifiers = pre_identifiers.copy()

    # Reload the config entry with the same products data
    # The mock_products fixture will return the same data as during setup
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    # Verify device count and identifiers after reload match pre-reload
    post_devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    post_count = len(post_devices)
    post_identifiers = {
        identifier for device in post_devices for identifier in device.identifiers
    }

    # Since the products data didn't change, we should have the same devices
    assert post_count == pre_count
    assert post_identifiers == original_identifiers


async def test_migrate_from_version_1_success(hass: HomeAssistant) -> None:
    """Test successful config migration from version 1."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=UNIQUE_ID,
        data=CONFIG_V1,
    )

    # Mock the migrate token endpoint response
    with patch(
        "homeassistant.components.teslemetry.Teslemetry.migrate_to_oauth",
        new_callable=AsyncMock,
    ) as mock_migrate:
        mock_migrate.return_value = {
            "token": {
                "access_token": "migrated_token",
                "token_type": "Bearer",
                "refresh_token": "migrated_refresh_token",
                "expires_in": 3600,
                "expires_at": time.time() + 3600,
            }
        }

        mock_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

        mock_migrate.assert_called_once_with(CLIENT_ID, hass.config.location_name)

    assert mock_entry is not None
    assert mock_entry.version == 2
    # Verify data was converted to OAuth format
    assert "token" in mock_entry.data
    assert mock_entry.data["token"]["access_token"] == "migrated_token"
    assert mock_entry.data["token"]["refresh_token"] == "migrated_refresh_token"
    # Verify auth_implementation was added for OAuth2 flow compatibility
    assert mock_entry.data["auth_implementation"] == DOMAIN
    assert mock_entry.state is ConfigEntryState.LOADED


async def test_migrate_from_version_1_token_endpoint_error(hass: HomeAssistant) -> None:
    """Test config migration handles token endpoint errors."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=UNIQUE_ID,
        data=CONFIG_V1,
    )

    # Mock the migrate token endpoint to raise an HTTP error
    with patch(
        "homeassistant.components.teslemetry.Teslemetry.migrate_to_oauth",
        new_callable=AsyncMock,
    ) as mock_migrate:
        mock_migrate.side_effect = ClientResponseError(
            request_info=MagicMock(), history=(), status=400
        )

        mock_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

        mock_migrate.assert_called_once_with(CLIENT_ID, hass.config.location_name)

    entry = hass.config_entries.async_get_entry(mock_entry.entry_id)
    assert entry is not None
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert entry.version == 1  # Version should remain unchanged on migration failure


async def test_migrate_version_2_no_migration_needed(hass: HomeAssistant) -> None:
    """Test that version 2 entries don't need migration."""
    oauth_config = {
        "auth_implementation": DOMAIN,
        "token": {
            "access_token": "existing_oauth_token",
            "token_type": "Bearer",
            "refresh_token": "existing_refresh_token",
            "expires_in": 3600,
            "expires_at": 1234567890,
        },
    }

    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,  # Already current version
        unique_id=UNIQUE_ID,
        data=oauth_config,
    )

    # Should not call the migrate endpoint since already version 2
    with patch(
        "homeassistant.components.teslemetry.Teslemetry.migrate_to_oauth",
        new_callable=AsyncMock,
    ) as mock_migrate:
        mock_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

        # Migration should not be called
        mock_migrate.assert_not_called()

    entry = hass.config_entries.async_get_entry(mock_entry.entry_id)
    assert entry is not None
    assert entry.version == 2
    # Verify data was not modified
    assert entry.data == oauth_config
    assert entry.state is ConfigEntryState.LOADED


async def test_migrate_from_future_version_fails(hass: HomeAssistant) -> None:
    """Test migration fails for future versions."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,  # Future version
        unique_id=UNIQUE_ID,
        data={
            "token": {
                "access_token": "future_token",
                "token_type": "Bearer",
                "refresh_token": "future_refresh_token",
                "expires_in": 3600,
            }
        },
    )

    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(mock_entry.entry_id)
    assert entry is not None
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert entry.version == 3  # Version should remain unchanged


async def test_oauth_implementation_not_available(hass: HomeAssistant) -> None:
    """Test that missing OAuth implementation triggers reauth."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=UNIQUE_ID,
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "test_access_token",
                "refresh_token": "test_refresh_token",
                "expires_at": int(time.time()) + 3600,
            },
        },
    )
    mock_entry.add_to_hass(hass)

    # Mock the implementation lookup to raise ValueError
    with patch(
        "homeassistant.components.teslemetry.async_get_config_entry_implementation",
        side_effect=ValueError("Implementation not available"),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(mock_entry.entry_id)
    assert entry is not None
    # Should trigger reauth, not just fail silently
    assert entry.state is ConfigEntryState.SETUP_ERROR


RETRY_EXCEPTIONS = [
    (RateLimited(data={"after": 5}), 5.0),
    (InvalidResponse(), 10.0),
]


@pytest.mark.parametrize(("exception", "expected_retry_after"), RETRY_EXCEPTIONS)
@pytest.mark.usefixtures("mock_energy_only")
async def test_site_info_retry_exceptions(
    hass: HomeAssistant,
    mock_site_info: AsyncMock,
    exception: TeslaFleetError,
    expected_retry_after: float,
) -> None:
    """Test UpdateFailed with retry_after for site info coordinator."""
    mock_site_info.side_effect = exception
    entry = await setup_platform(hass)
    # Retry exceptions during first refresh cause setup retry
    assert entry.state is ConfigEntryState.SETUP_RETRY
    # API should only be called once (no manual retries)
    assert mock_site_info.call_count == 1


@pytest.mark.parametrize(("exception", "expected_retry_after"), RETRY_EXCEPTIONS)
async def test_vehicle_data_retry_exceptions(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
    exception: TeslaFleetError,
    expected_retry_after: float,
) -> None:
    """Test UpdateFailed with retry_after for vehicle data coordinator."""
    mock_vehicle_data.side_effect = exception
    entry = await setup_platform(hass)
    # Retry exceptions during first refresh cause setup retry
    assert entry.state is ConfigEntryState.SETUP_RETRY
    # API should only be called once (no manual retries)
    assert mock_vehicle_data.call_count == 1


@pytest.mark.parametrize(("exception", "expected_retry_after"), RETRY_EXCEPTIONS)
async def test_live_status_coordinator_retry_exceptions(
    hass: HomeAssistant,
    mock_live_status: AsyncMock,
    exception: TeslaFleetError,
    expected_retry_after: float,
) -> None:
    """Test live status coordinator raises UpdateFailed with retry_after."""
    call_count = 0

    def live_status_side_effect():
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return deepcopy(LIVE_STATUS)  # Initial call succeeds
        if call_count == 2:
            raise exception  # Second call raises exception
        return deepcopy(LIVE_STATUS)  # Subsequent calls succeed

    mock_live_status.side_effect = live_status_side_effect

    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert call_count == 1

    # The recovery/manual REST path still raises the exception
    await _async_update_live_status(hass)
    await hass.async_block_till_done()

    # API was called exactly once for this refresh (no manual retry loop)
    assert call_count == 2
    # Entry stays loaded - UpdateFailed with retry_after doesn't break the entry
    assert entry.state is ConfigEntryState.LOADED


async def test_live_status_auth_error(
    hass: HomeAssistant,
) -> None:
    """Test live status coordinator handles auth errors."""
    call_count = 0

    def live_status_side_effect():
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return deepcopy(LIVE_STATUS)
        raise InvalidToken

    with patch(
        "tesla_fleet_api.tesla.energysite.EnergySite.live_status",
        side_effect=live_status_side_effect,
    ):
        entry = await setup_platform(hass)
        assert entry.state is ConfigEntryState.LOADED

        # The recovery/manual REST path surfaces the auth error
        await _async_update_live_status(hass)
        await hass.async_block_till_done()

        # An auth error fails the live update
        assert entry.state is ConfigEntryState.LOADED
        live_coordinator = entry.runtime_data.energysites[0].live_coordinator
        assert not live_coordinator.last_update_success


async def test_live_status_generic_error(
    hass: HomeAssistant,
) -> None:
    """Test live status coordinator handles generic TeslaFleetError."""
    call_count = 0

    def live_status_side_effect():
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return deepcopy(LIVE_STATUS)
        raise TeslaFleetError

    with patch(
        "tesla_fleet_api.tesla.energysite.EnergySite.live_status",
        side_effect=live_status_side_effect,
    ):
        entry = await setup_platform(hass)
        assert entry.state is ConfigEntryState.LOADED

        # The recovery/manual REST path surfaces the error
        await _async_update_live_status(hass)
        await hass.async_block_till_done()

        # Entry stays loaded but coordinator will have failed
        assert entry.state is ConfigEntryState.LOADED
        live_coordinator = entry.runtime_data.energysites[0].live_coordinator
        assert not live_coordinator.last_update_success


async def test_missing_token_data(hass: HomeAssistant) -> None:
    """Test that missing token data in config entry triggers auth failure."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=UNIQUE_ID,
        data={
            "auth_implementation": DOMAIN,
            # token is intentionally missing
        },
    )
    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(mock_entry.entry_id)
    assert entry is not None
    assert entry.state is ConfigEntryState.SETUP_ERROR


@pytest.fixture
def config_refused_listeners() -> Generator[list[Callable[[str, str | None], None]]]:
    """Capture the registered streaming config refused listeners."""
    listeners: list[Callable[[str, str | None], None]] = []

    def listen(callback: Callable[[str, str | None], None]) -> Callable[[], None]:
        listeners.append(callback)
        return lambda: listeners.remove(callback)

    with patch(
        "teslemetry_stream.TeslemetryStreamVehicle.listen_config_refused",
        side_effect=listen,
    ):
        yield listeners


@pytest.mark.parametrize(
    ("display_name", "vehicle_name"),
    [
        pytest.param("Test", "Test", id="named"),
        pytest.param(None, VIN, id="unnamed"),
    ],
)
async def test_streaming_allowance_repair(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_products: AsyncMock,
    config_refused_listeners: list[Callable[[str, str | None], None]],
    display_name: str | None,
    vehicle_name: str,
) -> None:
    """Test a refusal over the streaming allowance raises a repair for the vehicle."""
    products = deepcopy(PRODUCTS)
    products["response"][0]["display_name"] = display_name
    mock_products.return_value = products
    await setup_platform(hass)

    assert issue_registry.async_get_issue(DOMAIN, STREAMING_ALLOWANCE_ISSUE_ID) is None

    config_refused_listeners[0](
        "streaming_allowance_exceeded",
        "This streaming configuration uses 120.5% of the base plan's streaming allowance.",
    )

    issue = issue_registry.async_get_issue(DOMAIN, STREAMING_ALLOWANCE_ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "streaming_allowance"
    assert issue.translation_placeholders == {"vehicle": vehicle_name}
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert not issue.is_persistent
    assert (
        issue.learn_more_url == f"https://teslemetry.com/console/vehicle/{VIN}/fields"
    )


async def test_config_refused_other_error_no_repair(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    config_refused_listeners: list[Callable[[str, str | None], None]],
) -> None:
    """Test a refusal for another reason raises no repair."""
    await setup_platform(hass)

    config_refused_listeners[0]("invalid_field", None)

    assert issue_registry.async_get_issue(DOMAIN, STREAMING_ALLOWANCE_ISSUE_ID) is None


async def test_streaming_allowance_repair_cleared_on_reload(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    config_refused_listeners: list[Callable[[str, str | None], None]],
) -> None:
    """Test setup clears the repair, including one for a vehicle no longer set up."""
    entry = await setup_platform(hass)
    config_refused_listeners[0]("streaming_allowance_exceeded", None)
    ir.async_create_issue(
        hass,
        DOMAIN,
        "streaming_allowance_LRW3F7EK4NC799999",
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="streaming_allowance",
        translation_placeholders={"vehicle": "Gone"},
    )

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, STREAMING_ALLOWANCE_ISSUE_ID) is None
    assert (
        issue_registry.async_get_issue(DOMAIN, "streaming_allowance_LRW3F7EK4NC799999")
        is None
    )
    # The unload removed the first listener, so only the reloaded one remains.
    assert len(config_refused_listeners) == 1


async def test_vehicle_streaming_version_update(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test vehicle sw_version is updated when streaming reports new version."""
    # Track listen_Version calls
    version_listeners: list = []

    def mock_listen_version(callback):
        version_listeners.append(callback)
        return lambda: None  # Return unsubscribe function

    with patch(
        "teslemetry_stream.TeslemetryStreamVehicle.listen_Version",
        side_effect=mock_listen_version,
    ):
        entry = await setup_platform(hass)
        assert entry.state is ConfigEntryState.LOADED

    # Check initial device sw_version
    vin = "LRW3F7EK4NC700000"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, vin), entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "2026.0.0"

    # Simulate streaming version update
    assert len(version_listeners) > 0
    version_listeners[0]("2026.1.0 abc123")
    await hass.async_block_till_done()

    # Check device sw_version was updated (build hash removed)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, vin), entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "2026.1.0"


async def test_vehicle_streaming_version_update_ignores_none(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test vehicle sw_version is not updated when streaming reports None."""
    version_listeners: list = []

    def mock_listen_version(callback):
        version_listeners.append(callback)
        return lambda: None

    with patch(
        "teslemetry_stream.TeslemetryStreamVehicle.listen_Version",
        side_effect=mock_listen_version,
    ):
        entry = await setup_platform(hass)
        assert entry.state is ConfigEntryState.LOADED

    vin = "LRW3F7EK4NC700000"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, vin), entry.entry_id
    )
    assert device is not None
    original_version = device.sw_version

    # Simulate streaming version update with None
    assert len(version_listeners) > 0
    version_listeners[0](None)
    await hass.async_block_till_done()

    # Check device sw_version was not changed
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, vin), entry.entry_id
    )
    assert device is not None
    assert device.sw_version == original_version


async def test_vehicle_polling_version_update(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test vehicle sw_version updates when polling coordinator refreshes."""
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    vin = "LRW3F7EK4NC700000"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, vin), entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "2026.0.0"

    # Update mock to return new version on next poll
    updated_vehicle_data = deepcopy(VEHICLE_DATA)
    updated_vehicle_data["response"]["vehicle_state"]["car_version"] = "2026.2.0 def456"
    mock_vehicle_data.return_value = updated_vehicle_data

    # Trigger coordinator refresh
    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Check device sw_version was updated (build hash removed)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, vin), entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "2026.2.0"


@pytest.mark.usefixtures("mock_legacy")
async def test_polling_vehicle_skips_stream_setup(
    hass: HomeAssistant,
    mock_stream_get_config: AsyncMock,
    mock_stream_update_config: AsyncMock,
) -> None:
    """A polling vehicle never reads or changes its streaming config."""
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    mock_stream_get_config.assert_not_called()
    mock_stream_update_config.assert_not_called()


@pytest.mark.parametrize(
    ("keep_one_enabled", "expected_polled"),
    [
        (False, False),
        (True, True),
    ],
    ids=["all_disabled", "one_enabled"],
)
async def test_vehicle_polling_stops_when_all_entities_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
    freezer: FrozenDateTimeFactory,
    keep_one_enabled: bool,
    expected_polled: bool,
) -> None:
    """Test the vehicle coordinator stops polling once every entity is disabled."""
    vin = "LRW3F7EK4NC700000"
    entry = await setup_platform(hass, [Platform.SENSOR])

    vehicle_entities = [
        entity
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if entity.unique_id.startswith(vin)
    ]
    keep = {vehicle_entities[0].unique_id} if keep_one_enabled else set()
    for entity in vehicle_entities:
        if entity.unique_id not in keep:
            entity_registry.async_update_entity(
                entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )

    # Flush the debounced reload that disabling entities schedules.
    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # A scheduled poll only fires while the coordinator still has a listener.
    mock_vehicle_data.reset_mock()
    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (mock_vehicle_data.call_count > 0) is expected_polled


@pytest.mark.parametrize(
    ("polling", "has_polling_only"),
    [
        (True, True),
        (None, True),
        (False, False),
    ],
    ids=["polling", "unknown_polling", "streaming"],
)
async def test_polling_only_entities_require_metadata(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_metadata: AsyncMock,
    polling: bool | None,
    has_polling_only: bool,
) -> None:
    """Create a polling-only entity unless the vehicle is explicitly stream-only.

    A null polling flag is unknown, not stream-only, so its entities are kept.
    """
    vin = "LRW3F7EK4NC700000"
    metadata = deepcopy(METADATA)
    metadata["vehicles"][vin]["polling"] = polling
    mock_metadata.return_value = metadata

    entry = await setup_platform(hass, [Platform.BINARY_SENSOR])

    # is_user_present is a polling-only binary sensor (no streaming source).
    assert (
        entity_registry.async_get_entity_id(
            Platform.BINARY_SENSOR, DOMAIN, f"{vin}-vehicle_state_is_user_present"
        )
        is not None
    ) is has_polling_only
    # A feature with a streaming source exists regardless of the polling flags.
    assert (
        entity_registry.async_get_entity_id(
            Platform.BINARY_SENSOR, DOMAIN, f"{vin}-state"
        )
        is not None
    )
    assert entry.state is ConfigEntryState.LOADED


async def test_streaming_vehicle_coordinator_never_polls(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A plain streaming vehicle is never polled."""
    await setup_platform(hass, [Platform.BINARY_SENSOR])

    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_vehicle_data.call_count == 0


async def test_stale_polling_only_entity_removed_on_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Prune a polling-only entity when its vehicle no longer qualifies."""
    vin = "LRW3F7EK4NC700000"
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    # Left over from before the vehicle stopped qualifying for polling.
    stale = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{vin}-vehicle_state_is_user_present",
        config_entry=entry,
    )

    with patch(
        "homeassistant.components.teslemetry.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Default metadata is a plain streaming vehicle, which no longer qualifies.
    assert (
        entity_registry.async_get_entity_id(
            Platform.BINARY_SENSOR, DOMAIN, stale.unique_id
        )
        is None
    )


async def test_energy_site_version_update(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_add_listener: MagicMock,
) -> None:
    """Test energy site sw_version updates from a site_info stream event."""
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    site_id = "123456"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, site_id), entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "23.44.0 eb113390"

    # A slim site_info stream event carries the new version
    updated_site_info = deepcopy(SITE_INFO["response"])
    updated_site_info.pop("tariff_content_v2", None)
    updated_site_info["version"] = "24.1.0 abc123"
    mock_add_listener.send({"site_id": site_id, "site_info": updated_site_info})
    await hass.async_block_till_done()

    # Check device sw_version was updated
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, site_id), entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "24.1.0 abc123"


# Exception translation tests


async def test_live_status_auth_failed_forbidden(
    hass: HomeAssistant,
    mock_live_status: AsyncMock,
) -> None:
    """Test Forbidden exception during live_status triggers auth failure."""
    mock_live_status.side_effect = Forbidden
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.parametrize(
    "side_effect",
    [[deepcopy(LIVE_STATUS), TeslaFleetError]],
)
async def test_live_status_coordinator_refresh_error(
    hass: HomeAssistant,
    mock_live_status: AsyncMock,
    side_effect: list,
) -> None:
    """Test live status coordinator handles errors during refresh."""
    mock_live_status.side_effect = side_effect

    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    await _async_update_live_status(hass)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert not entry.runtime_data.energysites[0].live_coordinator.last_update_success


async def test_dynamic_device_discovery_triggers_reload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that metadata coordinator triggers reload when new vehicle is added."""
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    # Update metadata to include a new vehicle with access
    new_metadata = deepcopy(METADATA)
    new_metadata["vehicles"]["5YJ3E1EA1NF000001"] = {
        "proxy": True,
        "access": True,
        "polling": False,
        "firmware": "2026.0.0",
    }

    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.metadata",
            return_value=new_metadata,
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        # Advance time to trigger metadata coordinator refresh
        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # Verify reload was triggered due to new vehicle
    mock_reload.assert_called_once_with(entry.entry_id)


async def test_dynamic_device_discovery_no_reload_for_scope_only_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test metadata refresh does not reload when only scopes change."""
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.metadata",
            return_value=deepcopy(METADATA_NOSCOPE),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    mock_reload.assert_not_called()


async def test_dynamic_device_discovery_no_reload_without_changes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that metadata coordinator refresh without changes does not reload."""
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    # Patch to use the same metadata (no changes)
    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.metadata",
            return_value=deepcopy(METADATA),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        # Advance time to trigger metadata coordinator refresh
        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # Verify reload was NOT triggered since no subscription changes
    mock_reload.assert_not_called()


async def test_insufficient_credits_backs_off_polling(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
) -> None:
    """Running out of command credits should back off, not hammer the API every poll."""
    call_count = 0

    def vehicle_data_side_effect(**kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return deepcopy(VEHICLE_DATA)
        raise InsufficientCredits

    mock_vehicle_data.side_effect = vehicle_data_side_effect

    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert call_count == 1

    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert call_count == 2
    assert entry.state is ConfigEntryState.LOADED

    coordinator = entry.runtime_data.vehicles[0].coordinator
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.retry_after == INSUFFICIENT_CREDITS_RETRY_AFTER


async def test_vehicle_data_missing_scopes_repair(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
) -> None:
    """Missing scopes raise a repair that clears once vehicle data is readable."""
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED
    issue_id = f"missing_scopes_{entry.entry_id}"

    mock_vehicle_data.side_effect = Forbidden
    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.test_battery_level").state == STATE_UNAVAILABLE
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert (
        issue.learn_more_url == "https://teslemetry.com/login?prompt_missing_scopes=1"
    )

    mock_vehicle_data.side_effect = None
    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def _async_raise_credits_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> str:
    """Set up the entry and send a command rejected for credits."""
    entry = await setup_platform(hass, [Platform.BUTTON])
    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.flash_lights",
            side_effect=InsufficientCredits,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: ["button.test_flash_lights"]},
            blocking=True,
        )
    assert issue_registry.async_get_issue(
        DOMAIN, f"insufficient_credits_{entry.entry_id}"
    )
    return entry.entry_id


@pytest.mark.parametrize(
    ("credits", "cleared"),
    [
        pytest.param(
            {"type": "topup", "cost": -1000, "name": "topup", "balance": 1000},
            True,
            id="topup",
        ),
        pytest.param(
            {
                "type": "command",
                "cost": 1,
                "accounting": {
                    "quota_fraction_used": 0.001,
                    "quota_credits_used": 1,
                    "balance_credits_used": 0,
                },
                "name": "flash_lights",
                "balance": 0,
                "quota": {
                    "used": 500,
                    "fraction": 0.5,
                    "reset_at": "2026-11-01T00:00:00.000Z",
                    "anchor_day": 1,
                    "lifetime": 5000,
                },
            },
            True,
            id="quota_available",
        ),
        pytest.param(
            {
                "type": "command",
                "cost": 1,
                "accounting": {
                    "quota_fraction_used": 0,
                    "quota_credits_used": 0,
                    "balance_credits_used": 1,
                },
                "name": "flash_lights",
                "balance": 25,
            },
            False,
            id="balance_at_threshold",
        ),
        pytest.param(
            {
                "type": "command",
                "cost": 1,
                "accounting": {
                    "quota_fraction_used": 0.001,
                    "quota_credits_used": 1,
                    "balance_credits_used": 0,
                },
                "name": "flash_lights",
                "balance": 0,
                "quota": {
                    "used": 950,
                    "fraction": 0.95,
                    "reset_at": "2026-11-01T00:00:00.000Z",
                    "anchor_day": 1,
                    "lifetime": 5000,
                },
            },
            False,
            id="quota_at_threshold",
        ),
    ],
)
async def test_insufficient_credits_cleared_by_stream(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_add_listener: AsyncMock,
    credits: dict[str, object],
    cleared: bool,
) -> None:
    """Test a credits event deletes the repair only once credits are available."""
    entry_id = await _async_raise_credits_issue(hass, issue_registry)

    mock_add_listener.send(
        {"credits": credits, "createdAt": "2026-10-24T00:00:00.000Z"}
    )
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, f"insufficient_credits_{entry_id}")
    assert (issue is None) is cleared


async def test_insufficient_credits_kept_on_reload_deleted_on_remove(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test a reload keeps the repair, and removing the entry deletes it."""
    entry_id = await _async_raise_credits_issue(hass, issue_registry)
    issue_id = f"insufficient_credits_{entry_id}"

    assert await hass.config_entries.async_reload(entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    assert await hass.config_entries.async_remove(entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


def _oauth_session(hass: HomeAssistant, entry: MockConfigEntry) -> OAuth2Session:
    """Build an OAuth2Session for directly exercising _get_access_token."""
    return OAuth2Session(hass, entry, TeslemetryImplementation(hass, DOMAIN, CLIENT_ID))


async def test_get_access_token_dead_token_during_setup_triggers_auth_failed(
    hass: HomeAssistant,
) -> None:
    """A dead/revoked refresh token during setup must raise ConfigEntryAuthFailed."""
    mock_entry = mock_config_entry()
    mock_entry.add_to_hass(hass)
    mock_entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    session = _oauth_session(hass, mock_entry)

    with (
        patch.object(
            OAuth2Session,
            "async_ensure_token_valid",
            side_effect=OAuth2TokenRequestReauthError(
                request_info=MagicMock(), status=400, domain=DOMAIN
            ),
        ),
        pytest.raises(ConfigEntryAuthFailed),
    ):
        await _get_access_token(session)


async def test_get_access_token_rate_limited_during_setup_is_not_fatal(
    hass: HomeAssistant,
) -> None:
    """A 429 from the token endpoint during setup should back off, not be fatal."""
    mock_entry = mock_config_entry()
    mock_entry.add_to_hass(hass)
    mock_entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    session = _oauth_session(hass, mock_entry)

    with (
        patch.object(
            OAuth2Session,
            "async_ensure_token_valid",
            side_effect=OAuth2TokenRequestTransientError(
                request_info=MagicMock(), status=429, domain=DOMAIN
            ),
        ),
        pytest.raises(ConfigEntryNotReady),
    ):
        await _get_access_token(session)


async def test_get_access_token_dead_token_after_setup_starts_reauth(
    hass: HomeAssistant,
) -> None:
    """Test a token dying after setup (re)starts reauth without tearing down."""
    mock_entry = mock_config_entry()
    mock_entry.add_to_hass(hass)
    mock_entry.mock_state(hass, ConfigEntryState.LOADED)
    session = _oauth_session(hass, mock_entry)

    with (
        patch.object(
            OAuth2Session,
            "async_ensure_token_valid",
            side_effect=OAuth2TokenRequestReauthError(
                request_info=MagicMock(), status=400, domain=DOMAIN
            ),
        ),
        pytest.raises(OAuth2TokenRequestReauthError),
    ):
        await _get_access_token(session)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert any(
        flow["handler"] == DOMAIN and flow["context"].get("source") == "reauth"
        for flow in flows
    )


async def test_get_access_token_rate_limited_after_setup_is_not_fatal(
    hass: HomeAssistant,
) -> None:
    """A transient token-refresh error after setup must not force reauth."""
    mock_entry = mock_config_entry()
    mock_entry.add_to_hass(hass)
    mock_entry.mock_state(hass, ConfigEntryState.LOADED)
    session = _oauth_session(hass, mock_entry)

    with (
        patch.object(
            OAuth2Session,
            "async_ensure_token_valid",
            side_effect=OAuth2TokenRequestTransientError(
                request_info=MagicMock(), status=429, domain=DOMAIN
            ),
        ),
        pytest.raises(OAuth2TokenRequestTransientError),
    ):
        await _get_access_token(session)
    await hass.async_block_till_done()

    assert not hass.config_entries.flow.async_progress()


STREAM_TOKEN_REFRESH_CASES = [
    pytest.param({"status": HTTPStatus.OK}, None, False, id="refreshed_token_accepted"),
    pytest.param(
        {"status": HTTPStatus.BAD_REQUEST},
        TeslemetryStreamAuthenticationError,
        True,
        id="refresh_rejected",
    ),
    pytest.param(
        {"status": HTTPStatus.OK},
        TeslemetryStreamAuthenticationError,
        True,
        id="refreshed_token_rejected",
    ),
]

METADATA_TOKEN_REFRESH_CASES = [
    pytest.param(HTTPStatus.OK, METADATA, False, id="refreshed_token_accepted"),
    pytest.param(HTTPStatus.BAD_REQUEST, InvalidToken, True, id="refresh_rejected"),
    pytest.param(HTTPStatus.OK, InvalidToken, True, id="refreshed_token_rejected"),
]


def _reauth_started(hass: HomeAssistant) -> bool:
    """Return whether a Teslemetry reauth flow is in progress."""
    return any(
        flow["handler"] == DOMAIN and flow["context"].get("source") == "reauth"
        for flow in hass.config_entries.flow.async_progress()
    )


@pytest.mark.parametrize(
    ("token_reply", "second_listen", "reauth"), STREAM_TOKEN_REFRESH_CASES
)
async def test_stream_rejected_token_refreshes_before_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_token_response: dict[str, Any],
    mock_stream_listen: AsyncMock,
    token_reply: dict[str, HTTPStatus | Exception],
    second_listen: type[Exception] | None,
    reauth: bool,
) -> None:
    """Test a stream token rejection refreshes the token before starting reauth."""
    aioclient_mock.post(TOKEN_URL, json=mock_token_response, **token_reply)
    mock_stream_listen.side_effect = [
        TeslemetryStreamAuthenticationError,
        second_listen,
    ]

    entry = await setup_platform(hass)
    await hass.async_block_till_done()

    # The rejected token still looked valid, so the refresh had to be forced.
    assert aioclient_mock.call_count == 1
    assert _reauth_started(hass) is reauth
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "failed_reply",
    [
        pytest.param(
            {"status": HTTPStatus.INTERNAL_SERVER_ERROR}, id="refresh_unavailable"
        ),
        pytest.param({"exc": TimeoutError()}, id="refresh_timeout"),
    ],
)
async def test_stream_recovers_after_temporary_refresh_failure(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_token_response: dict[str, Any],
    failed_reply: dict[str, HTTPStatus | Exception],
) -> None:
    """Test the stream reconnect refreshes the token after a temporary failure."""
    aioclient_mock.post(TOKEN_URL, json=mock_token_response, **failed_reply)

    async def reject(stream: TeslemetryStream) -> None:
        raise TeslemetryStreamAuthenticationError

    async def reconnect(stream: TeslemetryStream) -> None:
        aioclient_mock.clear_requests()
        aioclient_mock.post(TOKEN_URL, json=mock_token_response)
        # Connecting fetches a token, which refreshes the expired one.
        await stream.headers()

    listens = iter([reject, reconnect])

    async def listen(stream: TeslemetryStream) -> None:
        await next(listens)(stream)

    with patch.object(TeslemetryStream, "listen", listen):
        entry = await setup_platform(hass)
        await hass.async_block_till_done()

    assert aioclient_mock.call_count == 1
    assert entry.data["token"]["access_token"] == mock_token_response["access_token"]
    assert not _reauth_started(hass)


async def test_stream_token_rejected_after_reconnect_refreshes_again(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_token_response: dict[str, Any],
    mock_stream_listen: AsyncMock,
    mock_add_connection_listener: MagicMock,
) -> None:
    """Test a refreshed token that connected gets its own refresh when rejected later."""
    aioclient_mock.post(TOKEN_URL, json=mock_token_response)

    def reject() -> None:
        raise TeslemetryStreamAuthenticationError

    def connect_then_reject() -> None:
        mock_add_connection_listener.send(True)
        raise TeslemetryStreamAuthenticationError

    def stay_connected() -> None:
        return

    listens = iter([reject, connect_then_reject, stay_connected])

    async def listen() -> None:
        next(listens)()

    mock_stream_listen.side_effect = listen

    await setup_platform(hass)
    await hass.async_block_till_done()

    assert aioclient_mock.call_count == 2
    assert not _reauth_started(hass)


@pytest.mark.parametrize(
    ("token_status", "second_response", "reauth"), METADATA_TOKEN_REFRESH_CASES
)
async def test_metadata_rejected_token_refreshes_before_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_token_response: dict[str, Any],
    token_status: HTTPStatus,
    second_response: type[Exception] | dict[str, Any],
    reauth: bool,
) -> None:
    """Test a REST token rejection refreshes the token and retries before reauth."""
    aioclient_mock.post(TOKEN_URL, status=token_status, json=mock_token_response)
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    api_response = AsyncMock(side_effect=[InvalidToken, second_response])

    async def metadata(teslemetry: Teslemetry) -> dict[str, Any]:
        # Like the real request, fetch (and if needed refresh) the token first.
        await teslemetry.access_token()
        return await api_response()

    # Keep the token valid by HA's clock past the poll, like a suspended host.
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            "token": {**entry.data["token"], "expires_at": time.time() + 7200},
        },
    )
    with patch.object(Teslemetry, "metadata", metadata):
        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The rejected token still looked valid, so the refresh had to be forced.
    assert aioclient_mock.call_count == 1
    assert _reauth_started(hass) is reauth
    assert entry.state is ConfigEntryState.LOADED


SITE_ID = 123456
HOST = "192.168.91.1"
NEW_HOST = "192.168.91.2"
PASSWORD = "abcde"
ENTRY_ID = "01JTESLEMETRYENTRY00000000"
GATEWAY_ISSUE_ID = f"gateway_not_found_{ENTRY_ID}_{SITE_ID}"
LOCAL_CONTROL_ISSUE_ID = f"local_control_failed_{ENTRY_ID}_{SITE_ID}"
OTHER_GATEWAY_DIN = "1707000-30-L--TG00000000000A"
BACKUP_RESERVE_ENTITY_ID = "number.energy_site_backup_reserve"
OTHER_SITE_ID = 98765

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


def _entry_with_powerwall(
    entry_id: str = ENTRY_ID,
    unique_id: str = UNIQUE_ID,
    subentry_data: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Return a config entry whose energy site subentry is already paired."""
    entry = mock_config_entry()
    return MockConfigEntry(
        domain=entry.domain,
        entry_id=entry_id,
        version=entry.version,
        minor_version=entry.minor_version,
        unique_id=unique_id,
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
                    **(subentry_data or {}),
                },
            )
        ],
    )


async def _setup_account_no_subentry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up an account entry with no local-control subentry (nothing opted in)."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_energy_site_router_with_powerwall(hass: HomeAssistant) -> None:
    """A paired energy site wraps its cloud API in an EnergySiteRouter."""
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

    energysite = entry.runtime_data.energysites[0]
    assert isinstance(energysite.api, EnergySiteRouter)


async def test_energy_site_cloud_without_powerwall(hass: HomeAssistant) -> None:
    """An energy site without paired credentials keeps the plain cloud API."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    energysite = entry.runtime_data.energysites[0]
    assert isinstance(energysite.api, EnergySite)
    assert not isinstance(energysite.api, EnergySiteRouter)


async def test_energy_site_subentry_without_credentials_uses_cloud(
    hass: HomeAssistant,
) -> None:
    """A subentry that exists but is not yet paired resolves to the cloud API."""
    entry = mock_config_entry()
    paired = MockConfigEntry(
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
                data={CONF_SITE_ID: SITE_ID},
            )
        ],
    )
    paired.add_to_hass(hass)

    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(paired.entry_id)
        await hass.async_block_till_done()

    energysite = paired.runtime_data.energysites[0]
    assert isinstance(energysite.api, EnergySite)
    assert not isinstance(energysite.api, EnergySiteRouter)
    assert energysite.subentry_id is not None
    assert energysite.can_local_control


async def test_no_subentry_created_at_setup(hass: HomeAssistant) -> None:
    """Setup never auto-creates a local-control subentry; it is opt-in."""
    entry = await _setup_account_no_subentry(hass)

    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)
    energysite = entry.runtime_data.energysites[0]
    assert energysite.can_local_control
    assert energysite.subentry_id is None
    assert not isinstance(energysite.api, EnergySiteRouter)


@pytest.mark.parametrize(
    "local_error",
    [
        pytest.param(OSError("disk gone"), id="os_error"),
        pytest.param(ValueError("bad key"), id="value_error"),
        pytest.param(PowerwallError("client boom"), id="powerwall_error"),
        pytest.param(
            PrivateKeyError("malformed", "Not a valid PEM private key"),
            id="private_key_error",
        ),
    ],
)
async def test_local_control_failure_falls_back_to_cloud(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    local_error: Exception,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failure resolving a paired site's local gateway falls back to cloud."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            side_effect=local_error,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
        caplog.at_level(logging.WARNING),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    energysite = entry.runtime_data.energysites[0]
    assert isinstance(energysite.api, EnergySite)
    assert not isinstance(energysite.api, EnergySiteRouter)
    assert energysite.can_local_control
    assert "falling back to cloud control" in caplog.text
    assert any(
        record.levelname == "WARNING" and str(SITE_ID) in record.message
        for record in caplog.records
    )
    issue = issue_registry.async_get_issue(DOMAIN, LOCAL_CONTROL_ISSUE_ID)
    assert issue is not None
    assert not issue.is_fixable
    assert issue.translation_key == "local_control_failed"
    assert issue.translation_placeholders == {
        "site": "Energy Site",
        "key_file": "tesla_powerwall.key",
    }
    assert issue.config_entry_id == entry.entry_id
    assert (
        issue.config_subentry_id
        == entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id
    )


@pytest.mark.parametrize(
    "rsa_key_error",
    [
        # PrivateKeyError is the wrapped existing-key-file failure shape.
        pytest.param(
            PrivateKeyError("encrypted", "Private key file is encrypted"),
            id="private_key_error",
        ),
    ],
)
async def test_local_control_key_load_failure_falls_back_to_cloud(
    hass: HomeAssistant,
    rsa_key_error: Exception,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Fall back to cloud control when RSA key loading fails on an existing file."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.teslemetry.Teslemetry.get_rsa_private_key",
            side_effect=rsa_key_error,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
        caplog.at_level(logging.WARNING),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    energysite = entry.runtime_data.energysites[0]
    assert isinstance(energysite.api, EnergySite)
    assert not isinstance(energysite.api, EnergySiteRouter)
    assert energysite.can_local_control
    assert "falling back to cloud control" in caplog.text


async def test_local_control_failure_raises_repair_per_site(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
) -> None:
    """Each paired site whose local control fails raises a repair naming that site."""
    products = deepcopy(PRODUCTS)
    other_site = next(
        product
        for product in products["response"]
        if product.get("energy_site_id") == OTHER_SITE_ID
    )
    other_site["components"]["battery"] = True
    metadata = deepcopy(METADATA)
    metadata["energy_sites"][str(OTHER_SITE_ID)] = {
        "access": True,
        "name": "Other Site",
    }
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(
                {
                    CONF_SITE_ID: OTHER_SITE_ID,
                    CONF_HOST: NEW_HOST,
                    CONF_PASSWORD: PASSWORD,
                }
            ),
            subentry_type=SUBENTRY_TYPE_ENERGY_SITE,
            title="Other Site",
            unique_id=str(OTHER_SITE_ID),
        ),
    )

    with (
        patch("tesla_fleet_api.teslemetry.Teslemetry.products", return_value=products),
        patch("tesla_fleet_api.teslemetry.Teslemetry.metadata", return_value=metadata),
        # aiopowerwall rejects a key file that is not a PEM private key.
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=b"not a private key",
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    mock_powerwall_connect.assert_not_awaited()
    for site_id, site in ((SITE_ID, "Energy Site"), (OTHER_SITE_ID, "Other Site")):
        issue = issue_registry.async_get_issue(
            DOMAIN, f"local_control_failed_{entry.entry_id}_{site_id}"
        )
        assert issue is not None
        assert issue.translation_placeholders == {
            "site": site,
            "key_file": "tesla_powerwall.key",
        }


async def test_local_control_repair_cleared_after_local_success(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
) -> None:
    """The local control repair clears once a later setup resolves local control."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            side_effect=OSError("disk gone"),
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, LOCAL_CONTROL_ISSUE_ID) is not None

    await hass.config_entries.async_unload(entry.entry_id)
    await _setup_entry_with_powerwall(hass, entry, AsyncMock(return_value=None))

    mock_powerwall_connect.assert_awaited_once()
    assert issue_registry.async_get_issue(DOMAIN, LOCAL_CONTROL_ISSUE_ID) is None


async def test_local_control_unexpected_typeerror_is_not_swallowed(
    hass: HomeAssistant,
) -> None:
    """A TypeError outside the key load is a real bug and must not degrade silently."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.PowerwallClient",
            side_effect=TypeError("unexpected argument"),
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_get_rsa_key_pem_generates_and_caches(hass: HomeAssistant) -> None:
    """The RSA key is generated/read once, then served from the hass.data cache."""
    with (
        patch(
            "homeassistant.components.teslemetry.Teslemetry.get_rsa_private_key",
            new=AsyncMock(),
        ) as mock_get_key,
        patch(
            "homeassistant.components.teslemetry.Path.read_bytes",
            return_value=_TEST_RSA_KEY_PEM,
        ),
    ):
        first = await _async_get_rsa_key_pem(hass)
        second = await _async_get_rsa_key_pem(hass)

    assert first == _TEST_RSA_KEY_PEM
    assert second == _TEST_RSA_KEY_PEM
    mock_get_key.assert_awaited_once()


@pytest.mark.parametrize(
    ("local_error", "expected", "cloud_awaits"),
    [
        pytest.param(None, {"routed": "local"}, 0, id="local_success"),
        pytest.param(
            PowerwallConnectionError("unreachable"),
            {"routed": "cloud"},
            1,
            id="cloud_fallback",
        ),
    ],
)
async def test_energy_site_router_command_routing(
    hass: HomeAssistant,
    local_error: Exception | None,
    expected: dict[str, str],
    cloud_awaits: int,
) -> None:
    """A command routes to the local Powerwall first and falls back to cloud."""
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

    router = entry.runtime_data.energysites[0].api
    assert isinstance(router, EnergySiteRouter)

    local = AsyncMock(side_effect=local_error, return_value={"routed": "local"})
    cloud = AsyncMock(return_value={"routed": "cloud"})
    with (
        patch(
            "tesla_fleet_api.tesla.powerwall.energysite.PowerwallEnergySite.backup",
            new=local,
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.backup",
            new=cloud,
        ),
    ):
        result = await router.backup(50)

    assert result == expected
    local.assert_awaited_once_with(50)
    assert cloud.await_count == cloud_awaits


async def test_energy_site_router_command_rejected_locally(
    hass: HomeAssistant,
) -> None:
    """A command the Powerwall rejects is not retried on the cloud."""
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

    router = entry.runtime_data.energysites[0].api
    assert isinstance(router, EnergySiteRouter)

    local = AsyncMock(side_effect=PowerwallError("rejected"))
    cloud = AsyncMock(return_value={"routed": "cloud"})
    with (
        patch(
            "tesla_fleet_api.tesla.powerwall.energysite.PowerwallEnergySite.backup",
            new=local,
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.backup",
            new=cloud,
        ),
        pytest.raises(PowerwallError, match="rejected"),
    ):
        await router.backup(50)

    local.assert_awaited_once_with(50)
    cloud.assert_not_awaited()


async def _setup_entry_with_powerwall(
    hass: HomeAssistant, entry: MockConfigEntry, gateway_lookup: AsyncMock
) -> None:
    """Set up an entry whose paired site's gateway lookup is mocked."""
    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_gateway_address",
            new=gateway_lookup,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_local_gateway_reachable_skips_lookup(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
) -> None:
    """A gateway reachable at its stored host is used without a cloud lookup."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    gateway_lookup = AsyncMock(return_value=NEW_HOST)

    await _setup_entry_with_powerwall(hass, entry, gateway_lookup)

    router = entry.runtime_data.energysites[0].api
    assert isinstance(router, EnergySiteRouter)
    assert router.primary.powerwall.host == HOST
    mock_powerwall_connect.assert_awaited_once()
    gateway_lookup.assert_not_awaited()
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


@pytest.mark.parametrize(
    "connect_error",
    [
        pytest.param(PowerwallConnectionError("unreachable"), id="unreachable"),
        pytest.param(PowerwallProtocolError("Login failed (404)"), id="other_device"),
        pytest.param(PowerwallAuthenticationError("denied"), id="password_rejected"),
        pytest.param(OTHER_GATEWAY_DIN, id="other_gateway"),
    ],
)
async def test_local_gateway_rediscovered_through_cloud(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    connect_error: PowerwallError | str,
) -> None:
    """A gateway that fails at its stored host but connects at a new address is moved."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = [connect_error, GATEWAY_DIN]

    await _setup_entry_with_powerwall(hass, entry, AsyncMock(return_value=NEW_HOST))

    assert entry.state is ConfigEntryState.LOADED
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data == {
        CONF_SITE_ID: SITE_ID,
        CONF_HOST: NEW_HOST,
        CONF_PASSWORD: PASSWORD,
    }
    router = entry.runtime_data.energysites[0].api
    assert isinstance(router, EnergySiteRouter)
    assert router.primary.powerwall.host == NEW_HOST
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


def _adapter(address: str, enabled: bool = True) -> Adapter:
    """Return a network adapter with one /24 IPv4 address."""
    return Adapter(
        name="eth0",
        index=0,
        enabled=enabled,
        auto=True,
        default=True,
        ipv4=[{"address": address, "network_prefix": 24}],
        ipv6=[],
    )


def _networking_status(eth: str, wifi: str) -> dict[str, Any]:
    """Return a networking_status response with ethernet and Wi-Fi addresses."""
    return {
        "response": {
            "eth": {"ipv4_config": {"address": eth}},
            "wifi": {"ipv4_config": {"address": wifi}},
        }
    }


@pytest.mark.parametrize(
    ("adapters", "networking_status", "expected_host"),
    [
        pytest.param(
            [_adapter("192.168.1.10")],
            _networking_status("192.168.90.2", "192.168.1.252"),
            "192.168.1.252",
            id="multi_powerwall_wifi_on_ha_network",
        ),
        pytest.param(
            [_adapter("192.168.1.10")],
            _networking_status("192.168.2.252", "192.168.1.252"),
            "192.168.1.252",
            id="ha_network_over_ethernet",
        ),
        pytest.param(
            [_adapter("10.0.0.10")],
            _networking_status("192.168.2.252", "192.168.1.252"),
            "192.168.2.252",
            id="no_matching_network_prefers_ethernet",
        ),
        pytest.param(
            [_adapter("10.0.0.10"), _adapter("192.168.1.10", enabled=False)],
            _networking_status("192.168.2.252", "192.168.1.252"),
            "192.168.2.252",
            id="disabled_adapter_ignored",
        ),
    ],
)
async def test_local_gateway_rediscovered_on_home_assistant_network(
    hass: HomeAssistant,
    mock_powerwall_connect: AsyncMock,
    adapters: list[Adapter],
    networking_status: dict[str, Any],
    expected_host: str,
) -> None:
    """Rediscovery prefers the gateway address on a network Home Assistant is on."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = [
        PowerwallConnectionError("unreachable"),
        GATEWAY_DIN,
    ]

    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.get_networking_status",
            return_value=networking_status,
        ),
        patch(
            "homeassistant.components.network.async_get_adapters",
            return_value=adapters,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == expected_host


async def test_gateway_1_connects_with_full_password(
    hass: HomeAssistant, mock_powerwall_connect: AsyncMock
) -> None:
    """A Gateway 1 subentry logs in with its full password, also after rediscovery."""
    entry = _entry_with_powerwall(
        subentry_data={CONF_PASSWORD: "long-wifi-password", CONF_LEGACY_GATEWAY: True}
    )
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = [
        PowerwallConnectionError("unreachable"),
        GATEWAY_DIN,
    ]

    with patch.object(
        PowerwallClient, "legacy_gateway", side_effect=PowerwallClient.legacy_gateway
    ) as mock_legacy_gateway:
        await _setup_entry_with_powerwall(hass, entry, AsyncMock(return_value=NEW_HOST))

    assert entry.state is ConfigEntryState.LOADED
    assert [
        (call.kwargs["host"], call.kwargs["gateway_password"])
        for call in mock_legacy_gateway.call_args_list
    ] == [(HOST, "long-wifi-password"), (NEW_HOST, "long-wifi-password")]


async def _fail_local_polls(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    count: int = ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD,
) -> None:
    """Advance through ``count`` failed local live polls with exponential backoff."""
    for poll in range(count):
        await _tick_local_live(hass, freezer, 2**poll)


@pytest.mark.parametrize(
    ("connect_error", "lookup_result"),
    [
        pytest.param(PowerwallConnectionError("unreachable"), [None], id="no_address"),
        pytest.param(
            PowerwallConnectionError("unreachable"), [HOST], id="same_address"
        ),
        pytest.param(
            PowerwallConnectionError("unreachable"),
            [NEW_HOST],
            id="new_address_unreachable",
        ),
        pytest.param(
            PowerwallConnectionError("unreachable"),
            InvalidResponse(),
            id="invalid_response",
        ),
        pytest.param(
            PowerwallConnectionError("unreachable"), ClientError(), id="client_error"
        ),
        pytest.param(
            PowerwallConnectionError("unreachable"),
            TimeoutError(),
            id="lookup_timeout",
        ),
        pytest.param(
            PowerwallProtocolError("Login failed (404)"),
            [None],
            id="other_device_no_address",
        ),
    ],
)
async def test_local_gateway_not_found_raises_repair(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
    connect_error: PowerwallError,
    lookup_result: list[str | None] | Exception,
) -> None:
    """A gateway that cannot be rediscovered raises a repair after failed polls."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = connect_error
    mock_powerwall_live_status.side_effect = connect_error

    await _setup_entry_with_powerwall(hass, entry, AsyncMock(side_effect=lookup_result))

    assert entry.state is ConfigEntryState.LOADED
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == HOST
    router = entry.runtime_data.energysites[0].api
    assert isinstance(router, EnergySiteRouter)
    assert router.primary.powerwall.host == HOST
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None

    # Failures below the threshold do not raise the repair yet.
    await _fail_local_polls(hass, freezer, ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD - 1)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None

    # Once the threshold is reached, the repair is raised.
    await _tick_local_live(
        hass, freezer, 2 ** (ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD - 1)
    )
    issue = issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID)
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_key == "gateway_not_found"
    assert issue.translation_placeholders == {"site": "Energy Site"}
    assert issue.config_entry_id == entry.entry_id
    assert issue.config_subentry_id == subentry.subentry_id
    assert issue.data == {
        "entry_id": entry.entry_id,
        "subentry_id": subentry.subentry_id,
        "gateway_din": GATEWAY_DIN,
    }


async def test_local_gateway_transient_miss_raises_no_repair(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """A brief startup miss that recovers before the poll threshold raises no repair."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallConnectionError("timed out")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("timed out")

    await _setup_entry_with_powerwall(hass, entry, AsyncMock(return_value=HOST))
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None

    # One poll fails, then the next succeeds before the threshold.
    await _tick_local_live(hass, freezer, 1)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None

    mock_powerwall_connect.side_effect = None
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    await _tick_local_live(hass, freezer, 2)
    assert mock_powerwall_live_status.await_count == 2
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_local_gateway_rate_limited_poll_not_counted(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """A rate limited poll reached the gateway, so only the other failures count."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallConnectionError("unreachable")
    mock_powerwall_live_status.side_effect = [
        PowerwallConnectionError("unreachable"),
        PowerwallRateLimitError("busy"),
        PowerwallConnectionError("unreachable"),
        PowerwallConnectionError("unreachable"),
    ]
    await _setup_entry_with_powerwall(hass, entry, AsyncMock(return_value=None))

    await _fail_local_polls(hass, freezer, 3)
    assert mock_powerwall_live_status.await_count == 3
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None

    await _tick_local_live(hass, freezer, 2**3)
    assert mock_powerwall_live_status.await_count == 4
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is not None


async def test_local_gateway_rediscovery_keeps_saved_home_address_on_unreachable_internal(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """Rediscovery does not replace a saved home address with an unreachable internal one."""
    home_host = "192.168.1.138"
    entry = _entry_with_powerwall(subentry_data={CONF_HOST: home_host})
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallConnectionError("unreachable")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("unreachable")

    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.get_networking_status",
            return_value={
                "response": {
                    "eth": {"ipv4_config": {"address": "192.168.90.2"}},
                    "wifi": {},
                }
            },
        ),
        patch(
            "homeassistant.components.network.async_get_adapters",
            return_value=[_adapter("192.168.1.10")],
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == home_host
    router = entry.runtime_data.energysites[0].api
    assert isinstance(router, EnergySiteRouter)
    assert router.primary.powerwall.host == home_host
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None

    await _fail_local_polls(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is not None


async def _setup_entry_with_number_platform(
    hass: HomeAssistant, entry: MockConfigEntry, gateway_lookup: AsyncMock
) -> None:
    """Set up an entry with only its number platform and a mocked gateway lookup."""
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_gateway_address",
            new=gateway_lookup,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.NUMBER]),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def _set_backup_reserve(hass: HomeAssistant) -> tuple[AsyncMock, AsyncMock]:
    """Set the site's backup reserve, returning the local and cloud backup mocks."""
    local = AsyncMock(return_value=COMMAND_OK)
    cloud = AsyncMock(return_value=COMMAND_OK)
    with (
        patch(
            "tesla_fleet_api.tesla.powerwall.energysite.PowerwallEnergySite.backup",
            new=local,
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.backup",
            new=cloud,
        ),
    ):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: BACKUP_RESERVE_ENTITY_ID,
                NumberServiceArgument.VALUE: 80,
            },
            blocking=True,
        )
    return local, cloud


@pytest.mark.parametrize(
    "lookup_result",
    [
        pytest.param(HOST, id="same_address"),
        pytest.param(NEW_HOST, id="other_gateway_at_new_address"),
        pytest.param(None, id="no_address"),
    ],
)
async def test_local_gateway_din_mismatch_not_found(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    lookup_result: str | None,
) -> None:
    """A saved address reaching another gateway raises the not-found repair."""
    entry = _entry_with_powerwall()
    mock_powerwall_connect.return_value = OTHER_GATEWAY_DIN

    await _setup_entry_with_number_platform(
        hass, entry, AsyncMock(return_value=lookup_result)
    )
    local, cloud = await _set_backup_reserve(hass)

    assert entry.state is ConfigEntryState.LOADED
    local.assert_not_awaited()
    cloud.assert_awaited_once_with(80)
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == HOST
    issue = issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "gateway_not_found"


@pytest.mark.parametrize(
    "gateway_id", [pytest.param(None, id="missing"), pytest.param("", id="empty")]
)
async def test_local_gateway_without_cloud_din_keeps_local_control(
    hass: HomeAssistant,
    mock_products: AsyncMock,
    mock_powerwall_connect: AsyncMock,
    gateway_id: str | None,
) -> None:
    """A site whose gateway DIN the cloud does not report keeps local control."""
    products = deepcopy(mock_products.return_value)
    products["response"][1]["gateway_id"] = gateway_id
    mock_products.return_value = products
    mock_powerwall_connect.return_value = OTHER_GATEWAY_DIN

    await _setup_entry_with_number_platform(
        hass, _entry_with_powerwall(), AsyncMock(return_value=None)
    )
    local, cloud = await _set_backup_reserve(hass)

    local.assert_awaited_once_with(80)
    cloud.assert_not_awaited()


@pytest.mark.parametrize(
    ("connect_result", "local_awaits", "cloud_awaits", "reloads"),
    [
        pytest.param(GATEWAY_DIN, 1, 0, 0, id="match"),
        pytest.param(OTHER_GATEWAY_DIN, 0, 1, 1, id="mismatch"),
        pytest.param(
            PowerwallConnectionError("unreachable"), 0, 1, 0, id="unreachable"
        ),
    ],
)
async def test_local_gateway_din_checked_on_later_connection(
    hass: HomeAssistant,
    mock_powerwall_connect: AsyncMock,
    connect_result: str | Exception,
    local_awaits: int,
    cloud_awaits: int,
    reloads: int,
) -> None:
    """A gateway first reached by a command must be the site's own, or setup reruns."""
    entry = _entry_with_powerwall()
    mock_powerwall_connect.side_effect = PowerwallRateLimitError("busy")
    await _setup_entry_with_number_platform(hass, entry, AsyncMock())

    mock_powerwall_connect.side_effect = [connect_result]
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        local, cloud = await _set_backup_reserve(hass)

    assert local.await_count == local_awaits
    assert cloud.await_count == cloud_awaits
    assert reload.call_count == reloads


async def test_gateway_repair_deleted_with_subentry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """Removing the energy site subentry deletes its gateway repair."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallConnectionError("unreachable")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("unreachable")
    await _setup_entry_with_powerwall(hass, entry, AsyncMock(return_value=None))
    await _fail_local_polls(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is not None
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]

    with patch.object(hass.config_entries, "async_schedule_reload"):
        assert hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)

    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_gateway_repair_not_created_when_subentry_removed_during_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """A subentry removed during the gateway lookup raises no gateway repair."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    mock_powerwall_connect.side_effect = PowerwallConnectionError("unreachable")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("unreachable")

    async def _remove_subentry_and_find_nothing(networks: list[IPv4Network]) -> None:
        hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)

    with patch.object(hass.config_entries, "async_schedule_reload"):
        await _setup_entry_with_powerwall(
            hass, entry, AsyncMock(side_effect=_remove_subentry_and_find_nothing)
        )
        await _fail_local_polls(hass, freezer)

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_gateway_repair_not_created_when_unloaded_during_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """An in-flight threshold poll failing after unload raises no gateway repair."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallConnectionError("unreachable")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("unreachable")

    await _setup_entry_with_powerwall(hass, entry, AsyncMock(return_value=None))
    await _fail_local_polls(hass, freezer, ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD - 1)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None

    poll_started = asyncio.Event()
    release_poll = asyncio.Event()

    async def _slow_failing_live_status() -> dict[str, Any]:
        poll_started.set()
        await release_poll.wait()
        raise PowerwallConnectionError("unreachable")

    mock_powerwall_live_status.side_effect = _slow_failing_live_status

    for _ in range(2 ** (ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD - 1)):
        freezer.tick(ENERGY_LIVE_INTERVAL)
        async_fire_time_changed(hass)
    await poll_started.wait()

    await hass.config_entries.async_unload(entry.entry_id)
    release_poll.set()
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_gateway_repairs_per_entry_for_shared_site(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """Two accounts sharing an energy site keep separate gateway repairs."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallConnectionError("unreachable")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("unreachable")
    await _setup_entry_with_powerwall(hass, entry, AsyncMock(return_value=None))
    await _fail_local_polls(hass, freezer)
    ir.async_ignore_issue(hass, DOMAIN, GATEWAY_ISSUE_ID, True)

    other_entry = _entry_with_powerwall("01JTESLEMETRYOTHER00000000", "other-account")
    other_entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = None
    await _setup_entry_with_powerwall(hass, other_entry, AsyncMock(return_value=None))

    issue = issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID)
    assert issue is not None
    assert issue.config_entry_id == entry.entry_id
    assert issue.dismissed_version is not None

    await hass.config_entries.async_remove(other_entry.entry_id)

    issue = issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID)
    assert issue is not None
    assert issue.dismissed_version is not None


async def test_gateway_repair_cleared_on_first_local_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A repair raised after failed local polls clears once a later local poll succeeds."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallConnectionError("timed out")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("timed out")

    await _setup_entry_with_powerwall(hass, entry, AsyncMock(return_value=None))
    await _fail_local_polls(hass, freezer)

    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is not None

    mock_powerwall_connect.side_effect = None
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    await _tick_local_live(hass, freezer, 2**ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD)

    assert mock_powerwall_live_status.await_count == (
        ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD + 1
    )
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None
    assert "could not be found" in caplog.text
    assert "timed out" in caplog.text


@pytest.mark.parametrize(
    "connect_error",
    [
        pytest.param(PowerwallProtocolError("Login failed (404)"), id="protocol"),
        pytest.param(PowerwallAuthenticationError("denied"), id="password_rejected"),
    ],
)
async def test_local_gateway_refusal_at_confirmed_address(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    connect_error: PowerwallError,
) -> None:
    """A refusal at the address the cloud confirms is not a moved gateway."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = connect_error
    gateway_lookup = AsyncMock(return_value=HOST)

    await _setup_entry_with_powerwall(hass, entry, gateway_lookup)

    assert entry.state is ConfigEntryState.LOADED
    router = entry.runtime_data.energysites[0].api
    assert isinstance(router, EnergySiteRouter)
    assert router.primary.powerwall.host == HOST
    gateway_lookup.assert_awaited_once()
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_local_gateway_rate_limited_skips_lookup(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
) -> None:
    """A rate-limited gateway answered at its address, so no lookup runs."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallRateLimitError("busy")
    gateway_lookup = AsyncMock(return_value=NEW_HOST)

    await _setup_entry_with_powerwall(hass, entry, gateway_lookup)

    assert entry.state is ConfigEntryState.LOADED
    router = entry.runtime_data.energysites[0].api
    assert isinstance(router, EnergySiteRouter)
    assert router.primary.powerwall.host == HOST
    gateway_lookup.assert_not_awaited()
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_local_gateway_repair_cleared_after_local_success(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """The gateway repair clears once a later setup connects locally."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallConnectionError("unreachable")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("unreachable")
    gateway_lookup = AsyncMock(return_value=None)

    await _setup_entry_with_powerwall(hass, entry, gateway_lookup)
    await _fail_local_polls(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is not None

    await hass.config_entries.async_unload(entry.entry_id)
    mock_powerwall_connect.side_effect = None
    await _setup_entry_with_powerwall(hass, entry, gateway_lookup)

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_local_gateway_repair_cleared_when_rate_limited(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """The gateway repair clears once a later setup finds the gateway rate limiting."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallConnectionError("unreachable")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("unreachable")
    gateway_lookup = AsyncMock(return_value=None)

    await _setup_entry_with_powerwall(hass, entry, gateway_lookup)
    await _fail_local_polls(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is not None

    await hass.config_entries.async_unload(entry.entry_id)
    mock_powerwall_connect.side_effect = PowerwallRateLimitError("busy")
    await _setup_entry_with_powerwall(hass, entry, gateway_lookup)

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_local_gateway_repair_cleared_at_confirmed_address(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """The gateway repair clears once a later setup confirms the gateway's address."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    mock_powerwall_connect.side_effect = PowerwallConnectionError("unreachable")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("unreachable")
    gateway_lookup = AsyncMock(return_value=None)

    await _setup_entry_with_powerwall(hass, entry, gateway_lookup)
    await _fail_local_polls(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is not None

    await hass.config_entries.async_unload(entry.entry_id)
    mock_powerwall_connect.side_effect = PowerwallProtocolError("Login failed (404)")
    gateway_lookup = AsyncMock(return_value=HOST)
    await _setup_entry_with_powerwall(hass, entry, gateway_lookup)

    assert entry.state is ConfigEntryState.LOADED
    gateway_lookup.assert_awaited_once()
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_local_gateway_repair_cleared_without_subentry(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """The gateway repair clears once the site is no longer set up for local control."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    issue_id = _create_gateway_issue(hass, SITE_ID, entry.entry_id, entry.entry_id)

    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_local_control_repair_cleared_without_subentry(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """The local control repair clears once the site is no longer set up for it."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    issue_id = f"local_control_failed_{entry.entry_id}_{SITE_ID}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="local_control_failed",
        translation_placeholders={
            "site": "Energy Site",
            "key_file": "tesla_powerwall.key",
        },
    )

    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


def _create_gateway_issue(
    hass: HomeAssistant,
    site_id: int,
    entry_id: str,
    config_entry_id: str | None,
    issue_id: str | None = None,
) -> str:
    """Create a gateway repair issue owned by the given config entry."""
    issue_id = issue_id or f"gateway_not_found_{entry_id}_{site_id}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=config_entry_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="gateway_not_found",
        translation_placeholders={"site": "Energy Site"},
        data={"entry_id": entry_id, "subentry_id": "subentry_id"},
    )
    return issue_id


@pytest.mark.parametrize(
    ("key_error", "connect_error"),
    [
        pytest.param(None, PowerwallConnectionError("unreachable"), id="not_found"),
        pytest.param(
            PrivateKeyError("malformed", "Not a valid PEM private key"),
            None,
            id="key_load_failure",
        ),
    ],
)
async def test_ignored_gateway_repair_kept_on_setup(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    key_error: Exception | None,
    connect_error: Exception | None,
) -> None:
    """An ignored gateway repair is kept when it's still valid or can't be checked."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    _create_gateway_issue(hass, SITE_ID, entry.entry_id, entry.entry_id)
    ir.async_ignore_issue(hass, DOMAIN, GATEWAY_ISSUE_ID, True)
    issue = issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID)
    assert issue is not None
    dismissed_version = issue.dismissed_version
    assert dismissed_version is not None
    events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)
    mock_powerwall_connect.side_effect = connect_error

    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
            side_effect=key_error,
        ),
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_gateway_address",
            return_value=None,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    issue = issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID)
    assert issue is not None
    assert issue.dismissed_version == dismissed_version
    assert not [event for event in events if event.data["action"] == "remove"]


async def test_inactive_restored_gateway_repair_reactivated_after_failed_polls(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_connect: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """An inactive issue restored after restart is reactivated after failed polls."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    _create_gateway_issue(hass, SITE_ID, entry.entry_id, entry.entry_id)
    ir.async_ignore_issue(hass, DOMAIN, GATEWAY_ISSUE_ID, True)
    restored = issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID)
    assert restored is not None
    dismissed_version = restored.dismissed_version
    assert dismissed_version is not None
    # Simulate a nonpersistent issue loaded from storage on HA restart.
    issue_registry.issues[(DOMAIN, GATEWAY_ISSUE_ID)] = replace(restored, active=False)

    mock_powerwall_connect.side_effect = PowerwallConnectionError("unreachable")
    mock_powerwall_live_status.side_effect = PowerwallConnectionError("unreachable")
    await _setup_entry_with_powerwall(hass, entry, AsyncMock(return_value=None))

    issue = issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID)
    assert issue is not None
    assert not issue.active
    assert issue.dismissed_version == dismissed_version

    await _fail_local_polls(hass, freezer)
    issue = issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID)
    assert issue is not None
    assert issue.active
    assert issue.dismissed_version == dismissed_version


async def test_stale_gateway_repairs_deleted_on_setup(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Gateway repairs of the entry's sites which aren't set up are deleted.

    Gateway repairs owned by another config entry, or created before issues were
    linked to their config entry, are left alone. Linked repairs keyed by site
    only, from before repairs were keyed by config entry, are deleted.
    """
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    other_entry = MockConfigEntry(domain=DOMAIN)
    other_entry.add_to_hass(hass)
    # Site 98765 is in the products but without access, 111 is gone
    stale_issue_ids = [
        *(
            _create_gateway_issue(hass, site_id, entry.entry_id, entry.entry_id)
            for site_id in (98765, 111)
        ),
        _create_gateway_issue(
            hass,
            SITE_ID,
            entry.entry_id,
            entry.entry_id,
            issue_id=f"gateway_not_found_{SITE_ID}",
        ),
    ]
    kept_issue_ids = [
        _create_gateway_issue(hass, 222, other_entry.entry_id, other_entry.entry_id),
        _create_gateway_issue(hass, 333, entry.entry_id, None),
    ]

    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    for issue_id in stale_issue_ids:
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    for issue_id in kept_issue_ids:
        assert issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_stale_remote_services_repairs_deleted_on_setup(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Remote Services repairs of sites the entry no longer sets up are deleted."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    # Site 98765 is in the products but without access, 111 is gone
    issue_ids = {
        site_id: f"remote_services_disabled_{entry.entry_id}_{site_id}"
        for site_id in (SITE_ID, 98765, 111)
    }
    for issue_id in issue_ids.values():
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            config_entry_id=entry.entry_id,
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="remote_services_disabled",
            translation_placeholders={"site": "Energy Site"},
        )

    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_ids[SITE_ID])
    assert issue_registry.async_get_issue(DOMAIN, issue_ids[98765]) is None
    assert issue_registry.async_get_issue(DOMAIN, issue_ids[111]) is None


async def test_gateway_repairs_refresh_cancelled_on_setup_failure(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, mock_live_status: AsyncMock
) -> None:
    """A failed setup leaves the gateway repairs alone."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    issue_id = _create_gateway_issue(hass, 111, entry.entry_id, entry.entry_id)
    mock_live_status.side_effect = ClientConnectionError()

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_stale_cleanup_preserves_foreign_subentry(hass: HomeAssistant) -> None:
    """Energy stale-subentry cleanup does not remove other subentry types."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    foreign = ConfigSubentry(
        data=MappingProxyType({"vin": "VIN123"}),
        subentry_type="vehicle",
        title="A Vehicle",
        unique_id="VIN123",
    )
    hass.config_entries.async_add_subentry(entry, foreign)

    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert foreign.subentry_id in entry.subentries
    assert entry.subentries[foreign.subentry_id].subentry_type == "vehicle"


async def test_stale_cleanup_removes_energy_subentry(hass: HomeAssistant) -> None:
    """A paired site that is gone from the account has its subentry pruned."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id

    products = deepcopy(PRODUCTS)
    products["response"] = [
        product
        for product in products["response"]
        if product.get("energy_site_id") != SITE_ID
    ]

    with (
        patch("tesla_fleet_api.teslemetry.Teslemetry.products", return_value=products),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert subentry_id not in entry.subentries


async def test_stale_cleanup_preserves_pairing_on_transient_access_loss(
    hass: HomeAssistant,
) -> None:
    """A paired site that momentarily reports no access keeps its subentry."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id

    metadata = deepcopy(METADATA)
    metadata["energy_sites"][str(SITE_ID)]["access"] = False

    with (
        patch("tesla_fleet_api.teslemetry.Teslemetry.metadata", return_value=metadata),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert subentry_id in entry.subentries
    assert entry.subentries[subentry_id].data[CONF_HOST] == HOST
    assert entry.subentries[subentry_id].data[CONF_PASSWORD] == PASSWORD


async def test_solar_only_site_has_no_local_control(hass: HomeAssistant) -> None:
    """A solar-only site gets no local-control subentry: there is no Powerwall."""
    products = deepcopy(PRODUCTS)
    site = next(
        product
        for product in products["response"]
        if product.get("energy_site_id") == SITE_ID
    )
    site["components"]["battery"] = False
    site["components"].pop("wall_connectors")

    entry = mock_config_entry()
    entry.add_to_hass(hass)
    with (
        patch("tesla_fleet_api.teslemetry.Teslemetry.products", return_value=products),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)
    energysite = entry.runtime_data.energysites[0]
    assert energysite.subentry_id is None
    assert not isinstance(energysite.api, EnergySiteRouter)


async def test_stale_cleanup_preserves_pairing_without_energy_scope(
    hass: HomeAssistant,
) -> None:
    """Losing the energy scope must not delete a paired site's stored credentials."""
    entry = _entry_with_powerwall()
    entry.add_to_hass(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id

    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.metadata",
            return_value=METADATA_NOSCOPE,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert not entry.runtime_data.energysites
    assert subentry_id in entry.subentries
    assert entry.subentries[subentry_id].data[CONF_HOST] == HOST
    assert entry.subentries[subentry_id].data[CONF_PASSWORD] == PASSWORD


async def test_update_listener_ignores_token_refresh(hass: HomeAssistant) -> None:
    """An entry update that only changes token data must not reload the entry."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        new_data = dict(entry.data)
        new_data["token"] = {**new_data["token"], "access_token": "refreshed_token"}
        hass.config_entries.async_update_entry(entry, data=new_data)
        await hass.async_block_till_done()

    mock_reload.assert_not_called()


async def test_update_listener_reloads_on_subentry_change(
    hass: HomeAssistant,
) -> None:
    """Adding a local-energy-site subentry reloads the entry."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(
                    {CONF_SITE_ID: SITE_ID, CONF_HOST: HOST, CONF_PASSWORD: PASSWORD}
                ),
                subentry_type=SUBENTRY_TYPE_ENERGY_SITE,
                title="Energy Site",
                unique_id=str(SITE_ID),
            ),
        )
        await hass.async_block_till_done()

    mock_reload.assert_called_once_with(entry.entry_id)


def test_stream_topic_allowlist() -> None:
    """The stream subscribes to exactly the topics the integration consumes."""
    assert [topic.value for topic in STREAM_TOPICS] == [
        "state",
        "vehicle_data",
        "data",
        "connectivity",
        "credits",
        "live_status",
        "site_info",
        "tariff_content_v2",
        "energy_totals",
        "wall_connector_totals",
    ]


async def test_energy_stream_no_recurring_rest_polling(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_live_status: AsyncMock,
    mock_site_info: AsyncMock,
) -> None:
    """The live/info REST cold reads happen once, and history never reads at all."""
    with patch(
        "tesla_fleet_api.tesla.energysite.EnergySite.energy_history"
    ) as mock_energy_history:
        await setup_platform(hass, [Platform.SENSOR])
        assert mock_live_status.call_count == 1
        assert mock_site_info.call_count == 1

        # Advancing well past the old poll intervals triggers no REST reads.
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert mock_live_status.call_count == 1
    assert mock_site_info.call_count == 1
    mock_energy_history.assert_not_called()


async def test_energy_stream_unload_unsubscribes_and_closes_stream(
    hass: HomeAssistant,
) -> None:
    """Unload runs each listener unsubscribe and closes the shared stream."""
    live_unsub = MagicMock()
    info_unsub = MagicMock()
    tariff_unsub = MagicMock()
    totals_unsub = MagicMock()

    with (
        patch(
            "teslemetry_stream.TeslemetryStreamEnergySite.listen_LiveStatus",
            return_value=live_unsub,
        ),
        patch(
            "teslemetry_stream.TeslemetryStreamEnergySite.listen_SiteInfo",
            return_value=info_unsub,
        ),
        patch(
            "teslemetry_stream.TeslemetryStreamEnergySite.listen_TariffContentV2",
            return_value=tariff_unsub,
        ),
        patch(
            "teslemetry_stream.TeslemetryStreamEnergySite.listen_EnergyTotals",
            return_value=totals_unsub,
        ),
        patch("teslemetry_stream.TeslemetryStream.close") as mock_close,
    ):
        entry = await setup_platform(hass, [Platform.SENSOR])
        assert entry.state is ConfigEntryState.LOADED

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    live_unsub.assert_called_once()
    info_unsub.assert_called_once()
    tariff_unsub.assert_called_once()
    totals_unsub.assert_called_once()
    mock_close.assert_called_once()


async def test_energy_stream_stop_does_not_fail_coordinators(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_stream_listen: MagicMock,
    mock_add_connection_listener: MagicMock,
    mock_energy_totals_stream: MagicMock,
) -> None:
    """Stopping Home Assistant does not fail the energy coordinators."""

    async def listen() -> None:
        # Like the library, report a disconnect when the listen task ends.
        try:
            await asyncio.Event().wait()
        finally:
            mock_add_connection_listener.send(False)

    mock_stream_listen.side_effect = listen
    await setup_platform(hass, [Platform.SENSOR, Platform.CALENDAR])
    mock_energy_totals_stream.send()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    assert hass.states.get("calendar.energy_site_buy_tariff").state != STATE_UNAVAILABLE
    assert hass.states.get("sensor.energy_site_battery_discharged").state == "0.036"

    await hass.async_stop()

    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    assert hass.states.get("calendar.energy_site_buy_tariff").state != STATE_UNAVAILABLE
    assert hass.states.get("sensor.energy_site_battery_discharged").state == "0.036"
    assert "Disconnected from the Teslemetry stream" not in caplog.text


async def test_energy_stream_disconnect_marks_unavailable_and_recovers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
    mock_energy_live_stream: MagicMock,
    mock_energy_info_stream: MagicMock,
) -> None:
    """A dropped stream marks energy entities unavailable until documents resume."""
    await setup_platform(hass, [Platform.SENSOR, Platform.CALENDAR])

    # Both stream-driven coordinators start available from the setup cold read.
    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    assert hass.states.get("calendar.energy_site_buy_tariff").state != STATE_UNAVAILABLE

    # A stream that stays down past the grace fails the live and info/tariff
    # coordinators.
    mock_add_connection_listener.send(False)
    await _tick(hass, freezer, STREAM_GRACE)

    assert hass.states.get("sensor.energy_site_solar_power").state == STATE_UNAVAILABLE
    assert hass.states.get("calendar.energy_site_buy_tariff").state == STATE_UNAVAILABLE

    # A streamed live_status document restores the live coordinator on reconnect.
    live_status = deepcopy(LIVE_STATUS["response"])
    live_status["solar_power"] = 456
    mock_energy_live_stream.send(live_status)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.energy_site_solar_power").state == "0.456"

    # A streamed site_info document restores the info/tariff coordinator.
    slim_site_info = {
        key: value
        for key, value in deepcopy(SITE_INFO["response"]).items()
        if key != "tariff_content_v2"
    }
    mock_energy_info_stream.send(slim_site_info)
    await hass.async_block_till_done()
    assert hass.states.get("calendar.energy_site_buy_tariff").state != STATE_UNAVAILABLE

    assert not [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["handler"] == DOMAIN
    ]


LIVE_STATUS_TIMEOUT_MESSAGE = "No live status received from the Teslemetry stream"


async def test_energy_live_stream_timeout_marks_unavailable_and_recovers(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    mock_energy_live_stream: MagicMock,
) -> None:
    """A connected stream without live_status fails the live coordinator."""
    await setup_platform(hass, [Platform.SENSOR])

    await _tick(
        hass,
        freezer,
        ENERGY_LIVE_STREAM_TIMEOUT - timedelta(seconds=1),
        wait_background_tasks=True,
    )
    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"

    await _tick(hass, freezer, timedelta(seconds=1), wait_background_tasks=True)
    assert hass.states.get("sensor.energy_site_solar_power").state == STATE_UNAVAILABLE

    # Continued silence does not log again.
    await _tick(hass, freezer, ENERGY_LIVE_STREAM_TIMEOUT, wait_background_tasks=True)
    assert [
        record.levelno
        for record in caplog.records
        if LIVE_STATUS_TIMEOUT_MESSAGE in record.getMessage()
    ] == [logging.ERROR]

    live_status = deepcopy(LIVE_STATUS["response"])
    live_status["solar_power"] = 456
    mock_energy_live_stream.send(live_status)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.energy_site_solar_power").state == "0.456"

    # The document restarted the timeout.
    await _tick(
        hass,
        freezer,
        ENERGY_LIVE_STREAM_TIMEOUT - timedelta(seconds=1),
        wait_background_tasks=True,
    )
    assert hass.states.get("sensor.energy_site_solar_power").state == "0.456"


async def test_energy_stream_quick_reconnect_stays_available(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
) -> None:
    """A drop that reconnects within the grace keeps energy entities available."""
    await setup_platform(hass, [Platform.SENSOR, Platform.CALENDAR])

    mock_add_connection_listener.send(False)
    await _tick(hass, freezer, STREAM_GRACE - timedelta(seconds=1))
    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    assert hass.states.get("calendar.energy_site_buy_tariff").state != STATE_UNAVAILABLE

    mock_add_connection_listener.send(True)
    # The reconnect cancelled the grace timer, so passing its deadline fails nothing.
    await _tick(hass, freezer, STREAM_GRACE)

    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    assert hass.states.get("calendar.energy_site_buy_tariff").state != STATE_UNAVAILABLE
    assert "Disconnected from the Teslemetry stream" not in caplog.text


async def test_energy_stream_failed_reconnects_mark_unavailable(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
) -> None:
    """Reconnects that keep failing past the grace fail the energy coordinators."""
    await setup_platform(hass, [Platform.SENSOR, Platform.CALENDAR])

    mock_add_connection_listener.send(False)
    await _tick(hass, freezer, STREAM_GRACE - timedelta(seconds=1))
    # A failed reconnect attempt reports another disconnect; it must not
    # restart the grace.
    mock_add_connection_listener.send(False)
    await _tick(hass, freezer, timedelta(seconds=1))

    assert hass.states.get("sensor.energy_site_solar_power").state == STATE_UNAVAILABLE
    assert hass.states.get("calendar.energy_site_buy_tariff").state == STATE_UNAVAILABLE
    assert [
        record
        for record in caplog.records
        if record.levelno == logging.ERROR
        and "Disconnected from the Teslemetry stream" in record.getMessage()
    ]


async def test_energy_stream_grace_cancelled_on_unload(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
) -> None:
    """Unloading during the grace cancels the pending coordinator failure."""
    entry = await setup_platform(hass, [Platform.SENSOR, Platform.CALENDAR])

    mock_add_connection_listener.send(False)
    await hass.config_entries.async_unload(entry.entry_id)
    await _tick(hass, freezer, STREAM_GRACE)

    assert "Disconnected from the Teslemetry stream" not in caplog.text


async def test_energy_stream_grace_expiring_while_stopping(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
) -> None:
    """A grace that expires while Home Assistant stops fails nothing."""
    await setup_platform(hass, [Platform.SENSOR, Platform.CALENDAR])

    mock_add_connection_listener.send(False)
    hass.set_state(CoreState.stopping)
    await _tick(hass, freezer, STREAM_GRACE)

    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    assert hass.states.get("calendar.energy_site_buy_tariff").state != STATE_UNAVAILABLE
    assert "Disconnected from the Teslemetry stream" not in caplog.text


async def test_energy_live_stream_timeout_keeps_disconnect_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
    mock_energy_live_stream: MagicMock,
) -> None:
    """A dropped stream reports its disconnect, not a live_status timeout."""
    await setup_platform(hass, [Platform.SENSOR])

    with patch(
        "teslemetry_stream.TeslemetryStream.connected",
        new_callable=PropertyMock,
        return_value=False,
    ):
        mock_add_connection_listener.send(False)
        await _tick(
            hass, freezer, ENERGY_LIVE_STREAM_TIMEOUT, wait_background_tasks=True
        )

    assert hass.states.get("sensor.energy_site_solar_power").state == STATE_UNAVAILABLE
    assert "Disconnected from the Teslemetry stream" in caplog.text
    assert LIVE_STATUS_TIMEOUT_MESSAGE not in caplog.text

    mock_add_connection_listener.send(True)
    mock_energy_live_stream.send(deepcopy(LIVE_STATUS["response"]))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"


async def test_energy_live_stream_timeout_rechecks_after_reconnect(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A timeout during a drop waits for the reconnected stream to stay silent."""
    await setup_platform(hass, [Platform.SENSOR])

    with patch(
        "teslemetry_stream.TeslemetryStream.connected",
        new_callable=PropertyMock,
        return_value=False,
    ):
        await _tick(
            hass, freezer, ENERGY_LIVE_STREAM_TIMEOUT, wait_background_tasks=True
        )

    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    assert LIVE_STATUS_TIMEOUT_MESSAGE not in caplog.text

    await _tick(hass, freezer, ENERGY_LIVE_STREAM_TIMEOUT, wait_background_tasks=True)
    assert hass.states.get("sensor.energy_site_solar_power").state == STATE_UNAVAILABLE
    assert LIVE_STATUS_TIMEOUT_MESSAGE in caplog.text


async def test_energy_live_stream_timeout_cancelled_on_unload(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Unloading cancels the pending energy live stream timeout."""
    entry = await setup_platform(hass, [Platform.SENSOR])

    await hass.config_entries.async_unload(entry.entry_id)
    await _tick(hass, freezer, ENERGY_LIVE_STREAM_TIMEOUT, wait_background_tasks=True)

    assert LIVE_STATUS_TIMEOUT_MESSAGE not in caplog.text


CLOUD_RESULT = {"response": {"result": True, "reason": "cloud"}}
BLE_RESULT = {"response": {"result": True, "reason": "bluetooth"}}


async def test_vehicle_router_with_bluetooth(hass: HomeAssistant) -> None:
    """A BLE-paired vehicle wraps its cloud API in a VehicleRouter."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = MagicMock()
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    vehicle = entry.runtime_data.vehicles[0]
    assert isinstance(vehicle.api, VehicleRouter)
    # Avoid replaying ambiguous commands or keeping the vehicle awake.
    mock_parent.return_value.vehicles.createBluetooth.assert_called_once_with(
        VIN,
        confirmation="verify",
        raise_unconfirmed=False,
        keepalive_interval=None,
    )


async def test_vehicle_cloud_without_bluetooth(hass: HomeAssistant) -> None:
    """A vehicle without a paired address keeps the plain cloud API."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    vehicle = entry.runtime_data.vehicles[0]
    assert isinstance(vehicle.api, Vehicle)
    assert not isinstance(vehicle.api, VehicleRouter)


@pytest.mark.parametrize(
    "key_error",
    [
        pytest.param(OSError("disk gone"), id="os_error"),
        pytest.param(ValueError("bad key"), id="value_error"),
        # A raw TypeError only escapes the key create/generation path now.
        pytest.param(
            TypeError("unexpected keyword argument"),
            id="typeerror",
        ),
        # PrivateKeyError is the wrapped existing-key-file shape; it must degrade too.
        pytest.param(
            PrivateKeyError("unreadable", "Could not read private key file"),
            id="private_key_unreadable",
        ),
        pytest.param(
            PrivateKeyError("malformed", "Not a valid PEM private key"),
            id="private_key_malformed",
        ),
        pytest.param(
            PrivateKeyError("encrypted", "Private key file is encrypted"),
            id="private_key_encrypted",
        ),
        pytest.param(
            PrivateKeyError("wrong_type", "Not an EllipticCurvePrivateKey"),
            id="private_key_wrong_type",
        ),
    ],
)
async def test_vehicle_bluetooth_key_load_falls_back_to_cloud(
    hass: HomeAssistant,
    key_error: Exception,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A vehicle whose Bluetooth key fails to load degrades to cloud control."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
        caplog.at_level(logging.WARNING),
    ):
        mock_parent.return_value.get_private_key = AsyncMock(side_effect=key_error)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    vehicle = entry.runtime_data.vehicles[0]
    assert isinstance(vehicle.api, Vehicle)
    assert not isinstance(vehicle.api, VehicleRouter)
    # The rest of the account is unaffected: the energy site still loads.
    assert len(entry.runtime_data.energysites) == 1
    assert "falling back to cloud control" in caplog.text
    assert any(
        record.levelname == "WARNING" and VIN in record.message
        for record in caplog.records
    )


async def test_vehicle_bluetooth_key_load_recovers_on_reload(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A vehicle degraded to cloud by a key-load failure regains BLE control on reload."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
        caplog.at_level(logging.WARNING),
    ):
        mock_parent.return_value.get_private_key = AsyncMock(
            side_effect=OSError("disk gone")
        )
        mock_parent.return_value.vehicles.createBluetooth.return_value = MagicMock()

        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert not isinstance(entry.runtime_data.vehicles[0].api, VehicleRouter)
        assert "falling back to cloud control" in caplog.text

        # The key becomes readable again; a reload must restore local Bluetooth control.
        mock_parent.return_value.get_private_key = AsyncMock()
        caplog.clear()

        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert isinstance(entry.runtime_data.vehicles[0].api, VehicleRouter)
    assert "falling back to cloud control" not in caplog.text


@asynccontextmanager
async def _paired_entry(
    hass: HomeAssistant, ble_lookup: MagicMock
) -> AsyncIterator[tuple[VehicleRouter, AsyncMock, AsyncMock]]:
    """Set up a BLE-paired entry, yielding its router and both backends."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    bluetooth_vehicle = AsyncMock(spec=VehicleBluetooth)
    bluetooth_vehicle.set_device = MagicMock()

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            ble_lookup,
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = (
            bluetooth_vehicle
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        router = entry.runtime_data.vehicles[0].api
        cloud = AsyncMock(return_value=CLOUD_RESULT)
        router.secondary.flash_lights = cloud
        yield router, bluetooth_vehicle, cloud

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_vehicle_bluetooth_out_of_range(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A paired vehicle out of range skips Bluetooth and logs why."""
    with patch(
        "homeassistant.components.teslemetry.async_address_reachability_diagnostics",
        return_value="unknown (never seen by any scanner)",
    ) as mock_diagnostics:
        async with _paired_entry(hass, MagicMock(return_value=None)) as (
            router,
            bluetooth_vehicle,
            cloud,
        ):
            assert isinstance(router, VehicleRouter)

            assert await router.flash_lights() == CLOUD_RESULT

            cloud.assert_awaited_once()
            bluetooth_vehicle.flash_lights.assert_not_called()

    mock_diagnostics.assert_called_with(
        hass, ADDRESS, BluetoothReachabilityIntent.CONNECTION
    )
    assert (
        f"Vehicle {VIN} is not reachable over Bluetooth, using cloud: "
        "unknown (never seen by any scanner)"
    ) in caplog.text


async def test_vehicle_router_resumes_bluetooth_when_vehicle_returns(
    hass: HomeAssistant,
) -> None:
    """A vehicle away at setup routes locally again once it comes home."""
    ble_lookup = MagicMock(return_value=None)

    async with _paired_entry(hass, ble_lookup) as (router, bluetooth_vehicle, cloud):
        bluetooth_vehicle.flash_lights.return_value = BLE_RESULT

        assert await router.flash_lights() == CLOUD_RESULT
        bluetooth_vehicle.flash_lights.assert_not_called()

        ble_lookup.return_value = MagicMock()

        assert await router.flash_lights() == BLE_RESULT
        bluetooth_vehicle.flash_lights.assert_awaited_once()
        cloud.assert_awaited_once()


async def test_vehicle_router_falls_back_when_vehicle_leaves(
    hass: HomeAssistant,
) -> None:
    """A vehicle in range at setup routes to cloud once it drives away."""
    ble_lookup = MagicMock(return_value=MagicMock())

    async with _paired_entry(hass, ble_lookup) as (router, bluetooth_vehicle, cloud):
        bluetooth_vehicle.flash_lights.return_value = BLE_RESULT

        assert await router.flash_lights() == BLE_RESULT
        cloud.assert_not_called()

        ble_lookup.return_value = None

        assert await router.flash_lights() == CLOUD_RESULT
        cloud.assert_awaited_once()
        bluetooth_vehicle.flash_lights.assert_awaited_once()


async def test_vehicle_router_refreshes_device_handle(hass: HomeAssistant) -> None:
    """Each command refreshes the BLE handle from the cache before connecting."""
    first_device = MagicMock()
    second_device = MagicMock()
    ble_lookup = MagicMock(return_value=first_device)

    async with _paired_entry(hass, ble_lookup) as (router, bluetooth_vehicle, _cloud):
        await router.flash_lights()
        bluetooth_vehicle.set_device.assert_called_once_with(first_device)

        ble_lookup.return_value = second_device
        await router.flash_lights()

        bluetooth_vehicle.set_device.assert_called_with(second_device)


async def test_vehicle_router_fails_over_on_stale_cache_hit(
    hass: HomeAssistant,
) -> None:
    """A cache entry outliving the vehicle costs one failed attempt, not a failure."""
    async with _paired_entry(hass, MagicMock(return_value=MagicMock())) as (
        router,
        bluetooth_vehicle,
        cloud,
    ):
        bluetooth_vehicle.flash_lights.side_effect = BluetoothTransportError()

        assert await router.flash_lights() == CLOUD_RESULT

        bluetooth_vehicle.flash_lights.assert_awaited_once()
        cloud.assert_awaited_once()


async def test_vehicle_paired_but_never_seen(hass: HomeAssistant) -> None:
    """A paired vehicle never seen by Bluetooth is built without a device handle."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            MagicMock(return_value=None),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = AsyncMock(
            spec=VehicleBluetooth
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert (
            "device"
            not in mock_parent.return_value.vehicles.createBluetooth.call_args.kwargs
        )

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize(
    "disconnect_error",
    [None, BleakError("boom")],
    ids=["clean", "error_swallowed"],
)
async def test_unload_disconnects_bluetooth(
    hass: HomeAssistant, disconnect_error: Exception | None
) -> None:
    """Unloading a routed entry disconnects its Bluetooth backend, errors and all."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    bluetooth_vehicle = AsyncMock(spec=VehicleBluetooth)
    bluetooth_vehicle.disconnect = AsyncMock(side_effect=disconnect_error)

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = (
            bluetooth_vehicle
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert isinstance(entry.runtime_data.vehicles[0].api, VehicleRouter)

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    bluetooth_vehicle.disconnect.assert_awaited_once()


async def test_unload_never_connected_bluetooth(hass: HomeAssistant) -> None:
    """Unloading a paired vehicle that was never in range does not raise."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    bluetooth_vehicle = AsyncMock(spec=VehicleBluetooth)

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=None,
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = (
            bluetooth_vehicle
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    bluetooth_vehicle.disconnect.assert_awaited_once()


async def test_ble_broadcast_updates_stream_backed_entity(hass: HomeAssistant) -> None:
    """A paired vehicle's Bluetooth broadcast reaches its stream-backed lock entity."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    bluetooth_vehicle = AsyncMock(spec=VehicleBluetooth)
    lock_callbacks: list[Callable[[int], None]] = []
    bluetooth_vehicle.listen_vehicle_lock_state.side_effect = lambda callback: (
        lock_callbacks.append(callback) or MagicMock()
    )

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.LOCK]),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = (
            bluetooth_vehicle
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert lock_callbacks
        assert hass.states.get("lock.test_lock").state == STATE_UNKNOWN

        lock_callbacks[0](vcsec_pb2.VEHICLELOCKSTATE_LOCKED)
        await hass.async_block_till_done()

    assert hass.states.get("lock.test_lock").state == LockState.LOCKED


async def test_unload_stops_ble_broadcast_glue(hass: HomeAssistant) -> None:
    """Unloading a routed entry stops its BLE broadcast glue."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    bluetooth_vehicle = AsyncMock(spec=VehicleBluetooth)

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
        patch.object(BleBroadcastStreamGlue, "stop", autospec=True) as mock_stop,
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = (
            bluetooth_vehicle
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    mock_stop.assert_called_once()


async def test_setup_failure_after_glue_construction_stops_it(
    hass: HomeAssistant,
) -> None:
    """A setup failure after the BLE glue is built still unsubscribes it."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    bluetooth_vehicle = AsyncMock(spec=VehicleBluetooth)

    # async_unload_entry is never called on a failed setup, only async_on_unload callbacks.
    with (
        patch(
            "homeassistant.components.teslemetry.async_setup_stream",
            side_effect=ConfigEntryNotReady("boom"),
        ),
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
        patch.object(BleBroadcastStreamGlue, "stop", autospec=True) as mock_stop,
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = (
            bluetooth_vehicle
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    mock_stop.assert_called_once()


async def test_unload_disconnect_timeout(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A hung Bluetooth disconnect cannot block unload past the timeout."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    bluetooth_vehicle = AsyncMock(spec=VehicleBluetooth)
    never_set = asyncio.Event()

    async def _hang(*args: object, **kwargs: object) -> None:
        await never_set.wait()

    bluetooth_vehicle.disconnect = AsyncMock(side_effect=_hang)

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
        patch("homeassistant.components.teslemetry.BLE_DISCONNECT_TIMEOUT", 0),
        caplog.at_level(logging.WARNING),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = (
            bluetooth_vehicle
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    bluetooth_vehicle.disconnect.assert_awaited_once()
    assert "timed out after 0s" in caplog.text


async def test_unload_disconnect_instant_timeout(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A TimeoutError raised by disconnect() itself is not mistaken for the deadline."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    bluetooth_vehicle = AsyncMock(spec=VehicleBluetooth)
    bluetooth_vehicle.disconnect = AsyncMock(side_effect=TimeoutError("device busy"))

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
        caplog.at_level(logging.WARNING),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = (
            bluetooth_vehicle
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    bluetooth_vehicle.disconnect.assert_awaited_once()
    assert "Error disconnecting Bluetooth for" in caplog.text
    assert "device busy" in caplog.text
    assert "timed out after" not in caplog.text


async def test_ble_parent_shared_and_cached(hass: HomeAssistant) -> None:
    """The BLE parent (holding the private key) is created once and reused."""
    with patch(
        "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
    ) as mock_parent:
        mock_parent.return_value.get_private_key = AsyncMock()
        first = await async_get_ble_parent(hass)
        second = await async_get_ble_parent(hass)

    assert first is second
    mock_parent.assert_called_once()
    mock_parent.return_value.get_private_key.assert_awaited_once()


async def test_ble_parent_concurrent_first_init(hass: HomeAssistant) -> None:
    """Concurrent first-time callers still create and load the key exactly once."""

    async def _get_private_key(path: str) -> None:
        await asyncio.sleep(0)

    with patch(
        "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
    ) as mock_parent:
        mock_parent.return_value.get_private_key = AsyncMock(
            side_effect=_get_private_key
        )
        parents = await asyncio.gather(*(async_get_ble_parent(hass) for _ in range(5)))

    assert all(parent is parents[0] for parent in parents)
    mock_parent.assert_called_once()
    mock_parent.return_value.get_private_key.assert_awaited_once()


async def test_router_does_not_fail_over_on_unconfirmed() -> None:
    """An unconfirmed BLE command is never replayed on the cloud backend."""
    bluetooth = AsyncMock()
    bluetooth.actuate_trunk = AsyncMock(side_effect=BluetoothUnconfirmedCommand())
    cloud = AsyncMock()
    cloud.actuate_trunk = AsyncMock(return_value={"response": {"result": True}})
    router = VehicleRouter(bluetooth, cloud)

    with pytest.raises(BluetoothUnconfirmedCommand):
        await router.actuate_trunk()

    cloud.actuate_trunk.assert_not_called()


async def test_router_fails_over_on_command_failed() -> None:
    """A command proven not to have applied over BLE fails over to the cloud."""
    bluetooth = AsyncMock()
    bluetooth.actuate_trunk = AsyncMock(side_effect=BluetoothCommandFailed())
    cloud = AsyncMock()
    cloud.actuate_trunk = AsyncMock(return_value={"response": {"result": True}})
    router = VehicleRouter(bluetooth, cloud)

    result = await router.actuate_trunk()

    assert result == {"response": {"result": True}}
    bluetooth.actuate_trunk.assert_awaited_once()
    cloud.actuate_trunk.assert_awaited_once()


async def _setup_paired_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up an entry whose only account vehicle is already BLE-paired."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=None,
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = AsyncMock(
            spec=VehicleBluetooth
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_subentry_removal_reloads(hass: HomeAssistant) -> None:
    """Removing a vehicle subentry reloads once; later updates do not re-schedule."""
    entry = await _setup_paired_entry(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)[0].subentry_id

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        assert hass.config_entries.async_remove_subentry(entry, subentry_id)
        await hass.async_block_till_done()

        # A later entry update before the reload runs must not re-schedule it.
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "marker": True}
        )
        await hass.async_block_till_done()

    mock_reload.assert_called_once_with(entry.entry_id)


async def test_vehicle_subentry_data_change_reloads_once(hass: HomeAssistant) -> None:
    """Changing a vehicle subentry's address reloads once; an unchanged update does not."""
    entry = await _setup_paired_entry(hass)
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)[0]

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        hass.config_entries.async_update_subentry(
            entry, subentry, data={**subentry.data, CONF_ADDRESS: "AA:BB:CC:DD:EE:99"}
        )
        await hass.async_block_till_done()
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "marker": True}
        )
        await hass.async_block_till_done()

    mock_reload.assert_called_once_with(entry.entry_id)


async def test_subentry_removal_keeps_vehicle_device_and_entities(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Removing a vehicle subentry leaves the cloud vehicle device and entities intact."""
    entry = mock_ble_config_entry()
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=None,
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = AsyncMock(
            spec=VehicleBluetooth
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)[0].subentry_id

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VIN), entry.entry_id
    )
    assert device is not None
    # The device and its entities belong to the parent entry, never the subentry.
    assert device.config_subentry_id is None
    entities_before = er.async_entries_for_device(
        entity_registry, device.id, include_disabled_entities=True
    )
    assert entities_before
    assert all(entity.config_subentry_id is None for entity in entities_before)
    unique_ids_before = {entity.unique_id for entity in entities_before}

    # Patch the reload so only the subentry removal itself is exercised here.
    with patch.object(hass.config_entries, "async_schedule_reload"):
        assert hass.config_entries.async_remove_subentry(entry, subentry_id)
        await hass.async_block_till_done()

    # The vehicle device and every entity on it survive the removal.
    device_after = device_registry.async_get_device_by_identifier(
        (DOMAIN, VIN), entry.entry_id
    )
    assert device_after is not None
    assert device_after.id == device.id
    entities_after = er.async_entries_for_device(
        entity_registry, device_after.id, include_disabled_entities=True
    )
    assert {entity.unique_id for entity in entities_after} == unique_ids_before


async def test_no_subentry_auto_created_at_setup(hass: HomeAssistant) -> None:
    """Setup never auto-creates a Bluetooth subentry for account vehicles."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    with patch("homeassistant.components.teslemetry.PLATFORMS", []):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert not entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)


async def test_user_subentry_persists_across_reload(hass: HomeAssistant) -> None:
    """A paired vehicle subentry survives a reload even if its vehicle leaves the account."""
    entry = await _setup_paired_entry(hass)
    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)[0].subentry_id

    # The vehicle drops off the account, so setup builds no vehicle for it, yet
    # the user-added subentry (with its stored credentials) must not be removed.
    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.products",
            return_value={"response": []},
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
    assert len(subentries) == 1
    assert subentries[0].subentry_id == subentry_id
    assert subentries[0].data == {CONF_VIN: VIN, CONF_ADDRESS: ADDRESS}


async def test_labs_charge_on_solar_toggle_triggers_reload(
    hass: HomeAssistant,
) -> None:
    """Test labs charge-on-solar feature toggle schedules an integration reload."""
    assert await async_setup_component(hass, "labs", {})
    entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        await async_update_preview_feature(
            hass, DOMAIN, LABS_CHARGE_ON_SOLAR_FEATURE, True
        )
        await hass.async_block_till_done()

    mock_reload.assert_called_once_with(entry.entry_id)


async def test_charge_on_solar_settings_removed_with_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test the charge-on-solar settings are stored per entry and removed with it."""
    assert await async_setup_component(hass, "labs", {})
    await async_update_preview_feature(hass, DOMAIN, LABS_CHARGE_ON_SOLAR_FEATURE, True)
    entry = await setup_platform(hass, [Platform.NUMBER])
    storage_key = f"{DOMAIN}.charge_on_solar.{entry.entry_id}"

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: "number.test_charge_on_solar_lower_limit",
            NumberServiceArgument.VALUE: 35,
        },
        blocking=True,
    )
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass_storage[storage_key]["data"] == {
        VIN: {"enabled": None, "lower_limit": 35, "charge_limit_soc": None}
    }

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert storage_key not in hass_storage


# A paired site's local live_status reading.
_LOCAL_LIVE_STATUS = {
    "response": {
        "solar_power": 2000,
        "energy_left": 20000,
        "total_pack_energy": 40000,
        "percentage_charged": 80.0,
        "backup_capable": None,
        "battery_power": 3000,
        "load_power": 4000,
        "grid_status": "Inactive",
        "grid_services_active": None,
        "grid_power": 1000,
        "grid_services_power": None,
        "generator_power": 500,
        "island_status": "off_grid",
        "storm_mode_active": None,
        "timestamp": None,
        "wall_connectors": None,
    }
}

# Expected entity states once _LOCAL_LIVE_STATUS is merged over the cloud fixture.
_LOCAL_LIVE_STATES = {
    "sensor.energy_site_solar_power": "2.0",
    "sensor.energy_site_energy_left": "20.0",
    "sensor.energy_site_total_pack_energy": "40.0",
    "sensor.energy_site_percentage_charged": "80.0",
    "sensor.energy_site_battery_power": "3.0",
    "sensor.energy_site_load_power": "4.0",
    "sensor.energy_site_grid_power": "1.0",
    "sensor.energy_site_generator_power": "0.5",
    "sensor.energy_site_island_status": "off_grid",
    "binary_sensor.energy_site_grid_status": STATE_OFF,
}


def _slim_site_info() -> dict[str, Any]:
    """Return the site_info stream document for the cloud fixture."""
    return {
        key: value
        for key, value in deepcopy(SITE_INFO["response"]).items()
        if key != "tariff_content_v2"
    }


async def _setup_energy_site_entry(
    hass: HomeAssistant, entry: MockConfigEntry, platforms: list[Platform]
) -> None:
    """Set up an energy site entry with only the given platforms."""
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", platforms),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


STREAM_GRACE = timedelta(seconds=STREAM_DISCONNECT_GRACE)


async def _tick(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    interval: timedelta,
    *,
    wait_background_tasks: bool = False,
) -> None:
    """Advance time by one interval and let the timers run."""
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=wait_background_tasks)


async def _tick_local_live(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, ticks: int
) -> None:
    """Advance time by ``ticks`` local live poll intervals."""
    for _ in range(ticks):
        await _tick(hass, freezer, ENERGY_LIVE_INTERVAL)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_paired_site_live_reads_merge_over_cloud(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """A paired site overlays the local live keys onto the cloud document."""
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    await _setup_energy_site_entry(
        hass, _entry_with_powerwall(), [Platform.SENSOR, Platform.BINARY_SENSOR]
    )

    # Before the first LAN poll the merge base is the cloud cold read.
    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    # The cloud does not report battery energy, so it waits for the gateway.
    assert hass.states.get("sensor.energy_site_energy_left").state == STATE_UNAVAILABLE

    await _tick_local_live(hass, freezer, 1)

    # One shared gateway read feeds every locally-owned entity.
    assert mock_powerwall_live_status.await_count == 1
    for entity_id, expected in _LOCAL_LIVE_STATES.items():
        assert hass.states.get(entity_id).state == expected

    # Keys the gateway cannot serve keep their cloud values rather than the
    # local None, so the merge never blanks a working cloud reading.
    assert hass.states.get("sensor.energy_site_grid_services_power").state == "0.0"
    assert hass.states.get("binary_sensor.energy_site_backup_capable").state == STATE_ON
    assert (
        hass.states.get("binary_sensor.energy_site_grid_services_active").state
        == STATE_OFF
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_paired_site_local_gap_keeps_cloud_value(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """A locally-owned key the gateway returns as None keeps its cloud value."""
    local = deepcopy(_LOCAL_LIVE_STATUS)
    local["response"]["solar_power"] = None
    mock_powerwall_live_status.side_effect = lambda: deepcopy(local)
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])

    await _tick_local_live(hass, freezer, 1)

    assert mock_powerwall_live_status.await_count == 1
    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    assert hass.states.get("sensor.energy_site_battery_power").state == "3.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("local_load_power", "expected"),
    [
        pytest.param(-3336, "-3.336", id="negative"),
        pytest.param(4000, "4.0", id="positive"),
    ],
)
async def test_paired_site_local_load_power_keeps_its_sign(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
    local_load_power: int,
    expected: str,
) -> None:
    """The gateway's load_power is shown as read, so the site's power totals add up."""
    local = deepcopy(_LOCAL_LIVE_STATUS)
    local["response"]["load_power"] = local_load_power
    mock_powerwall_live_status.side_effect = lambda: deepcopy(local)
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])

    await _tick_local_live(hass, freezer, 1)

    assert hass.states.get("sensor.energy_site_load_power").state == expected
    assert hass.states.get("sensor.energy_site_battery_power").state == "3.0"


async def test_paired_site_config_reads_merge_over_cloud(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_local_config: AsyncMock,
) -> None:
    """A paired site overlays the two local config keys onto the cloud site_info."""
    mock_powerwall_local_config.return_value = {
        "backup_reserve_percent": 20.0,
        "default_real_mode": "autonomous",
    }
    await _setup_energy_site_entry(
        hass, _entry_with_powerwall(), [Platform.NUMBER, Platform.SELECT]
    )

    # Before the first LAN poll the config-backed entities read the cloud.
    assert (
        hass.states.get("select.energy_site_operation_mode").state == "self_consumption"
    )

    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)

    assert mock_powerwall_local_config.await_count == 1
    assert hass.states.get("number.energy_site_backup_reserve").state == "20.0"
    assert hass.states.get("select.energy_site_operation_mode").state == "autonomous"
    # A cloud-only config key (not locally owned) keeps its cloud value.
    assert hass.states.get("select.energy_site_allow_export").state == "pv_only"


async def test_local_command_survives_site_info_push_before_next_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_local_config: AsyncMock,
    mock_energy_info_stream: MagicMock,
) -> None:
    """A locally-owned command value survives a cloud site_info push until the next LAN poll."""
    mock_powerwall_local_config.return_value = {
        "backup_reserve_percent": 20.0,
        "default_real_mode": "self_consumption",
    }
    await _setup_energy_site_entry(
        hass, _entry_with_powerwall(), [Platform.NUMBER, Platform.SELECT]
    )

    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert hass.states.get("number.energy_site_backup_reserve").state == "20.0"

    with patch(
        "tesla_fleet_api.tesla.powerwall.energysite.PowerwallEnergySite.backup",
        return_value=COMMAND_OK,
    ):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: "number.energy_site_backup_reserve",
                NumberServiceArgument.VALUE: 80,
            },
            blocking=True,
        )
    assert hass.states.get("number.energy_site_backup_reserve").state == "80"

    mock_energy_info_stream.send(_slim_site_info())
    await hass.async_block_till_done()

    assert hass.states.get("number.energy_site_backup_reserve").state == "80"


async def test_local_command_survives_poll_started_before_it(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_local_config: AsyncMock,
) -> None:
    """A LAN poll already in flight when a command lands does not revert it."""
    release = asyncio.Event()

    async def blocking_local_config() -> dict[str, Any]:
        await release.wait()
        return {"backup_reserve_percent": 20.0}

    mock_powerwall_local_config.side_effect = blocking_local_config
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.NUMBER])

    # The poll starts and blocks mid-read, before the command is issued.
    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert mock_powerwall_local_config.call_count == 1

    # A tick while that read is in flight does not start a second one.
    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert mock_powerwall_local_config.call_count == 1

    with patch(
        "tesla_fleet_api.tesla.powerwall.energysite.PowerwallEnergySite.backup",
        return_value=COMMAND_OK,
    ):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: "number.energy_site_backup_reserve",
                NumberServiceArgument.VALUE: 80,
            },
            blocking=True,
        )
    assert hass.states.get("number.energy_site_backup_reserve").state == "80"

    # Only now does the poll's pre-command snapshot resolve.
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("number.energy_site_backup_reserve").state == "80"


@pytest.mark.parametrize(
    ("platform", "command", "service_call", "entity_id", "commanded", "cloud"),
    [
        pytest.param(
            Platform.NUMBER,
            "backup",
            (
                NUMBER_DOMAIN,
                NumberService.SET_VALUE,
                {
                    TargetKey.ENTITY_ID: "number.energy_site_backup_reserve",
                    NumberServiceArgument.VALUE: 80,
                },
            ),
            "number.energy_site_backup_reserve",
            "80",
            "0",
            id="backup_reserve",
        ),
        pytest.param(
            Platform.SELECT,
            "operation",
            (
                SELECT_DOMAIN,
                SelectService.SELECT_OPTION,
                {
                    TargetKey.ENTITY_ID: "select.energy_site_operation_mode",
                    SelectServiceArgument.OPTION: "backup",
                },
            ),
            "select.energy_site_operation_mode",
            "backup",
            "self_consumption",
            id="operation_mode",
        ),
    ],
)
async def test_local_command_survives_failed_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_local_config: AsyncMock,
    mock_energy_info_stream: MagicMock,
    platform: Platform,
    command: str,
    service_call: tuple[str, str, dict[str, Any]],
    entity_id: str,
    commanded: str,
    cloud: str,
) -> None:
    """A locally-owned command value survives a failed LAN poll until the next cloud site_info."""
    mock_powerwall_local_config.return_value = {
        "backup_reserve_percent": 20.0,
        "default_real_mode": "autonomous",
    }
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [platform])
    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)

    with patch(
        f"tesla_fleet_api.tesla.powerwall.energysite.PowerwallEnergySite.{command}",
        return_value=COMMAND_OK,
    ):
        await hass.services.async_call(*service_call, blocking=True)
    assert hass.states.get(entity_id).state == commanded

    mock_powerwall_local_config.side_effect = PowerwallError("gateway unreachable")
    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert mock_powerwall_local_config.await_count == 2
    assert hass.states.get(entity_id).state == commanded

    # With the gateway still down, the next cloud report releases the hold.
    mock_energy_info_stream.send(_slim_site_info())
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == cloud


@pytest.mark.parametrize(
    (
        "platform",
        "command",
        "service_call",
        "entity_id",
        "cloud",
        "baseline",
        "commanded",
        "next_local_config",
        "after_poll",
        "after_failed_poll",
    ),
    [
        pytest.param(
            Platform.NUMBER,
            "backup",
            (
                NUMBER_DOMAIN,
                NumberService.SET_VALUE,
                {
                    TargetKey.ENTITY_ID: "number.energy_site_backup_reserve",
                    NumberServiceArgument.VALUE: 80,
                },
            ),
            "number.energy_site_backup_reserve",
            "0",
            "20.0",
            "80",
            {"backup_reserve_percent": 35.0},
            "35.0",
            "0",
            id="backup_reserve_reported_then_falls_back_to_cloud",
        ),
        pytest.param(
            Platform.SELECT,
            "operation",
            (
                SELECT_DOMAIN,
                SelectService.SELECT_OPTION,
                {
                    TargetKey.ENTITY_ID: "select.energy_site_operation_mode",
                    SelectServiceArgument.OPTION: "backup",
                },
            ),
            "select.energy_site_operation_mode",
            "self_consumption",
            "autonomous",
            "backup",
            {"default_real_mode": "autonomous"},
            "autonomous",
            "self_consumption",
            id="operation_mode_reported_then_falls_back_to_cloud",
        ),
        pytest.param(
            Platform.NUMBER,
            "backup",
            (
                NUMBER_DOMAIN,
                NumberService.SET_VALUE,
                {
                    TargetKey.ENTITY_ID: "number.energy_site_backup_reserve",
                    NumberServiceArgument.VALUE: 80,
                },
            ),
            "number.energy_site_backup_reserve",
            "0",
            "20.0",
            "80",
            {"default_real_mode": "autonomous"},
            "80",
            "80",
            id="backup_reserve_unreported_stays_held",
        ),
        pytest.param(
            Platform.SELECT,
            "operation",
            (
                SELECT_DOMAIN,
                SelectService.SELECT_OPTION,
                {
                    TargetKey.ENTITY_ID: "select.energy_site_operation_mode",
                    SelectServiceArgument.OPTION: "backup",
                },
            ),
            "select.energy_site_operation_mode",
            "self_consumption",
            "autonomous",
            "backup",
            {"backup_reserve_percent": 35.0},
            "backup",
            "backup",
            id="operation_mode_unreported_stays_held",
        ),
    ],
)
async def test_local_command_released_by_reporting_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_local_config: AsyncMock,
    platform: Platform,
    command: str,
    service_call: tuple[str, str, dict[str, Any]],
    entity_id: str,
    cloud: str,
    baseline: str,
    commanded: str,
    next_local_config: dict[str, float | str],
    after_poll: str,
    after_failed_poll: str,
) -> None:
    """A locally-owned command value is held only until a LAN poll reports that key."""
    mock_powerwall_local_config.return_value = {
        "backup_reserve_percent": 20.0,
        "default_real_mode": "autonomous",
    }
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [platform])
    assert hass.states.get(entity_id).state == cloud

    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert mock_powerwall_local_config.await_count == 1
    assert hass.states.get(entity_id).state == baseline

    with patch(
        f"tesla_fleet_api.tesla.powerwall.energysite.PowerwallEnergySite.{command}",
        return_value=COMMAND_OK,
    ):
        await hass.services.async_call(*service_call, blocking=True)
    assert hass.states.get(entity_id).state == commanded

    mock_powerwall_local_config.return_value = next_local_config
    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert mock_powerwall_local_config.await_count == 2
    assert hass.states.get(entity_id).state == after_poll

    # The failed poll drops the local values, leaving the last cloud site_info
    # under whatever command value is still held.
    mock_powerwall_local_config.side_effect = PowerwallError("gateway unreachable")
    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert mock_powerwall_local_config.await_count == 3
    assert hass.states.get(entity_id).state == after_failed_poll


async def _push_site_info(
    hass: HomeAssistant, mock_energy_info_stream: MagicMock, entity_id: str
) -> None:
    """Deliver the cloud site_info, with the off-grid reserve at 50, by stream."""
    slim_site_info = _slim_site_info()
    slim_site_info["off_grid_vehicle_charging_reserve_percent"] = 50
    mock_energy_info_stream.send(slim_site_info)
    await hass.async_block_till_done()


async def _refresh_site_info(
    hass: HomeAssistant, mock_energy_info_stream: MagicMock, entity_id: str
) -> None:
    """Deliver the cloud site_info by a manual entity refresh."""
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: entity_id},
        blocking=True,
    )


@pytest.mark.parametrize(
    "entry_factory",
    [
        pytest.param(_entry_with_powerwall, id="paired"),
        pytest.param(mock_config_entry, id="unpaired"),
    ],
)
@pytest.mark.parametrize(
    "release",
    [
        pytest.param(_push_site_info, id="stream"),
        pytest.param(_refresh_site_info, id="refresh"),
    ],
)
@pytest.mark.parametrize(
    ("platform", "command", "service_call", "entity_id", "commanded", "confirmed"),
    [
        pytest.param(
            Platform.NUMBER,
            "off_grid_vehicle_charging_reserve",
            (
                NUMBER_DOMAIN,
                NumberService.SET_VALUE,
                {
                    TargetKey.ENTITY_ID: "number.energy_site_off_grid_reserve",
                    NumberServiceArgument.VALUE: 88,
                },
            ),
            "number.energy_site_off_grid_reserve",
            "88",
            "50",
            id="off_grid_reserve",
        ),
        pytest.param(
            Platform.SWITCH,
            "storm_mode",
            (
                SWITCH_DOMAIN,
                SwitchService.TURN_OFF,
                {TargetKey.ENTITY_ID: "switch.energy_site_storm_watch"},
            ),
            "switch.energy_site_storm_watch",
            STATE_OFF,
            STATE_ON,
            id="storm_watch",
        ),
        pytest.param(
            Platform.SWITCH,
            "grid_import_export",
            (
                SWITCH_DOMAIN,
                SwitchService.TURN_ON,
                {TargetKey.ENTITY_ID: "switch.energy_site_allow_charging_from_grid"},
            ),
            "switch.energy_site_allow_charging_from_grid",
            STATE_ON,
            STATE_OFF,
            id="allow_charging_from_grid",
        ),
        pytest.param(
            Platform.SELECT,
            "grid_import_export",
            (
                SELECT_DOMAIN,
                SelectService.SELECT_OPTION,
                {
                    TargetKey.ENTITY_ID: "select.energy_site_allow_export",
                    SelectServiceArgument.OPTION: EnergyExportMode.NEVER,
                },
            ),
            "select.energy_site_allow_export",
            EnergyExportMode.NEVER,
            EnergyExportMode.PV_ONLY,
            id="allow_export",
        ),
    ],
)
async def test_cloud_owned_command_value_held_until_cloud_site_info(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_site_info: AsyncMock,
    mock_energy_info_stream: MagicMock,
    mock_energy_tariff_stream: MagicMock,
    entry_factory: Callable[[], MockConfigEntry],
    release: Callable[[HomeAssistant, MagicMock, str], Awaitable[None]],
    platform: Platform,
    command: str,
    service_call: tuple[str, str, dict[str, Any]],
    entity_id: str,
    commanded: str,
    confirmed: str,
) -> None:
    """A cloud-owned command value holds through other updates until the next cloud site_info."""
    site_info = deepcopy(SITE_INFO)
    site_info["response"]["off_grid_vehicle_charging_reserve_percent"] = 20
    mock_site_info.side_effect = lambda: deepcopy(site_info)
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await _setup_energy_site_entry(hass, entry_factory(), [platform])

    with (
        patch(
            f"tesla_fleet_api.tesla.powerwall.energysite.PowerwallEnergySite.{command}",
            return_value=COMMAND_OK,
        ),
        patch(
            f"tesla_fleet_api.tesla.energysite.EnergySite.{command}",
            return_value=COMMAND_OK,
        ),
    ):
        await hass.services.async_call(*service_call, blocking=True)
    assert hass.states.get(entity_id).state == commanded

    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert hass.states.get(entity_id).state == commanded

    # A tariff push republishes the coordinator view without a new site_info.
    mock_energy_tariff_stream.send(None)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == commanded

    # The cloud has not taken the command, and the off-grid reserve moved.
    site_info["response"]["off_grid_vehicle_charging_reserve_percent"] = 50
    await release(hass, mock_energy_info_stream, entity_id)

    assert hass.states.get(entity_id).state == confirmed


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cloud_push_before_first_local_poll_sets_owned_key(
    hass: HomeAssistant,
    mock_powerwall_live_status: AsyncMock,
    mock_energy_live_stream: MagicMock,
) -> None:
    """Until the first LAN poll a locally-owned key follows the cloud stream."""
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])

    push = deepcopy(LIVE_STATUS["response"])
    push["solar_power"] = 456
    mock_energy_live_stream.send(push)
    await hass.async_block_till_done()

    assert mock_powerwall_live_status.await_count == 0
    assert hass.states.get("sensor.energy_site_solar_power").state == "0.456"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cloud_push_between_local_ticks_keeps_owned_key(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
    mock_energy_live_stream: MagicMock,
) -> None:
    """A cloud stream push does not revert a locally-owned key while local is healthy."""
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])

    await _tick_local_live(hass, freezer, 1)
    assert hass.states.get("sensor.energy_site_solar_power").state == "2.0"

    push = deepcopy(LIVE_STATUS["response"])
    push["solar_power"] = 9999
    push["grid_services_power"] = 7000
    mock_energy_live_stream.send(push)
    await hass.async_block_till_done()

    # The owned key keeps the local reading while the cloud-only key takes the
    # push, so the push was merged rather than dropped or published raw.
    assert hass.states.get("sensor.energy_site_solar_power").state == "2.0"
    assert hass.states.get("sensor.energy_site_grid_services_power").state == "7.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_paired_site_manual_refresh_merges_and_keeps_cloud_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_live_status: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """A manual refresh on a paired site publishes merged data and keeps its cloud read."""
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])

    await _tick_local_live(hass, freezer, 1)
    assert hass.states.get("sensor.energy_site_solar_power").state == "2.0"

    refreshed = deepcopy(LIVE_STATUS)
    refreshed["response"]["solar_power"] = 9999
    refreshed["response"]["grid_services_power"] = 7000
    mock_live_status.side_effect = lambda: deepcopy(refreshed)
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: "sensor.energy_site_grid_services_power"},
        blocking=True,
    )

    assert hass.states.get("sensor.energy_site_solar_power").state == "2.0"
    assert hass.states.get("sensor.energy_site_grid_services_power").state == "7.0"

    # The next local poll re-merges against the refreshed cloud read, not the
    # snapshot from before the refresh.
    await _tick_local_live(hass, freezer, 1)

    assert mock_powerwall_live_status.await_count == 2
    assert hass.states.get("sensor.energy_site_grid_services_power").state == "7.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unpaired_site_manual_refresh_publishes_cloud_read(
    hass: HomeAssistant,
    mock_live_status: AsyncMock,
) -> None:
    """A manual refresh on an unpaired site publishes the refreshed cloud read."""
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await setup_platform(hass, [Platform.SENSOR])

    refreshed = deepcopy(LIVE_STATUS)
    refreshed["response"]["solar_power"] = 9999
    mock_live_status.side_effect = lambda: deepcopy(refreshed)
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: "sensor.energy_site_solar_power"},
        blocking=True,
    )

    assert hass.states.get("sensor.energy_site_solar_power").state == "9.999"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_paired_site_live_read_failure_falls_back_and_recovers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """A failed local live poll falls back to cloud values and recovers."""
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    entry = _entry_with_powerwall()
    await _setup_energy_site_entry(hass, entry, [Platform.SENSOR])
    assert entry.state is ConfigEntryState.LOADED

    await _tick_local_live(hass, freezer, 1)
    assert hass.states.get("sensor.energy_site_solar_power").state == "2.0"

    mock_powerwall_live_status.side_effect = PowerwallError("gateway unreachable")
    await _tick_local_live(hass, freezer, 1)
    assert mock_powerwall_live_status.await_count == 2
    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    # Only the gateway reports battery energy, so it has no cloud fallback.
    assert hass.states.get("sensor.energy_site_energy_left").state == STATE_UNAVAILABLE

    # The next poll, backed off to two intervals, succeeds.
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    await _tick_local_live(hass, freezer, 2)

    assert mock_powerwall_live_status.await_count == 3
    assert hass.states.get("sensor.energy_site_solar_power").state == "2.0"
    assert hass.states.get("sensor.energy_site_energy_left").state == "20.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_paired_site_battery_energy_survives_stream_timeout(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """Battery energy read from the gateway stays available when the stream times out."""
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])

    await _tick(hass, freezer, ENERGY_LIVE_STREAM_TIMEOUT, wait_background_tasks=True)

    assert hass.states.get("sensor.energy_site_solar_power").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.energy_site_energy_left").state == "20.0"
    assert hass.states.get("sensor.energy_site_total_pack_energy").state == "40.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_paired_site_battery_energy_unknown_when_gateway_omits_it(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """A successful gateway read without battery energy shows unknown, not unavailable."""
    local_live_status = deepcopy(_LOCAL_LIVE_STATUS)
    local_live_status["response"]["energy_left"] = None
    del local_live_status["response"]["total_pack_energy"]
    mock_powerwall_live_status.side_effect = lambda: deepcopy(local_live_status)
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])

    await _tick_local_live(hass, freezer, 1)

    assert hass.states.get("sensor.energy_site_energy_left").state == STATE_UNKNOWN
    assert (
        hass.states.get("sensor.energy_site_total_pack_energy").state == STATE_UNKNOWN
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_paired_site_live_read_failures_back_off_and_reset(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """Repeated local live read failures double the poll gap to a cap, then reset."""
    mock_powerwall_live_status.side_effect = PowerwallError("gateway unreachable")
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])

    # Reads land 5, 10, 20, 40 and then a capped 60 seconds apart.
    for reads, gap in enumerate((1, 2, 4, 8, 12, 12), start=1):
        await _tick_local_live(hass, freezer, gap - 1)
        assert mock_powerwall_live_status.await_count == reads - 1
        await _tick_local_live(hass, freezer, 1)
        assert mock_powerwall_live_status.await_count == reads

    # The next read, still at the cap, succeeds and restores the 5s cadence.
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    await _tick_local_live(hass, freezer, 12)
    assert mock_powerwall_live_status.await_count == 7
    await _tick_local_live(hass, freezer, 2)

    assert mock_powerwall_live_status.await_count == 9
    assert hass.states.get("sensor.energy_site_solar_power").state == "2.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_paired_site_live_read_failure_logging(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """The first failed local live read warns, repeats log at debug, recovery at info."""
    mock_powerwall_live_status.side_effect = PowerwallError("gateway unreachable")

    def poll_log_levels() -> list[int]:
        return [
            record.levelno
            for record in caplog.records
            if record.getMessage().startswith("Local live poll")
        ]

    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])

    await _tick_local_live(hass, freezer, 1)
    assert poll_log_levels() == [logging.WARNING]

    await _tick_local_live(hass, freezer, 2)
    assert poll_log_levels() == [logging.WARNING, logging.DEBUG]

    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    await _tick_local_live(hass, freezer, 4)
    assert poll_log_levels() == [logging.WARNING, logging.DEBUG, logging.INFO]
    assert "Local live poll for 123456 recovered" in caplog.text

    # A healthy read logs nothing, and a later outage warns afresh.
    await _tick_local_live(hass, freezer, 1)
    mock_powerwall_live_status.side_effect = PowerwallError("gateway unreachable")
    await _tick_local_live(hass, freezer, 1)

    assert poll_log_levels() == [
        logging.WARNING,
        logging.DEBUG,
        logging.INFO,
        logging.WARNING,
    ]


async def test_paired_site_config_read_failure_falls_back_and_recovers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_local_config: AsyncMock,
) -> None:
    """A failed local config poll shows cloud values (never unavailable) and recovers."""
    mock_powerwall_local_config.return_value = {"default_real_mode": "autonomous"}
    entry = _entry_with_powerwall()
    await _setup_energy_site_entry(hass, entry, [Platform.SELECT])
    assert entry.state is ConfigEntryState.LOADED

    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert hass.states.get("select.energy_site_operation_mode").state == "autonomous"

    mock_powerwall_local_config.side_effect = PowerwallError("gateway unreachable")
    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert mock_powerwall_local_config.await_count == 2
    assert (
        hass.states.get("select.energy_site_operation_mode").state == "self_consumption"
    )

    mock_powerwall_local_config.side_effect = None
    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)

    assert mock_powerwall_local_config.await_count == 3
    assert hass.states.get("select.energy_site_operation_mode").state == "autonomous"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unpaired_site_reads_cloud_only(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
    mock_powerwall_local_config: AsyncMock,
) -> None:
    """An unpaired site never polls a gateway."""
    await setup_platform(hass, [Platform.SENSOR, Platform.SELECT])

    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL * 2)

    assert mock_powerwall_live_status.await_count == 0
    assert mock_powerwall_local_config.await_count == 0
    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    assert hass.states.get("sensor.energy_site_energy_left") is None
    assert hass.states.get("sensor.energy_site_total_pack_energy") is None
    assert (
        hass.states.get("select.energy_site_operation_mode").state == "self_consumption"
    )


async def test_paired_site_without_live_status_reads_config_only(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_live_status: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
    mock_powerwall_local_config: AsyncMock,
) -> None:
    """A paired site with no cloud live status still reads its config from the gateway."""
    mock_live_status.side_effect = lambda: {"response": ""}
    mock_powerwall_local_config.return_value = {"default_real_mode": "autonomous"}
    entry = _entry_with_powerwall()
    await _setup_energy_site_entry(hass, entry, [Platform.SENSOR, Platform.SELECT])
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.energy_site_grid_power") is None

    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)

    assert mock_powerwall_live_status.await_count == 0
    assert mock_powerwall_local_config.await_count == 1
    assert hass.states.get("select.energy_site_operation_mode").state == "autonomous"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_local_live_poll_survives_stream_push_storm(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
    mock_energy_live_stream: MagicMock,
) -> None:
    """The local live poll keeps its 5s cadence under a push every second."""
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])
    assert mock_powerwall_live_status.await_count == 0

    for second in range(1, 21):
        push = deepcopy(LIVE_STATUS["response"])
        push["solar_power"] = 1000 * second
        mock_energy_live_stream.send(push)
        await _tick(hass, freezer, timedelta(seconds=1))

    # The poll fired on each of its four boundaries, and the owned key reflects
    # the local reading, not the last push.
    assert mock_powerwall_live_status.await_count == 4
    assert hass.states.get("sensor.energy_site_solar_power").state == "2.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_overlapping_local_live_poll_skips_second_tick(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """A local live tick is skipped while the previous poll is still in flight."""
    release = asyncio.Event()

    async def blocking_live_status() -> dict[str, Any]:
        await release.wait()
        return deepcopy(_LOCAL_LIVE_STATUS)

    mock_powerwall_live_status.side_effect = blocking_live_status
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])

    await _tick_local_live(hass, freezer, 1)
    assert mock_powerwall_live_status.call_count == 1

    await _tick_local_live(hass, freezer, 1)
    assert mock_powerwall_live_status.call_count == 1

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_powerwall_live_status.await_count == 1
    assert hass.states.get("sensor.energy_site_solar_power").state == "2.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_paired_stream_push_restores_availability_after_disconnect(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
    mock_energy_live_stream: MagicMock,
) -> None:
    """A paired site's live entities come back with the next stream push after a drop."""
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SENSOR])
    assert hass.states.get("sensor.energy_site_grid_services_power").state == "0.0"

    mock_add_connection_listener.send(False)
    await _tick(hass, freezer, STREAM_GRACE)
    assert (
        hass.states.get("sensor.energy_site_grid_services_power").state
        == STATE_UNAVAILABLE
    )

    push = deepcopy(LIVE_STATUS["response"])
    push["grid_services_power"] = 7000
    mock_energy_live_stream.send(push)
    await hass.async_block_till_done()

    # The gateway cannot serve this key, so the push is what it reads whether or
    # not a LAN poll has run.
    assert hass.states.get("sensor.energy_site_grid_services_power").state == "7.0"


async def test_local_config_poll_does_not_clear_stream_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
    mock_energy_info_stream: MagicMock,
    mock_powerwall_local_config: AsyncMock,
) -> None:
    """A local config poll leaves cloud-only entities unavailable while the stream is down."""
    mock_powerwall_local_config.return_value = {"default_real_mode": "autonomous"}
    await _setup_energy_site_entry(hass, _entry_with_powerwall(), [Platform.SELECT])

    mock_add_connection_listener.send(False)
    await _tick(hass, freezer, STREAM_GRACE)
    assert (
        hass.states.get("select.energy_site_operation_mode").state == STATE_UNAVAILABLE
    )
    assert hass.states.get("select.energy_site_allow_export").state == STATE_UNAVAILABLE

    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL)
    assert mock_powerwall_local_config.await_count == 1
    assert hass.states.get("select.energy_site_allow_export").state == STATE_UNAVAILABLE

    mock_energy_info_stream.send(_slim_site_info())
    await hass.async_block_till_done()

    assert hass.states.get("select.energy_site_allow_export").state == "pv_only"
    # The cloud document says self_consumption; the local overlay still wins.
    assert hass.states.get("select.energy_site_operation_mode").state == "autonomous"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_failing_energy_site_gateway_not_polled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_site_info: AsyncMock,
    mock_powerwall_live_status: AsyncMock,
    mock_powerwall_local_config: AsyncMock,
) -> None:
    """Test a paired gateway is not polled while its energy site cannot be read."""
    mock_site_info.side_effect = BadGateway
    entry = _entry_with_powerwall()
    await _setup_energy_site_entry(hass, entry, [Platform.SENSOR])
    assert entry.state is ConfigEntryState.LOADED

    await _tick(hass, freezer, ENERGY_CONFIG_INTERVAL, wait_background_tasks=True)

    mock_powerwall_live_status.assert_not_called()
    mock_powerwall_local_config.assert_not_called()


async def test_local_poll_timer_cancelled_on_unload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_live_status: AsyncMock,
) -> None:
    """Unloading the entry stops the local poll."""
    mock_powerwall_live_status.side_effect = lambda: deepcopy(_LOCAL_LIVE_STATUS)
    entry = _entry_with_powerwall()
    await _setup_energy_site_entry(hass, entry, [Platform.SENSOR])

    await _tick_local_live(hass, freezer, 1)
    assert mock_powerwall_live_status.await_count == 1

    with patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    await _tick_local_live(hass, freezer, 1)
    assert mock_powerwall_live_status.await_count == 1
