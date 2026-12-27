"""Tests the init part of the Loqed integration."""

from datetime import timedelta
from http import HTTPStatus
from typing import Any
from unittest.mock import AsyncMock, Mock, call, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from loqedAPI import loqed
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
    async_load_json_array_fixture,
    async_load_json_object_fixture,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.cloud import CloudNotConnected
from homeassistant.components.lock import LockState
from homeassistant.components.loqed.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, CONF_WEBHOOK_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.network import get_url
from homeassistant.setup import async_setup_component


async def test_webhook_accepts_valid_message(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    integration: MockConfigEntry,
    lock: loqed.Lock,
) -> None:
    """Test webhook called with valid message."""
    await async_setup_component(hass, "http", {"http": {}})
    client = await hass_client_no_auth()
    processed_message = await async_load_json_object_fixture(
        hass, "lock_going_to_nightlock.json", DOMAIN
    )
    lock.receiveWebhook = AsyncMock(return_value=processed_message)

    message = await async_load_fixture(hass, "battery_update.json", DOMAIN)
    timestamp = 1653304609
    await client.post(
        f"/api/webhook/{integration.data[CONF_WEBHOOK_ID]}",
        data=message,
        headers={"timestamp": str(timestamp), "hash": "incorrect hash"},
    )
    lock.receiveWebhook.assert_called()


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({"hash": "hash"}, id="missing_timestamp"),
        pytest.param({"timestamp": "1653304609"}, id="missing_hash"),
        pytest.param({}, id="missing_both"),
    ],
)
async def test_webhook_rejects_missing_signature_headers(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    integration: MockConfigEntry,
    lock: loqed.Lock,
    headers: dict[str, str],
) -> None:
    """Test a webhook without the TIMESTAMP or HASH header is rejected."""
    await async_setup_component(hass, "http", {"http": {}})
    client = await hass_client_no_auth()
    message = await async_load_fixture(hass, "battery_update.json", DOMAIN)

    resp = await client.post(
        f"/api/webhook/{integration.data[CONF_WEBHOOK_ID]}",
        data=message,
        headers=headers,
    )

    assert resp.status == HTTPStatus.BAD_REQUEST
    lock.receiveWebhook.assert_not_called()


async def test_webhook_ignores_rejected_message(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    integration: MockConfigEntry,
    lock: loqed.Lock,
) -> None:
    """Test a webhook loqedAPI rejects does not update the lock state."""
    await async_setup_component(hass, "http", {"http": {}})
    client = await hass_client_no_auth()
    lock.receiveWebhook = AsyncMock(return_value={"error": "Hash incorrect"})
    lock.bolt_state = "night_lock"
    message = await async_load_fixture(hass, "battery_update.json", DOMAIN)

    resp = await client.post(
        f"/api/webhook/{integration.data[CONF_WEBHOOK_ID]}",
        data=message,
        headers={"timestamp": "1653304609", "hash": "incorrect hash"},
    )

    assert resp.status == HTTPStatus.OK
    state = hass.states.get("lock.home")
    assert state
    assert state.state == LockState.UNLOCKED


@pytest.mark.parametrize("entity_id", ["lock.home", "sensor.home_battery"])
async def test_entity_unavailable_when_lock_offline(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    lock: loqed.Lock,
    entity_id: str,
) -> None:
    """Test entities follow the connection between the lock and the bridge."""
    lock.online = False
    integration.runtime_data.async_update_listeners()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE

    lock.online = True
    integration.runtime_data.async_update_listeners()

    state = hass.states.get(entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE


async def test_webhook_logs_lock_availability_once(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    integration: MockConfigEntry,
    lock: loqed.Lock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test going offline and coming back online are each logged once."""
    await async_setup_component(hass, "http", {"http": {}})
    client = await hass_client_no_auth()
    message = await async_load_fixture(hass, "battery_update.json", DOMAIN)
    online_states = iter([False, False, True, True])

    async def receive_webhook(*args: Any) -> dict[str, Any]:
        lock.online = next(online_states)
        return {}

    lock.receiveWebhook = AsyncMock(side_effect=receive_webhook)

    for _ in range(4):
        await client.post(
            f"/api/webhook/{integration.data[CONF_WEBHOOK_ID]}",
            data=message,
            headers={"timestamp": "1653304609", "hash": "hash"},
        )

    assert caplog.text.count("LOQED lock Home is unavailable") == 1
    assert caplog.text.count("LOQED lock Home is back online") == 1


async def test_lock_offline_at_setup_is_logged(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    lock: loqed.Lock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a lock that is already offline at setup is logged and unavailable."""
    config_entry.add_to_hass(hass)
    lock.online = False
    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details", return_value=lock_status
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert caplog.text.count("LOQED lock Home is unavailable") == 1
    state = hass.states.get("lock.home")
    assert state
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "status_has_lock_online",
    [pytest.param(True, id="with_lock_online"), pytest.param(False, id="ble_only")],
)
async def test_refresh_updates_lock_availability(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    status_has_lock_online: bool,
) -> None:
    """Test a status refresh updates availability after a missed webhook."""
    config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, "homeassistant", {})
    online_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)
    offline_status = {**online_status, "lock_online": 0, "ble_strength": -1}
    # The lock starts with lock_online = 0, as set by a disconnect webhook
    lock = loqed.Lock(dict(offline_status), "secret", "bridgekey", 1, "Home", Mock())
    if not status_has_lock_online:
        # The library then derives availability from ble_strength
        del online_status["lock_online"]
        del offline_status["lock_online"]
    lock.getWebhooks = AsyncMock(
        return_value=await async_load_json_array_fixture(
            hass, "get_all_webhooks.json", DOMAIN
        )
    )

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details",
            return_value=offline_status,
        ) as mock_get_lock_details,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        state = hass.states.get("lock.home")
        assert state
        assert state.state == STATE_UNAVAILABLE

        mock_get_lock_details.return_value = online_status
        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {ATTR_ENTITY_ID: "lock.home"},
            blocking=True,
        )
        await hass.async_block_till_done()

        state = hass.states.get("lock.home")
        assert state
        assert state.state == LockState.UNLOCKED
        assert caplog.text.count("LOQED lock Home is back online") == 1

        mock_get_lock_details.return_value = offline_status
        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {ATTR_ENTITY_ID: "lock.home"},
            blocking=True,
        )
        # The refresh debouncer defers a second request within its cooldown
        freezer.tick(timedelta(seconds=11))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    state = hass.states.get("lock.home")
    assert state
    assert state.state == STATE_UNAVAILABLE
    assert caplog.text.count("LOQED lock Home is unavailable") == 2


async def test_setup_webhook_in_bridge(
    hass: HomeAssistant, config_entry: MockConfigEntry, lock: loqed.Lock
) -> None:
    """Test webhook setup in loqed bridge."""
    config_entry.add_to_hass(hass)

    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)
    webhooks_fixture = await async_load_json_array_fixture(
        hass, "get_all_webhooks.json", DOMAIN
    )
    lock.getWebhooks = AsyncMock(side_effect=[[], webhooks_fixture])

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details", return_value=lock_status
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    lock.registerWebhook.assert_called_with(f"{get_url(hass)}/api/webhook/Webhook_id")


async def test_webhook_prefers_internal_url(
    hass: HomeAssistant, config_entry: MockConfigEntry, lock: loqed.Lock
) -> None:
    """Test webhook actually prefers internal url."""
    await hass.config.async_update(
        internal_url="http://192.168.1.10:8123",
        external_url="https://this-is-external-url.hass.nabu.casa",
    )

    config_entry.add_to_hass(hass)

    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)

    webhooks_fixture = await async_load_json_array_fixture(
        hass, "get_all_webhooks.json", DOMAIN
    )
    webhooks_fixture[0]["url"] = f"{hass.config.internal_url}/api/webhook/Webhook_id"

    lock.getWebhooks = AsyncMock(side_effect=[[], webhooks_fixture])

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details", return_value=lock_status
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    lock.registerWebhook.assert_called_with(
        f"{hass.config.internal_url}/api/webhook/Webhook_id"
    )


async def test_ensure_webhooks_removes_stale_webhooks(
    hass: HomeAssistant, config_entry: MockConfigEntry, lock: loqed.Lock
) -> None:
    """Test that stale webhooks with the same ID but different URL are removed."""
    await hass.config.async_update(
        internal_url="http://192.168.1.10:8123",
        external_url="https://this-is-external-url.hass.nabu.casa",
    )

    config_entry.add_to_hass(hass)
    webhook_id = config_entry.data[CONF_WEBHOOK_ID]

    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)

    stale_webhook = {
        "id": 14,
        "url": f"192.168.14.233/api/webhook/{webhook_id}",
    }
    another_stale_webhook = {
        "id": 4,
        "url": f"{hass.config.external_url}/api/webhook/{webhook_id}",
    }
    new_webhook = {
        "id": 15,
        "url": f"{hass.config.internal_url}/api/webhook/{webhook_id}",
    }

    lock.getWebhooks = AsyncMock(
        side_effect=[
            [stale_webhook, another_stale_webhook],
            [stale_webhook, another_stale_webhook, new_webhook],
        ]
    )

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details", return_value=lock_status
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    lock.registerWebhook.assert_called_once()
    assert lock.deleteWebhook.call_count == 2
    lock.deleteWebhook.assert_has_calls([call(14), call(4)], any_order=True)


async def test_ensure_webhooks_handles_bridge_error_on_cleanup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    lock: loqed.Lock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that stale webhook cleanup handles bridge connection errors smoothly."""
    await hass.config.async_update(internal_url="http://192.168.1.10:8123")

    config_entry.add_to_hass(hass)
    webhook_id = config_entry.data[CONF_WEBHOOK_ID]

    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)

    stale_webhook = {
        "id": 14,
        "url": f"https://this-is-external-url.hass.nabu.casa/api/webhook/{webhook_id}",
    }
    new_webhook = {
        "id": 15,
        "url": f"{hass.config.internal_url}/api/webhook/{webhook_id}",
    }

    lock.getWebhooks = AsyncMock(
        side_effect=[[stale_webhook], [stale_webhook, new_webhook]]
    )

    lock.deleteWebhook = AsyncMock(side_effect=aiohttp.ClientError)

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details", return_value=lock_status
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    lock.deleteWebhook.assert_called_once_with(14)

    assert "Could not remove stale webhook from LOQED bridge" in caplog.text


@pytest.mark.parametrize("error", [aiohttp.ClientError, TimeoutError])
async def test_cannot_connect_to_bridge_will_retry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    lock: loqed.Lock,
    error: type[Exception],
) -> None:
    """Test setup retries when the bridge cannot be reached to fetch the lock."""
    config_entry.add_to_hass(hass)

    with patch("loqedAPI.loqed.LoqedAPI.async_get_lock", side_effect=error):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.reason == (
        f"Unable to connect to bridge at {config_entry.data['bridge_ip']}"
    )


@pytest.mark.parametrize("error", [aiohttp.ClientError, TimeoutError])
@pytest.mark.parametrize("failing_call", ["getWebhooks", "registerWebhook"])
async def test_setup_retries_when_bridge_webhook_setup_fails(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    lock: loqed.Lock,
    failing_call: str,
    error: type[Exception],
) -> None:
    """Test bridge errors while registering the webhook are converted to a retry."""
    config_entry.add_to_hass(hass)

    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)
    lock.getWebhooks = AsyncMock(return_value=[])
    lock.registerWebhook = AsyncMock()
    setattr(lock, failing_call, AsyncMock(side_effect=error))

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details", return_value=lock_status
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.reason == (
        f"Unable to connect to bridge at {config_entry.data['bridge_ip']}"
    )


async def test_setup_retry_after_bridge_webhook_failure(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    lock: loqed.Lock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test setup is reentrant after Loqed bridge webhook setup fails.

    The first setup fails while checking the Loqed bridge webhooks. Setup must
    be reentrant so the retry can complete.
    """
    config_entry.add_to_hass(hass)

    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)
    webhooks_fixture = await async_load_json_array_fixture(
        hass, "get_all_webhooks.json", DOMAIN
    )
    lock.getWebhooks = AsyncMock(
        side_effect=[ConfigEntryNotReady, webhooks_fixture, webhooks_fixture]
    )

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details",
            return_value=lock_status,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.SETUP_RETRY

        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.LOADED


async def test_setup_cloudhook_in_bridge(
    hass: HomeAssistant, config_entry: MockConfigEntry, lock: loqed.Lock
) -> None:
    """Test webhook setup in loqed bridge."""
    config_entry.add_to_hass(hass)

    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)
    webhooks_fixture = await async_load_json_array_fixture(
        hass, "get_all_webhooks.json", DOMAIN
    )
    lock.getWebhooks = AsyncMock(side_effect=[[], webhooks_fixture])

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details", return_value=lock_status
        ),
        patch(
            "homeassistant.components.cloud.async_active_subscription",
            return_value=True,
        ),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value=webhooks_fixture[0]["url"],
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    lock.registerWebhook.assert_called_with(f"{get_url(hass)}/api/webhook/Webhook_id")


async def test_setup_retries_when_cloudhook_unavailable(
    hass: HomeAssistant, config_entry: MockConfigEntry, lock: loqed.Lock
) -> None:
    """Test setup retries when Nabu Casa reports a subscription but is disconnected."""
    config_entry.add_to_hass(hass)

    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details", return_value=lock_status
        ),
        patch(
            "homeassistant.components.cloud.async_active_subscription",
            return_value=True,
        ),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            side_effect=CloudNotConnected,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.reason == "Unable to create Home Assistant Cloud webhook"


async def test_setup_cloudhook_from_entry_in_bridge(
    hass: HomeAssistant, cloud_config_entry: MockConfigEntry, lock: loqed.Lock
) -> None:
    """Test webhook setup in loqed bridge."""
    webhooks_fixture = await async_load_json_array_fixture(
        hass, "get_all_webhooks.json", DOMAIN
    )

    cloud_config_entry.add_to_hass(hass)

    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)

    lock.getWebhooks = AsyncMock(side_effect=[[], webhooks_fixture])

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details", return_value=lock_status
        ),
        patch(
            "homeassistant.components.cloud.async_active_subscription",
            return_value=True,
        ),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value=webhooks_fixture[0]["url"],
        ),
    ):
        await hass.config_entries.async_setup(cloud_config_entry.entry_id)
        await hass.async_block_till_done()

    lock.registerWebhook.assert_called_with(f"{get_url(hass)}/api/webhook/Webhook_id")


async def test_unload_entry(
    hass: HomeAssistant, integration: MockConfigEntry, lock: loqed.Lock
) -> None:
    """Test successful unload of entry."""

    assert await hass.config_entries.async_unload(integration.entry_id)
    await hass.async_block_till_done()

    lock.deleteWebhook.assert_called_with(1)
    assert integration.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)


async def test_unload_entry_removes_cloudhook_from_bridge(
    hass: HomeAssistant, cloud_config_entry: MockConfigEntry, lock: loqed.Lock
) -> None:
    """Test unload removes the webhook registered with the stored cloudhook URL."""
    cloud_config_entry.add_to_hass(hass)
    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch(
            "loqedAPI.loqed.LoqedAPI.async_get_lock_details", return_value=lock_status
        ),
        patch(
            "homeassistant.components.cloud.async_active_subscription",
            return_value=True,
        ),
    ):
        await hass.config_entries.async_setup(cloud_config_entry.entry_id)
        await hass.async_block_till_done()

    assert cloud_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(cloud_config_entry.entry_id)
    await hass.async_block_till_done()

    lock.deleteWebhook.assert_called_once_with(1)
    assert cloud_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_unload_entry_fails(
    hass: HomeAssistant, integration: MockConfigEntry, lock: loqed.Lock
) -> None:
    """Test unsuccessful unload of entry."""
    lock.deleteWebhook = AsyncMock(side_effect=Exception)

    assert not await hass.config_entries.async_unload(integration.entry_id)


async def test_unload_entry_keeps_webhook_when_platforms_fail_to_unload(
    hass: HomeAssistant, integration: MockConfigEntry, lock: loqed.Lock
) -> None:
    """Test the bridge webhook stays registered when the entry stays loaded."""
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload_platforms",
        return_value=False,
    ):
        assert not await hass.config_entries.async_unload(integration.entry_id)

    lock.deleteWebhook.assert_not_called()
    assert integration.state is ConfigEntryState.FAILED_UNLOAD


@pytest.mark.parametrize("error", [aiohttp.ClientError, TimeoutError])
async def test_unload_entry_with_unreachable_bridge(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    lock: loqed.Lock,
    error: type[Exception],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test entry still unloads when the bridge is unreachable."""
    lock.getWebhooks = AsyncMock(side_effect=error)

    assert await hass.config_entries.async_unload(integration.entry_id)
    await hass.async_block_till_done()

    assert integration.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)
    assert "Could not remove webhook from LOQED bridge" in caplog.text


def _response_error(status: HTTPStatus) -> aiohttp.ClientResponseError:
    """Create a client response error with the given status."""
    return aiohttp.ClientResponseError(Mock(), (), status=status)


@pytest.mark.parametrize("status", [HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN])
@pytest.mark.parametrize(
    "failing_call", ["async_get_lock", "getWebhooks", "async_get_lock_details"]
)
async def test_setup_starts_reauth_when_bridge_rejects_credentials(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    lock: loqed.Lock,
    failing_call: str,
    status: HTTPStatus,
) -> None:
    """Test a rejected bridge key stops setup and starts reauthentication."""
    config_entry.add_to_hass(hass)
    lock_status = await async_load_json_object_fixture(hass, "status_ok.json", DOMAIN)
    mocks = {
        "async_get_lock": AsyncMock(return_value=lock),
        "async_get_lock_details": AsyncMock(return_value=lock_status),
        "getWebhooks": lock.getWebhooks,
    }
    mocks[failing_call].side_effect = _response_error(status)

    with patch.multiple(
        "loqedAPI.loqed.LoqedAPI",
        async_get_lock=mocks["async_get_lock"],
        async_get_lock_details=mocks["async_get_lock_details"],
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    ("status", "expected_state", "reauth_started"),
    [
        pytest.param(
            HTTPStatus.UNAUTHORIZED, ConfigEntryState.SETUP_ERROR, True, id="401"
        ),
        pytest.param(
            HTTPStatus.FORBIDDEN, ConfigEntryState.SETUP_ERROR, True, id="403"
        ),
        pytest.param(
            HTTPStatus.INTERNAL_SERVER_ERROR,
            ConfigEntryState.SETUP_RETRY,
            False,
            id="500",
        ),
    ],
)
async def test_setup_handles_bridge_status_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    status: HTTPStatus,
    expected_state: ConfigEntryState,
    reauth_started: bool,
) -> None:
    """Test bridge status errors from the real library map to reauth or retry."""
    config_entry.add_to_hass(hass)
    aioclient_mock.get(
        f"http://{config_entry.data['bridge_ip']}/status", status=status, text="error"
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is expected_state
    assert (
        bool(list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})))
        is reauth_started
    )


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(aiohttp.ClientError, id="client_error"),
        pytest.param(TimeoutError, id="timeout"),
        pytest.param(
            _response_error(HTTPStatus.INTERNAL_SERVER_ERROR), id="server_error"
        ),
    ],
)
async def test_first_refresh_failure_will_retry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    lock: loqed.Lock,
    error: type[Exception] | Exception,
) -> None:
    """Test setup retries when fetching the lock status fails."""
    config_entry.add_to_hass(hass)

    with (
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock", return_value=lock),
        patch("loqedAPI.loqed.LoqedAPI.async_get_lock_details", side_effect=error),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def _post_webhook_steps(
    hass: HomeAssistant,
    client: Any,
    integration: MockConfigEntry,
    lock: loqed.Lock,
    freezer: FrozenDateTimeFactory,
    steps: list[tuple[bool, dict[str, Any]]],
) -> None:
    """Send webhooks that leave the lock online or offline, one at a time."""
    for online, event_data in steps:

        async def receive_webhook(
            *args: Any,
            online: bool = online,
            event_data: dict[str, Any] = event_data,
            **kwargs: Any,
        ) -> dict[str, Any]:
            lock.online = online
            return event_data

        lock.receiveWebhook = AsyncMock(side_effect=receive_webhook)
        await client.post(
            f"/api/webhook/{integration.data[CONF_WEBHOOK_ID]}",
            data="{}",
            headers={"timestamp": "1653304609", "hash": "hash"},
        )
        # Step past the coordinator's refresh cooldown.
        freezer.tick(timedelta(seconds=15))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def _status_reads(lock: loqed.Lock, results: list[dict[str, Any] | Exception]) -> Any:
    """Return a status read mock that also reports the lock availability."""
    remaining = iter(results)

    async def get_lock_details() -> dict[str, Any]:
        result = next(remaining)
        if isinstance(result, Exception):
            raise result
        lock.online = bool(result["lock_online"])
        return result

    return patch(
        "loqedAPI.loqed.LoqedAPI.async_get_lock_details",
        side_effect=get_lock_details,
    )


ONLINE_STATUS = {"bolt_state": "night_lock", "lock_online": 1}
OFFLINE_STATUS = {"bolt_state": "unknown", "lock_online": 0}
STATE_REACHED = {"event_type": "state_reached"}


@pytest.mark.parametrize(
    ("online_steps", "status_reads"),
    [
        pytest.param([True], 0, id="online_stays_online"),
        pytest.param([False], 0, id="goes_offline"),
        pytest.param([False, False], 0, id="stays_offline"),
        pytest.param([False, True], 1, id="reconnect"),
        pytest.param([False, True, True], 1, id="read_once_per_reconnect"),
        pytest.param([False, True, False, True], 2, id="read_on_each_reconnect"),
    ],
)
async def test_webhook_reads_status_when_lock_reconnects(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    integration: MockConfigEntry,
    lock: loqed.Lock,
    freezer: FrozenDateTimeFactory,
    online_steps: list[bool],
    status_reads: int,
) -> None:
    """Test the bridge status is read only when the lock reconnects."""
    await async_setup_component(hass, "http", {"http": {}})
    client = await hass_client_no_auth()
    lock.updateState.side_effect = lambda state: setattr(lock, "bolt_state", state)

    with _status_reads(lock, [ONLINE_STATUS] * 4) as mock_details:
        await _post_webhook_steps(
            hass,
            client,
            integration,
            lock,
            freezer,
            [(online, {}) for online in online_steps],
        )

    assert mock_details.call_count == status_reads
    if status_reads:
        state = hass.states.get("lock.home")
        assert state
        assert state.state == LockState.LOCKED


async def test_webhook_reads_status_again_while_bridge_reports_lock_offline(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    integration: MockConfigEntry,
    lock: loqed.Lock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a reconnect read reporting the lock offline allows another read."""
    await async_setup_component(hass, "http", {"http": {}})
    client = await hass_client_no_auth()
    lock.updateState.side_effect = lambda state: setattr(lock, "bolt_state", state)

    with _status_reads(lock, [OFFLINE_STATUS, ONLINE_STATUS]) as mock_details:
        await _post_webhook_steps(
            hass,
            client,
            integration,
            lock,
            freezer,
            [(False, {}), (True, {}), (True, {}), (True, {})],
        )

    assert mock_details.call_count == 2
    state = hass.states.get("lock.home")
    assert state
    assert state.state == LockState.LOCKED


async def test_webhook_retries_failed_reconnect_status_read(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    integration: MockConfigEntry,
    lock: loqed.Lock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed status read on reconnect is retried on the next message."""
    await async_setup_component(hass, "http", {"http": {}})
    client = await hass_client_no_auth()
    lock.updateState.side_effect = lambda state: setattr(lock, "bolt_state", state)

    with _status_reads(lock, [aiohttp.ClientError(), ONLINE_STATUS]) as mock_details:
        await _post_webhook_steps(
            hass,
            client,
            integration,
            lock,
            freezer,
            [(False, {}), (True, {}), (True, {}), (True, {})],
        )

    assert mock_details.call_count == 2
    state = hass.states.get("lock.home")
    assert state
    assert state.state == LockState.LOCKED


async def test_webhook_lock_event_keeps_failed_reconnect_read_pending(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    integration: MockConfigEntry,
    lock: loqed.Lock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a lock event does not cancel a failed reconnect status read."""
    await async_setup_component(hass, "http", {"http": {}})
    client = await hass_client_no_auth()
    lock.updateState.side_effect = lambda state: setattr(lock, "bolt_state", state)

    with _status_reads(lock, [aiohttp.ClientError(), ONLINE_STATUS]) as mock_details:
        await _post_webhook_steps(
            hass,
            client,
            integration,
            lock,
            freezer,
            [(False, {}), (True, {}), (True, STATE_REACHED), (True, {}), (True, {})],
        )

    assert mock_details.call_count == 2
    state = hass.states.get("lock.home")
    assert state
    assert state.state == LockState.LOCKED
