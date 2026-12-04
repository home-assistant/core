"""Tests for the yolink integration."""

from http import HTTPStatus
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from yolink.const import (
    ATTR_DEVICE_SMART_REMOTER,
    ATTR_DEVICE_SPEAKER_HUB,
    OAUTH2_TOKEN,
)
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.exception import YoLinkClientError, YoLinkConnectionError
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.yolink import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)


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


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager", "mock_yolink_home")
async def test_oauth_implementation_not_available(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that an unavailable OAuth implementation raises ConfigEntryNotReady."""
    with patch(
        "homeassistant.components.yolink.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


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
