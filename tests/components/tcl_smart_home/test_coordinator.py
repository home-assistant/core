"""Test TCL Smart Home coordinator edge cases."""

from datetime import timedelta
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from tcl_iot_cloud import TCLApiError, TCLAuthError

from homeassistant.components.tcl_smart_home.const import (
    DEFAULT_SCAN_INTERVAL_SECONDS,
    DOMAIN,
)
from homeassistant.components.tcl_smart_home.registry import (
    apply_capability_policy,
    remove_stale_devices,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed

from .conftest import TEST_DEVICE, TEST_DEVICE_ID, TEST_MODEL, TEST_STATUS


async def test_status_failure_keeps_device(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    mock_api,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a per-device status failure keeps the device with status_ok=False."""
    coordinator = mock_loaded_entry.runtime_data
    mock_api.async_get_status = AsyncMock(side_effect=TCLApiError("status down"))
    freezer.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL_SECONDS))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    device = coordinator.get_device(TEST_DEVICE_ID)
    assert device is not None
    assert device.status_ok is False


async def test_update_failed_and_auth_failed(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    mock_api,
) -> None:
    """Test account-level API and auth failures surface correctly."""
    coordinator = mock_loaded_entry.runtime_data
    mock_api.async_get_devices = AsyncMock(side_effect=TCLApiError("list down"))
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    mock_api.async_get_devices = AsyncMock(side_effect=TCLAuthError("expired"))
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_model_fetch_failure_and_token_persist(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    mock_api,
) -> None:
    """Test model fetch failures and token persistence."""
    coordinator = mock_loaded_entry.runtime_data
    mock_api.async_get_model = AsyncMock(side_effect=TCLApiError("model down"))
    coordinator._model_cache.clear()
    coordinator._model_fetched_at.clear()
    model = await coordinator._async_get_model("1112010010N")
    assert model == {}

    mock_api.tokens_changed = True
    mock_api.access_token = "new-access"
    mock_api.refresh_token = "new-refresh"
    mock_api.token_expires = 123
    await coordinator._async_persist_tokens()
    assert mock_loaded_entry.data["access_token"] == "new-access"
    assert mock_api.tokens_changed is False


async def test_set_property_validation_paths(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    mock_api,
) -> None:
    """Test set_property validation and API error mapping."""
    coordinator = mock_loaded_entry.runtime_data

    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_property("missing", "powerSwitch", True)

    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_property(TEST_DEVICE_ID, "missing", True)

    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_property(TEST_DEVICE_ID, "currentTemperature", 20)

    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_property(TEST_DEVICE_ID, "powerSwitch", 5)

    err = TCLApiError("control")
    err.code = 500
    mock_api.async_control = AsyncMock(side_effect=err)
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_property(TEST_DEVICE_ID, "powerSwitch", True)

    mock_api.async_control = AsyncMock(side_effect=TCLAuthError("expired"))
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_property(TEST_DEVICE_ID, "powerSwitch", True)


async def test_refresh_device_paths(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    mock_api,
) -> None:
    """Test single-device refresh success and failure paths."""
    coordinator = mock_loaded_entry.runtime_data
    await coordinator.async_refresh_device("missing")

    mock_api.async_get_status = AsyncMock(side_effect=TCLApiError("refresh down"))
    await coordinator.async_refresh_device(TEST_DEVICE_ID)

    mock_api.async_get_status = AsyncMock(return_value=dict(TEST_STATUS))
    await coordinator.async_refresh_device(TEST_DEVICE_ID)
    assert coordinator.get_device(TEST_DEVICE_ID).status_ok is True


async def test_remove_stale_and_unsupported_policy(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    mock_api,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test stale device removal and unsupported-device notifications."""
    coordinator = mock_loaded_entry.runtime_data
    # Create a stale device+entity then remove it.
    stale = device_registry.async_get_or_create(
        config_entry_id=mock_loaded_entry.entry_id,
        identifiers={(DOMAIN, "stale-device")},
        name="Stale",
    )
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "stale-device_old",
        config_entry=mock_loaded_entry,
        device_id=stale.id,
    )
    remove_stale_devices(hass, mock_loaded_entry, {TEST_DEVICE_ID})
    assert (
        device_registry.async_get_device(identifiers={(DOMAIN, "stale-device")}) is None
    )

    # Device without a reviewed model should notify unsupported.
    empty_model_device = {
        "deviceId": "unsupported-1",
        "productKey": "unknown-product",
        "nickName": "Unknown",
    }
    mock_api.async_get_devices = AsyncMock(
        return_value=[TEST_DEVICE, empty_model_device]
    )
    mock_api.async_get_status = AsyncMock(return_value=dict(TEST_STATUS))
    mock_api.async_get_model = AsyncMock(
        side_effect=lambda key: dict(TEST_MODEL) if key == "1112010010N" else {}
    )
    freezer.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL_SECONDS))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    apply_capability_policy(hass, mock_loaded_entry, coordinator)
