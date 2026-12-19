"""Tests for the yolink integration."""

from http import HTTPStatus
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from yolink.auth_mgr import YoLinkAuthMgr
from yolink.const import (
    ATTR_DEVICE_SMART_REMOTER,
    ATTR_DEVICE_SPEAKER_HUB,
    OAUTH2_TOKEN,
)
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.exception import (
    YoLinkAuthFailError,
    YoLinkClientError,
    YoLinkConnectionError,
)
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.yolink.api import YoLinkHomeInfo
from homeassistant.components.yolink.const import (
    AUTH_TYPE_OAUTH,
    AUTH_TYPE_UAC,
    CONF_AUTH_TYPE,
    CONF_HOME_ID,
    CONF_SECRET_KEY,
    CONF_UAID,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)
from homeassistant.setup import async_setup_component

from .conftest import TEST_SECRET_KEY, TEST_UAID, build_yolink_home

OAUTH_ENTRY_DATA = {
    "auth_implementation": DOMAIN,
    "token": {
        "refresh_token": "mock-refresh-token",
        "access_token": "mock-access-token",
        "type": "Bearer",
        "expires_in": 60,
        "expires_at": 0,
        "scope": "create",
    },
}


MIGRATION_AUTH_FAILED = (
    "YoLink rejected the authentication while migrating this entry. "
    "Remove the integration and add it again"
)


def _add_legacy_oauth_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Add an OAuth2 entry of the first version, which is migrated on setup."""
    entry = MockConfigEntry(
        unique_id=DOMAIN,
        domain=DOMAIN,
        version=1,
        data=OAUTH_ENTRY_DATA,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager", "mock_yolink_home")
async def test_device_remove_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we can only remove a device that no longer exists."""

    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "stale_device_id")},
    )
    device_entries = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )

    assert len(device_entries) == 1
    device_entry = device_entries[0]
    assert device_entry.identifiers == {(DOMAIN, "stale_device_id")}

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_entries = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(device_entries) == 0


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager", "mock_yolink_home")
async def test_oauth_implementation_not_available(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that an unavailable OAuth implementation raises ConfigEntryNotReady."""
    assert await async_setup_component(hass, "cloud", {})

    with patch(
        "homeassistant.components.yolink.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_uac_setup_and_unload(
    hass: HomeAssistant,
    mock_uac_config_entry: MockConfigEntry,
    mock_yolink_home: AsyncMock,
    mock_uac_auth_mgr: MagicMock,
) -> None:
    """Test UAC config entry setup and unload."""
    assert await hass.config_entries.async_setup(mock_uac_config_entry.entry_id)

    assert mock_uac_config_entry.state is ConfigEntryState.LOADED

    # The credentials of the entry are the ones the manager authenticates with.
    mock_uac_auth_mgr.assert_called_once_with(ANY, TEST_UAID, TEST_SECRET_KEY)
    mock_yolink_home.assert_called_once_with(mock_uac_auth_mgr.return_value)
    mock_yolink_home.return_value.async_setup.assert_awaited_once_with(ANY)

    assert await hass.config_entries.async_unload(mock_uac_config_entry.entry_id)
    assert mock_uac_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_yolink_home.return_value.async_unload.assert_awaited_once()


async def test_uac_entries_are_isolated(
    hass: HomeAssistant,
    mock_uac_config_entry: MockConfigEntry,
    mock_yolink_home: AsyncMock,
) -> None:
    """Test loaded entries do not share their home or authentication."""
    second_entry = MockConfigEntry(
        unique_id="home_22222",
        domain=DOMAIN,
        title="Second Home",
        version=2,
        data={
            CONF_AUTH_TYPE: AUTH_TYPE_UAC,
            CONF_UAID: "second-uaid",
            CONF_SECRET_KEY: "second-secret",
            CONF_HOME_ID: "home_22222",
        },
    )
    second_entry.add_to_hass(hass)
    mock_yolink_home.side_effect = build_yolink_home

    # Setting up the component loads every entry of the domain.
    assert await hass.config_entries.async_setup(mock_uac_config_entry.entry_id)

    assert mock_uac_config_entry.state is ConfigEntryState.LOADED
    assert second_entry.state is ConfigEntryState.LOADED

    first_home = mock_uac_config_entry.runtime_data.client
    second_home = second_entry.runtime_data.client
    assert first_home is not second_home

    first_call, second_call = mock_yolink_home.call_args_list
    first_auth = first_call.args[0]
    second_auth = second_call.args[0]
    assert first_auth is not second_auth

    assert await hass.config_entries.async_unload(second_entry.entry_id)

    assert second_entry.state is ConfigEntryState.NOT_LOADED
    second_home.async_unload.assert_awaited_once()
    assert mock_uac_config_entry.state is ConfigEntryState.LOADED
    first_home.async_unload.assert_not_awaited()


@pytest.mark.usefixtures("setup_credentials", "mock_yolink_home")
async def test_migrate_records_home_id(
    hass: HomeAssistant,
    mock_auth_manager: MagicMock,
    mock_get_home_info: AsyncMock,
) -> None:
    """Test migrating an OAuth2 entry records its auth type and home id."""
    mock_get_home_info.return_value = YoLinkHomeInfo(id="home_99999", name=None)
    entry = _add_legacy_oauth_entry(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 2
    assert entry.minor_version == 1
    assert entry.data == {
        **OAUTH_ENTRY_DATA,
        CONF_AUTH_TYPE: AUTH_TYPE_OAUTH,
        CONF_HOME_ID: "home_99999",
    }
    mock_get_home_info.assert_awaited_once_with(mock_auth_manager.return_value)


@pytest.mark.parametrize(
    "minor_version",
    [pytest.param(1, id="current"), pytest.param(2, id="newer_minor")],
)
@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager", "mock_yolink_home")
async def test_version_2_entry_is_not_migrated(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_home_info: AsyncMock,
    minor_version: int,
) -> None:
    """Test a version 2 entry is loaded without a home lookup."""
    hass.config_entries.async_update_entry(
        mock_config_entry, minor_version=minor_version
    )
    data_before = dict(mock_config_entry.data)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.version == 2
    assert mock_config_entry.minor_version == minor_version
    assert mock_config_entry.data == data_before
    mock_get_home_info.assert_not_awaited()


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager", "mock_yolink_home")
async def test_migrate_keeps_token_refreshed_by_the_lookup(
    hass: HomeAssistant, mock_get_home_info: AsyncMock
) -> None:
    """Test the migration does not overwrite a token the lookup refreshed."""
    entry = _add_legacy_oauth_entry(hass)
    refreshed_token = {"access_token": "new-access-token", "refresh_token": "new-token"}

    async def _refresh_token_and_look_up_home(
        auth_mgr: YoLinkAuthMgr,
    ) -> YoLinkHomeInfo:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "token": refreshed_token}
        )
        return YoLinkHomeInfo(id="home_99999", name=None)

    mock_get_home_info.side_effect = _refresh_token_and_look_up_home

    assert await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {
        **OAUTH_ENTRY_DATA,
        "token": refreshed_token,
        CONF_AUTH_TYPE: AUTH_TYPE_OAUTH,
        CONF_HOME_ID: "home_99999",
    }


@pytest.mark.parametrize(
    "lookup_error",
    [
        pytest.param(YoLinkClientError("-1003", "Request failed"), id="client_error"),
        pytest.param(YoLinkConnectionError(), id="connection_error"),
        pytest.param(TimeoutError(), id="timeout"),
    ],
)
@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager", "mock_yolink_home")
async def test_migrate_is_retried_when_home_lookup_fails(
    hass: HomeAssistant, mock_get_home_info: AsyncMock, lookup_error: Exception
) -> None:
    """Test a failing home lookup retries the migration later."""
    mock_get_home_info.side_effect = lookup_error
    entry = _add_legacy_oauth_entry(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason == "Failed to obtain the home of this account from YoLink"
    assert entry.version == 1
    assert entry.data == OAUTH_ENTRY_DATA


@pytest.mark.usefixtures("setup_credentials", "mock_yolink_home")
async def test_migrate_is_retried_when_token_refresh_fails(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a token refresh that fails for now retries the migration later."""
    aioclient_mock.post(OAUTH2_TOKEN, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    entry = _add_legacy_oauth_entry(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.version == 1
    assert entry.data == OAUTH_ENTRY_DATA


@pytest.mark.usefixtures("setup_credentials", "mock_yolink_home")
async def test_migrate_fails_when_refresh_token_is_refused(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a refused refresh token fails the migration without a reauth."""
    aioclient_mock.post(
        OAUTH2_TOKEN, status=HTTPStatus.BAD_REQUEST, json={"error": "invalid_grant"}
    )
    entry = _add_legacy_oauth_entry(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert entry.reason == MIGRATION_AUTH_FAILED
    assert entry.version == 1
    assert entry.data == OAUTH_ENTRY_DATA
    assert hass.config_entries.flow.async_progress() == []


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager", "mock_yolink_home")
async def test_migrate_fails_when_home_lookup_is_refused(
    hass: HomeAssistant, mock_get_home_info: AsyncMock
) -> None:
    """Test a refused home lookup fails the migration without a reauth."""
    mock_get_home_info.side_effect = YoLinkAuthFailError("000103", "Invalid token")
    entry = _add_legacy_oauth_entry(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert entry.reason == MIGRATION_AUTH_FAILED
    assert entry.version == 1
    assert entry.data == OAUTH_ENTRY_DATA
    assert hass.config_entries.flow.async_progress() == []


async def test_uac_setup_auth_failure(
    hass: HomeAssistant,
    mock_uac_config_entry: MockConfigEntry,
    mock_yolink_home: AsyncMock,
) -> None:
    """Test a UAC authentication failure starts a reauthentication flow."""
    mock_yolink_home.return_value.async_setup.side_effect = YoLinkAuthFailError(
        "000103", "Invalid credentials"
    )

    await hass.config_entries.async_setup(mock_uac_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_uac_config_entry.state is ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_uac_config_entry.entry_id


@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(YoLinkClientError("000201", "Connection failed"), id="client"),
        pytest.param(TimeoutError(), id="timeout"),
    ],
)
async def test_uac_setup_connection_failure(
    hass: HomeAssistant,
    mock_uac_config_entry: MockConfigEntry,
    mock_yolink_home: AsyncMock,
    side_effect: Exception,
) -> None:
    """Test a UAC connection failure is retried."""
    mock_yolink_home.return_value.async_setup.side_effect = side_effect

    await hass.config_entries.async_setup(mock_uac_config_entry.entry_id)

    assert mock_uac_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager", "mock_yolink_home")
async def test_cleanup_keeps_other_entry_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Remove a stale device only from the entry being set up."""
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="other_home")
    other_entry.add_to_hass(hass)
    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "shared_device")},
    )
    other_device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={(DOMAIN, "shared_device")},
    )
    assert stale_device.id != other_device.id

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(stale_device.id) is None
    assert device_registry.async_get(other_device.id) == other_device


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_setup_speaker_hub(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Set up a Speaker Hub and its coordinator."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(code="000000", data={"state": {}})
    speaker = create_device(
        YoLinkDeviceMode(
            deviceId="speaker",
            name="speaker",
            token="token",
            type=ATTR_DEVICE_SPEAKER_HUB,
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [speaker]

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "speaker"), mock_config_entry.entry_id
        )
        is not None
    )
    assert set(mock_config_entry.runtime_data.device_coordinators) == {"speaker"}


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_connection_error_during_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Test that a YoLink transport error schedules a setup retry."""
    mock_yolink_home.return_value.async_setup.side_effect = YoLinkConnectionError

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("setup_credentials")
async def test_rejected_refresh_token_during_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test that a rejected refresh token starts reauth without a retry."""
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            "token": {**mock_config_entry.data["token"], "expires_at": 0},
        },
    )
    aioclient_mock.post(
        OAUTH2_TOKEN, status=HTTPStatus.BAD_REQUEST, json={"error": "invalid_grant"}
    )

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert aioclient_mock.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(YoLinkClientError("010000", "unavailable"), id="api"),
        pytest.param(TimeoutError(), id="timeout"),
    ],
)
async def test_setup_client_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    error: Exception,
) -> None:
    """Retry setup after a client error or timeout."""
    mock_yolink_home.return_value.async_setup.side_effect = error
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_unsupported_remote_is_skipped(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Unsupported remotes are not registered."""
    client = MagicMock(spec=YoLinkHttpClient)
    device = create_device(
        YoLinkDeviceMode(
            deviceId="remote",
            name="Remote",
            token="token",
            type=ATTR_DEVICE_SMART_REMOTER,
            modelName="YS9999",
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert not mock_config_entry.runtime_data.device_coordinators
    client.execute.assert_not_awaited()


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_device_first_refresh_failure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A device refresh failure does not prevent the entry from loading."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.side_effect = YoLinkConnectionError("offline")
    device = create_device(
        YoLinkDeviceMode(
            deviceId="sensor", name="Sensor", token="token", type="THSensor"
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.sensor_temperature").state == "unavailable"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_first_refresh_auth_failure_unloads_client(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: AsyncMock
) -> None:
    """Disconnect the client when the first device refresh requires reauthentication."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.side_effect = YoLinkAuthFailError("000103", "Invalid token")
    device = create_device(
        YoLinkDeviceMode(
            deviceId="sensor", name="Sensor", token="token", type="THSensor"
        ),
        client,
    )
    home = mock_yolink_home.return_value
    home.get_devices.return_value = [device]

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    home.async_unload.assert_awaited_once()

    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert (
        len(list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1
    )


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_device_first_refresh_without_state(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Set up a device even when its first response contains no state."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(code="000000", data={"state": None})
    device = create_device(
        YoLinkDeviceMode(
            deviceId="sensor", name="Sensor", token="token", type="THSensor"
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.sensor_temperature").state == "unavailable"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_shutdown_closes_client(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Disconnect the YoLink client when Home Assistant stops."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    mock_yolink_home.return_value.async_unload.assert_awaited_once()
