"""Test the HTML5 setup."""

from http import HTTPStatus
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator
from pywebpush import WebPushException

from homeassistant.components.html5.const import (
    DATA_REGISTRATIONS,
    DOMAIN,
    SIGNAL_REGISTRATION_UPDATED,
)
from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    NotifyService,
    NotifyServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.setup import async_setup_component

from .test_notify import REGISTER_URL, SUBSCRIPTION_1, SUBSCRIPTION_2


async def test_setup_entry(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Test setup of a good config entry."""

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.fixture
async def setup_with_http(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    load_config: MagicMock,
) -> None:
    """Set up the integration with one registered browser."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}
    await async_setup_component(hass, "http", {})
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


def _states(hass: HomeAssistant, name: str) -> list[str | None]:
    """Return the states of a browser's notify and event entities."""
    return [
        (state := hass.states.get(f"{platform}.{name}")) and state.state
        for platform in ("notify", "event")
    ]


@pytest.mark.usefixtures("setup_with_http", "mock_save")
async def test_new_registration_adds_entities(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a new browser gets entities without a reload."""
    assert _states(hass, "my_laptop") == [None, None]

    client = await hass_client()
    resp = await client.post(
        REGISTER_URL, data=json.dumps({**SUBSCRIPTION_2, "name": "my-laptop"})
    )
    assert resp.status == HTTPStatus.OK
    await hass.async_block_till_done()

    assert _states(hass, "my_laptop") == [STATE_UNKNOWN, STATE_UNKNOWN]
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{config_entry.entry_id}_my-laptop"), config_entry.entry_id
    )


@pytest.mark.usefixtures("setup_with_http")
async def test_registration_while_unloading_adds_no_entities(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test a browser registering as the entry unloads gets no entities."""
    unload_platforms = hass.config_entries.async_unload_platforms_or_raise

    async def unload_then_register(*args: Any) -> None:
        await unload_platforms(*args)
        # The platforms are gone but the entry's own cleanup has not run yet
        hass.data[DATA_REGISTRATIONS]["my-laptop"] = SUBSCRIPTION_2
        async_dispatcher_send(hass, SIGNAL_REGISTRATION_UPDATED, "my-laptop")

    with patch.object(
        hass.config_entries, "async_unload_platforms_or_raise", unload_then_register
    ):
        assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert _states(hass, "my_laptop") == [None, None]


@pytest.mark.usefixtures("setup_with_http", "mock_save")
async def test_unregistering_makes_entities_unavailable(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test unregistering a browser marks its entities unavailable."""
    client = await hass_client()
    resp = await client.delete(
        REGISTER_URL,
        data=json.dumps({"subscription": SUBSCRIPTION_1["subscription"]}),
    )
    assert resp.status == HTTPStatus.OK
    await hass.async_block_till_done()

    assert _states(hass, "my_desktop") == [STATE_UNAVAILABLE, STATE_UNAVAILABLE]


@pytest.mark.usefixtures("setup_with_http", "mock_save", "mock_jwt", "mock_uuid")
async def test_expired_channel_and_registering_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    webpush_async: AsyncMock,
) -> None:
    """Test entities follow a channel expiring and the browser registering again."""
    webpush_async.side_effect = (
        WebPushException("", response=Mock(status=HTTPStatus.GONE)),
    )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: "notify.my_desktop",
                NotifyServiceArgument.MESSAGE: "World",
            },
            blocking=True,
        )
    await hass.async_block_till_done()
    assert _states(hass, "my_desktop") == [STATE_UNAVAILABLE, STATE_UNAVAILABLE]

    client = await hass_client()
    resp = await client.post(
        REGISTER_URL, data=json.dumps({**SUBSCRIPTION_2, "name": "my-desktop"})
    )
    assert resp.status == HTTPStatus.OK
    await hass.async_block_till_done()

    assert STATE_UNAVAILABLE not in _states(hass, "my_desktop")
    assert hass.states.get("notify.my_desktop_2") is None
