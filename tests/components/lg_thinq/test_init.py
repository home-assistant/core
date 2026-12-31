"""Tests for the LG ThinQ integration."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
)
from thinqconnect import DeviceType, ThinQAPIErrorCodes, ThinQAPIException
from thinqconnect.integration import DeviceDeletedError, NotConnectedDeviceError

from homeassistant.components.lg_thinq import ThinqData, async_cleanup_device_registry
from homeassistant.components.lg_thinq.const import (
    DEVICE_STATUS_MESSAGE,
    DOMAIN,
    MQTT_SUBSCRIPTION_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from . import setup_integration


async def test_load_unload_entry(
    hass: HomeAssistant,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test load and unload entry."""
    with patch(
        "homeassistant.components.lg_thinq.ThinQMQTT.async_connect",
        return_value=True,
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    "exception",
    [
        ThinQAPIException(code="1309", message="Not allowed api call", headers={}),
        TypeError(),
        ValueError(),
        ClientError(),
        TimeoutError(),
    ],
)
async def test_unload_entry_with_failing_disconnect(
    hass: HomeAssistant,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
) -> None:
    """Test the entry unloads even when telling LG we are leaving fails."""
    with patch(
        "homeassistant.components.lg_thinq.ThinQMQTT.async_connect",
        return_value=True,
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    mqtt_client = mock_config_entry.runtime_data.mqtt_client
    mqtt_client.client = AsyncMock()
    mqtt_client.client.async_disconnect.side_effect = exception

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    "exception",
    [AttributeError(), TypeError(), ValueError(), ClientError(), TimeoutError()],
)
async def test_config_not_ready_mqtt(
    hass: HomeAssistant,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
) -> None:
    """Test for setup failure exception occurred during MQTT setup."""
    with patch(
        "homeassistant.components.lg_thinq.ThinQMQTT.async_connect",
        side_effect=exception,
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "exception",
    [
        ThinQAPIException(code="1309", message="Not allowed api call", headers={}),
        ClientError(),
        TimeoutError(),
    ],
)
async def test_config_not_ready_bridge_list(
    hass: HomeAssistant,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
) -> None:
    """Test for setup failure exception occurred during coordinator setup."""
    with patch(
        "homeassistant.components.lg_thinq.async_get_ha_bridge_list",
        side_effect=exception,
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_retry_after_mqtt_failure(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup succeeds on retry after the MQTT connection failed."""
    with patch(
        "homeassistant.components.lg_thinq.ThinQMQTT.async_connect",
        side_effect=[
            ThinQAPIException(code="1309", message="Not allowed api call", headers={}),
            True,
        ],
    ):
        await setup_integration(hass, mock_config_entry)
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "has already been setup" not in caplog.text


async def test_mqtt_disconnected_when_setup_fails_after_connecting(
    hass: HomeAssistant,
    mock_thinq_api: AsyncMock,
    mock_thinq_mqtt_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test MQTT is disconnected when setup fails after it connected."""
    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        side_effect=ConfigEntryNotReady,
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_thinq_mqtt_client.async_disconnect.assert_awaited_once()


async def test_mqtt_disconnected_on_unload_when_not_prepared(
    hass: HomeAssistant,
    mock_thinq_api: AsyncMock,
    mock_thinq_mqtt_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the MQTT client is disconnected on unload when it failed to prepare."""
    mock_thinq_mqtt_client.async_prepare_mqtt.return_value = False
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_thinq_mqtt_client.async_disconnect.assert_awaited_once()


@pytest.mark.parametrize("device_fixture", ["washer"])
@pytest.mark.usefixtures("devices")
async def test_device_not_connected(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test disconnected device marks entities unavailable without logging error."""
    mock_thinq_api.async_get_device_status.side_effect = NotConnectedDeviceError(
        code=ThinQAPIErrorCodes.NOT_CONNECTED_DEVICE,
        message="Not connected device",
        headers={},
    )

    with patch("homeassistant.components.lg_thinq.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Error fetching" not in caplog.text
    assert (
        "is unavailable: Device is not connected to the LG ThinQ cloud" in caplog.text
    )

    entity_id = "switch.test_washer_power"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Simulate device reconnecting and pushing status over MQTT
    status = await async_load_json_object_fixture(hass, "washer/status.json", DOMAIN)
    mqtt_client = mock_config_entry.runtime_data.mqtt_client
    assert mqtt_client is not None
    await mqtt_client.async_handle_device_event(
        {
            "deviceId": "MW2-0B530EFD-1ADF-4F54-A2C3-46C37F94C689",
            "deviceType": DeviceType.WASHER,
            "pushType": DEVICE_STATUS_MESSAGE,
            "report": status,
        }
    )

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF


@pytest.mark.parametrize("device_fixture", ["washer"])
@pytest.mark.usefixtures("devices")
async def test_device_deleted_on_subscription_refresh(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the subscription refresh marks a deleted device unavailable."""
    with patch("homeassistant.components.lg_thinq.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, mock_config_entry)

    entity_id = "switch.test_washer_power"
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    mock_thinq_api.async_post_event_subscribe.side_effect = DeviceDeletedError(
        code=ThinQAPIErrorCodes.ALREADY_DEVICE_DELETED,
        message="Already device deleted",
        headers={},
    )
    for _ in range(2):
        freezer.tick(MQTT_SUBSCRIPTION_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE
    assert caplog.text.count("Error requesting") == 1
    assert "Failed to refresh subscription" not in caplog.text


@pytest.mark.parametrize("device_fixture", ["washer"])
@pytest.mark.usefixtures("devices")
async def test_device_fetch_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unexpected API error during status fetch logs error and marks entities unavailable."""
    mock_thinq_api.async_get_device_status.side_effect = ThinQAPIException(
        code=ThinQAPIErrorCodes.INTERNAL_SERVER_ERROR,
        message="Internal server error",
        headers={},
    )

    with patch("homeassistant.components.lg_thinq.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Error fetching" in caplog.text

    entity_id = "switch.test_washer_power"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_cleanup_device_registry_keeps_device_with_foreign_identifier(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test cleanup keeps a device that also carries another integration's identifier."""
    # The entry must be registered with Home Assistant before devices can be
    # linked to it, otherwise async_get_or_create() raises HomeAssistantError
    # ("Can't link device to unknown config entry").
    mock_config_entry.add_to_hass(hass)

    kept_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "test_device"), ("device_linker", "dryer")},
    )
    removed_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "removed_device")},
    )
    foreign_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={("other_integration", "other_device")},
    )

    coordinator = MagicMock()
    coordinator.unique_id = "test_device"
    mock_config_entry.runtime_data = ThinqData(
        coordinators={"test_device": coordinator}
    )

    async_cleanup_device_registry(hass, mock_config_entry)

    assert device_registry.async_get(kept_device.id) is not None
    assert device_registry.async_get(removed_device.id) is None
    assert device_registry.async_get(foreign_device.id) is not None
