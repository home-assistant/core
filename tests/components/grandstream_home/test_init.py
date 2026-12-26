"""Test the Grandstream Home __init__ module."""

import asyncio
from itertools import chain, repeat
import threading
from typing import Any
from unittest.mock import MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.grandstream_home.const import (
    COORDINATOR_UPDATE_INTERVAL,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.network import NoURLAvailableError


@pytest.mark.usefixtures("mock_gds_api")
async def test_setup_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test setting up the integration."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_unload_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gds_api: MagicMock
) -> None:
    """Test unloading the integration."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_api_ha_control_disabled(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test setup retries when HA control is disabled."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.grandstream_home.attempt_login",
        return_value=(False, "ha_control_disabled"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_api_offline(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test setup succeeds when device is offline."""
    mock_config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.grandstream_home.attempt_login",
            return_value=(False, "offline"),
        ),
        patch(
            "homeassistant.components.grandstream_home.coordinator.fetch_gds_status",
            return_value={"phone_status": "available", "version": "1.0.0"},
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_setup_api_account_locked(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test setup succeeds when account is locked."""
    mock_config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.grandstream_home.attempt_login",
            return_value=(False, "account_locked"),
        ),
        patch(
            "homeassistant.components.grandstream_home.coordinator.fetch_gds_status",
            return_value={"phone_status": "available", "version": "1.0.0"},
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "error",
    [
        OSError("Connection refused"),
        TimeoutError("Connection timed out"),
        RuntimeError("Login failed"),
    ],
)
async def test_setup_api_exception(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, error: Exception
) -> None:
    """Test setup retries when API raises exception."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.grandstream_home.attempt_login",
        side_effect=error,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("mock_gds_api")
async def test_setup_releases_the_webhook_on_failure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a failed setup releases the webhook so the retry can register it again."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_forward_entry_setups",
        side_effect=Exception("Platform setup failed"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_setup_with_product_model(
    hass: HomeAssistant,
    mock_config_entry_with_product_model: MockConfigEntry,
    mock_gds_api: MagicMock,
    device_registry: DeviceRegistry,
) -> None:
    """Test setup with product_model in config data."""
    mock_config_entry_with_product_model.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry_with_product_model.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "ec:74:d7:97:53:c5"), mock_config_entry_with_product_model.entry_id
    )
    assert device is not None
    assert device.model == "GDS3710"


async def test_setup_api_invalid_auth_error(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test setup retries when authentication fails with unrecognized error."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.grandstream_home.attempt_login",
        return_value=(False, "invalid_auth"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("Connection error"),
        TimeoutError("Connection timed out"),
        OSError("Connection refused"),
    ],
)
async def test_coordinator_update_failed_exception(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """Test coordinator handles exception during update."""
    with patch(
        "homeassistant.components.grandstream_home.coordinator.fetch_gds_status",
        side_effect=error,
    ):
        freezer.tick(COORDINATOR_UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert init_integration.runtime_data.coordinator.last_update_success is False


async def test_coordinator_firmware_update(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test coordinator updates firmware version in device registry."""
    with patch(
        "homeassistant.components.grandstream_home.coordinator.fetch_gds_status",
        return_value={"phone_status": "available", "version": "1.0.0"},
    ):
        freezer.tick(COORDINATOR_UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, init_integration.unique_id), init_integration.entry_id
    )
    assert device is not None
    assert device.sw_version == "1.0.0"


async def test_coordinator_null_result(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test coordinator handles None result from fetch."""
    with patch(
        "homeassistant.components.grandstream_home.coordinator.fetch_gds_status",
        return_value=None,
    ):
        freezer.tick(COORDINATOR_UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert init_integration.runtime_data.coordinator.last_update_success is False


async def test_push_url_registered_on_setup(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_gds_api: MagicMock
) -> None:
    """Test the device is pointed at the webhook URL on setup."""
    mock_gds_api.register_ha_urls.assert_called_once()
    status_url, command_url, instance_id = mock_gds_api.register_ha_urls.call_args.args
    assert status_url.endswith("/api/webhook/test-webhook-id")
    # an empty command URL keeps the device from pushing events at all
    assert command_url == status_url
    assert instance_id == init_integration.entry_id


async def test_push_url_registered_for_gsc(
    hass: HomeAssistant,
    mock_gds_api: MagicMock,
) -> None:
    """Test GSC entries also get their push URL registered."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="GSC3560",
        unique_id="aa:bb:cc:dd:ee:ff",
        minor_version=2,
        data={
            "host": "192.168.1.100",
            "username": "gdsha",
            "password": "password",
            "type": "GSC",
            "model": "GSC3560",
            "port": 443,
            "verify_ssl": False,
            "webhook_id": "test-webhook-id",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    mock_gds_api.register_ha_urls.assert_called_once()


async def test_push_url_failure_does_not_block_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unreachable device does not block setup, triggers stay manual."""
    mock_gds_api.register_ha_urls.side_effect = RuntimeError("Device is offline")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Failed to update the device push URLs" in caplog.text


async def test_push_url_rejected_by_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a firmware without push support only warns."""
    mock_gds_api.register_ha_urls.return_value = {
        "response": "error",
        "body": "HTTP 404",
    }
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Device rejected the push URL update" in caplog.text

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # a firmware that never accepted a URL keeps the configuration it had
    assert mock_gds_api.register_ha_urls.call_count == 1


async def test_push_url_registration_is_retried_when_the_device_goes_offline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a connection failure is retried, not reported as a device rejection."""
    # the library swallows transport errors and only flags the device as offline
    mock_gds_api.is_online = False
    mock_gds_api.register_ha_urls.return_value = {
        "response": "error",
        "body": "Connection failed: [Errno 111] Connection refused",
    }
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Device unreachable while updating the push URLs" in caplog.text

    mock_gds_api.is_online = True
    mock_gds_api.register_ha_urls.return_value = {"response": "success"}

    freezer.tick(COORDINATOR_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_gds_api.register_ha_urls.call_count == 2

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # the registration that succeeded on the retry is cleared again
    assert mock_gds_api.register_ha_urls.call_args_list[-1] == call("", "", None)


async def test_push_urls_cleared_on_unload(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_gds_api: MagicMock
) -> None:
    """Test the device push URLs are cleared again on unload."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert mock_gds_api.register_ha_urls.call_args_list[-1] == call("", "", None)


async def test_migrate_entry_adds_the_webhook_id(
    hass: HomeAssistant, mock_gds_api: MagicMock
) -> None:
    """Test an entry from before the webhook receiver is migrated and set up."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="GDS3710 EC74D79753C5",
        unique_id="ec:74:d7:97:53:c5",
        data={
            "host": "192.168.1.100",
            "username": "gdsha",
            "password": "password",
            "type": "GDS",
            "port": 443,
            "verify_ssl": False,
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    webhook_id = entry.data["webhook_id"]
    assert webhook_id
    assert mock_gds_api.register_ha_urls.call_args.args[0].endswith(webhook_id)


async def test_setup_without_an_internal_url(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the setup succeeds when no internal URL is available."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.webhook.async_generate_url",
        side_effect=NoURLAvailableError,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_gds_api.register_ha_urls.assert_not_called()
    assert "Cannot reach the device with notifications" in caplog.text

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # nothing was registered, so unloading must not clear the URLs of the device
    mock_gds_api.register_ha_urls.assert_not_called()


async def test_unload_keeps_the_notifications_on_a_platform_failure(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_gds_api: MagicMock
) -> None:
    """Test the device notifications stay when a platform fails to unload."""
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload_platforms_or_raise",
        side_effect=ConfigEntryError,
    ):
        assert not await hass.config_entries.async_unload(init_integration.entry_id)

    assert init_integration.state is ConfigEntryState.FAILED_UNLOAD
    assert mock_gds_api.register_ha_urls.call_count == 1


async def test_push_url_registration_is_retried(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the push URL registration is retried when the device is reachable again."""
    mock_gds_api.register_ha_urls.side_effect = RuntimeError("Device is offline")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_gds_api.register_ha_urls.call_count == 1

    mock_gds_api.register_ha_urls.side_effect = None

    freezer.tick(COORDINATOR_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_gds_api.register_ha_urls.call_count == 2

    freezer.tick(COORDINATOR_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_gds_api.register_ha_urls.call_count == 2


async def test_push_url_registration_is_not_retried_when_the_device_rejects_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a firmware without push support is not asked again on every poll."""
    mock_gds_api.register_ha_urls.return_value = {
        "response": "error",
        "body": "HTTP 404",
    }
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(COORDINATOR_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_gds_api.register_ha_urls.call_count == 1


async def test_push_url_registration_is_not_retried_after_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the push URL registration is not retried once the entry is unloaded."""
    mock_gds_api.register_ha_urls.side_effect = RuntimeError("Device is offline")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    call_count = mock_gds_api.register_ha_urls.call_count

    freezer.tick(COORDINATOR_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_gds_api.register_ha_urls.call_count == call_count


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_event_entities_are_set_up_before_the_push_url_is_registered(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gds_api: MagicMock
) -> None:
    """Test the event entities listen for notifications before the device pushes them."""
    order: list[str] = []

    def _register_ha_urls(*args: Any, **kwargs: Any) -> dict[str, str]:
        order.append("push_url")
        return {"response": "success"}

    mock_gds_api.register_ha_urls.side_effect = _register_ha_urls
    mock_config_entry.add_to_hass(hass)

    forward_entry_setups = hass.config_entries.async_forward_entry_setups

    async def _async_forward_entry_setups(*args: Any, **kwargs: Any) -> None:
        order.append("platforms")
        await forward_entry_setups(*args, **kwargs)

    with patch.object(
        hass.config_entries, "async_forward_entry_setups", _async_forward_entry_setups
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert order == ["platforms", "push_url"]


async def test_unload_waits_for_a_push_url_registration_that_is_still_running(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
) -> None:
    """Test a slow device cannot restore the push URLs the unload has cleared."""
    urls: list[str] = []
    in_flight = threading.Event()
    finish = threading.Event()

    def _register_ha_urls(*args: Any, **kwargs: Any) -> dict[str, str]:
        urls.append(args[0])
        if len(urls) == 1:
            raise RuntimeError("Device is offline")
        if len(urls) == 2:
            in_flight.set()
            assert finish.wait(10)
        return {"response": "success"}

    async def _async_add_executor_job(*args: Any) -> Any:
        # the harness runs executor jobs inline, a thread keeps one in flight
        return await hass.loop.run_in_executor(None, *args)

    mock_gds_api.register_ha_urls.side_effect = _register_ha_urls
    mock_config_entry.add_to_hass(hass)

    with patch.object(hass, "async_add_executor_job", _async_add_executor_job):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        # the next successful poll schedules a registration that is slow to answer
        mock_config_entry.runtime_data.coordinator.async_set_updated_data("available")
        assert in_flight.wait(10)
        assert len(urls) == 2

        unload = asyncio.create_task(
            hass.config_entries.async_unload(mock_config_entry.entry_id)
        )
        for _ in range(100):
            await asyncio.sleep(0)

        assert "" not in urls

        finish.set()
        assert await unload
        assert urls[-1] == ""
        assert len(urls) == 3


async def test_push_url_retry_stops_polling_the_device_once_it_settled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the retry subscription is dropped once the device answered."""
    # the retry must not be the only reason the coordinator keeps polling
    entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        "ec:74:d7:97:53:c5_phone_status",
        suggested_object_id="unused",
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )
    mock_gds_api.register_ha_urls.side_effect = chain(
        [RuntimeError("Device is offline")], repeat({"response": "success"})
    )
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.grandstream_home.coordinator.fetch_gds_status",
        return_value={"phone_status": "available", "version": "1.0.0"},
    ) as mock_fetch:
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        freezer.tick(COORDINATOR_UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert mock_gds_api.register_ha_urls.call_count == 2

        polls = mock_fetch.call_count

        freezer.tick(COORDINATOR_UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert mock_fetch.call_count == polls
