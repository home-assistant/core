"""Tests for setting up and unloading an ESP-Weaver config entry."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aioespweaver.client.device_api import ESPWeaverApi
from aioespweaver.exceptions import DeviceConnectionError
from aioespweaver.identity import entity_unique_id
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.esp_weaver.const import CONF_NODE_ID, DOMAIN
from homeassistant.components.esp_weaver.data import DATA_KEY
from homeassistant.components.esp_weaver.profiles import OPTION_PROFILE, STORAGE_KEY
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import announce, setup_integration
from .conftest import HOST, NODE_ID, PORT, node_properties

NEW_HOST = "192.168.1.101"
ENTITY_ID = "light.desk_lamp_lightbulb"


async def test_load_unload_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test loading and unloading the entry."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID) is not None

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_client.disconnect.assert_awaited()


@pytest.mark.usefixtures("mock_client")
async def test_unload_entry_whose_session_does_not_close(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that an error closing the session does not keep the entry loaded."""
    await setup_integration(hass, mock_config_entry)

    with patch(
        "aioespweaver.client.device_api.ESPWeaverApi.unregister_device",
        side_effect=DeviceConnectionError,
    ):
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_entry_loads_with_a_node_that_stops_answering(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test a node that is read, and then does not answer its first poll."""
    mock_client.get_property_values.side_effect = [node_properties(), None]
    with patch("aioespweaver.reconnect.ReconnectLogic.start"):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    state = hass.states.get(ENTITY_ID)
    assert state is not None


@pytest.mark.usefixtures("mock_client")
async def test_reload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that an entry set up again has the entity it had."""
    await setup_integration(hass, mock_config_entry)
    light = entity_registry.async_get(ENTITY_ID)
    assert light is not None

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get(ENTITY_ID) == light


@pytest.mark.usefixtures("mock_client")
async def test_entity_the_node_no_longer_describes_is_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that an entity left from what the node used to report goes, alone."""
    mock_config_entry.add_to_hass(hass)
    stale, other = (
        entity_registry.async_get_or_create(
            LIGHT_DOMAIN,
            DOMAIN,
            entity_unique_id(node_id, "night_light"),
            config_entry=mock_config_entry,
        )
        for node_id in (NODE_ID, "another_node")
    )

    await setup_integration(hass, mock_config_entry)

    assert entity_registry.async_get(stale.entity_id) is None
    assert entity_registry.async_get(other.entity_id) is not None
    assert entity_registry.async_get(ENTITY_ID) is not None


@pytest.mark.usefixtures("mock_client")
async def test_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the device the node is registered as."""
    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, NODE_ID), mock_config_entry.entry_id
    )
    assert device == snapshot


@pytest.mark.parametrize(
    "client",
    [
        {"connect.return_value": False},
        {"connect.side_effect": OSError},
        {"connect.side_effect": TimeoutError},
        {"get_property_values.return_value": None},
        {"get_property_values.return_value": node_properties(config={})},
    ],
    ids=["refused", "unreachable", "silent", "unread", "empty"],
)
async def test_setup_retried_until_the_node_answers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    client: dict[str, Any],
) -> None:
    """Test that an entry whose node cannot be read is tried again later."""
    mock_client.configure_mock(**client)

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.get(ENTITY_ID) is None


async def test_node_found_at_the_address_it_announces(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_find_node: AsyncMock,
) -> None:
    """Test that a node that moved is followed, and its new address kept."""
    mock_client.connect.side_effect = [False, True]
    mock_find_node.return_value = (NEW_HOST, PORT)

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_HOST] == NEW_HOST
    assert mock_config_entry.data[CONF_PORT] == PORT


async def test_node_that_announces_an_address_it_does_not_answer_at(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_find_node: AsyncMock,
) -> None:
    """Test that an address is kept only once the node was read there."""
    mock_client.connect.return_value = False
    mock_find_node.return_value = (NEW_HOST, PORT)

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.data[CONF_HOST] == HOST


async def test_waiting_entry_is_set_up_when_its_node_announces_itself(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_browser: MagicMock,
) -> None:
    """Test that a node coming back does not wait for the next retry.

    A node announces itself several times in a row: that is one setup.
    """
    mock_client.connect.return_value = False
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    mock_client.connect.reset_mock(return_value=True)
    mock_client.connect.return_value = True
    await announce(hass, mock_browser, NODE_ID, NEW_HOST, PORT, times=3)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_HOST] == NEW_HOST
    mock_client.connect.assert_awaited_once()


async def test_address_followed_while_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_browser: MagicMock,
) -> None:
    """Test that a loaded entry keeps up with where its node announces itself."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.data[CONF_HOST] == HOST

    await announce(hass, mock_browser, NODE_ID, NEW_HOST, PORT)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_HOST] == NEW_HOST


async def test_announcements_that_change_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_browser: MagicMock,
) -> None:
    """Test a node announcing the address it has, and a node that is not set up."""
    await setup_integration(hass, mock_config_entry)
    updates = MagicMock()
    mock_config_entry.add_update_listener(AsyncMock(side_effect=updates))

    await announce(hass, mock_browser, NODE_ID, HOST, PORT)
    await announce(hass, mock_browser, "another_node", NEW_HOST, PORT)

    updates.assert_not_called()
    assert mock_config_entry.data[CONF_HOST] == HOST
    mock_client.connect.assert_awaited_once()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    "options",
    [
        {},
        {OPTION_PROFILE: {"id": "espressif/lightbulb"}},
        {
            OPTION_PROFILE: {
                "id": "espressif/lightbulb",
                "source": "builtin",
                "hash": "0",
            }
        },
    ],
    ids=["unbound", "incomplete", "not stored"],
)
@pytest.mark.usefixtures("mock_client")
async def test_setup_fails_without_the_profile_it_is_bound_to(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, options: dict[str, Any]
) -> None:
    """Test that no other profile stands in for the one an entry names."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, options=options)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.usefixtures("mock_client")
async def test_remove_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test removing the entry, loaded and while it waits for its node."""
    await setup_integration(hass, mock_config_entry)

    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not hass.config_entries.async_entries(DOMAIN)


async def test_remove_entry_that_waits_for_its_node(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_browser: MagicMock,
) -> None:
    """Test that nothing listens on for a node whose entry is gone."""
    mock_client.connect.return_value = False
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_browser.return_value.cancel.assert_called_once()


async def test_disable_entry_that_waits_for_its_node(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_browser: MagicMock,
) -> None:
    """Test that nothing listens on for a node whose entry is disabled."""
    mock_client.connect.return_value = False
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    await hass.config_entries.async_set_disabled_by(
        mock_config_entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()

    mock_browser.return_value.cancel.assert_called_once()


@pytest.mark.usefixtures("mock_client")
async def test_remove_entry_forgets_the_profile_it_was_bound_to(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that what was kept for a device does not outlive it for long."""
    await setup_integration(hass, mock_config_entry)
    assert len(hass_storage[STORAGE_KEY]["data"]["products"]) == 1

    freezer.tick(timedelta(minutes=10))
    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass_storage[STORAGE_KEY]["data"]["products"] == {}


async def test_stored_profile_that_no_longer_passes_the_schema(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a device bound to content this release cannot read fails to set up.

    The record is not offered, and is kept: a later release may read it.
    """
    record = {"id": "espressif/lightbulb", "content": {"version": 99}}
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {"products": {"espressif/lightbulb@0": record}},
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=NODE_ID,
        data={CONF_HOST: HOST, CONF_PORT: PORT, "node_id": NODE_ID},
        options={
            OPTION_PROFILE: {
                "id": "espressif/lightbulb",
                "source": "builtin",
                "hash": "0",
            }
        },
    )

    await setup_integration(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "no longer passes the profile schema" in caplog.text
    assert hass_storage[STORAGE_KEY]["data"]["products"] == {
        "espressif/lightbulb@0": record
    }


@pytest.mark.usefixtures("mock_client")
async def test_concurrent_unload_keeps_shared_api_until_last_teardown(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that concurrent unloads keep the shared API alive until the last finishes."""
    second_node_id = "node456"
    second_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=second_node_id,
        title="Floor lamp",
        data={**mock_config_entry.data, CONF_NODE_ID: second_node_id},
        options=dict(mock_config_entry.options),
    )
    await setup_integration(hass, mock_config_entry)
    await setup_integration(hass, second_entry)

    api = hass.data[DATA_KEY].api
    assert api is not None

    second_entered = asyncio.Event()
    allow_second_finish = asyncio.Event()
    original_unregister = ESPWeaverApi.unregister_device

    async def gated_unregister(self: ESPWeaverApi, node_id: str) -> None:
        if node_id == second_node_id:
            second_entered.set()
            await allow_second_finish.wait()
        await original_unregister(self, node_id)

    with (
        patch.object(ESPWeaverApi, "unregister_device", gated_unregister),
        patch.object(api, "cleanup", wraps=api.cleanup) as cleanup_spy,
    ):
        second_unload = asyncio.create_task(
            hass.config_entries.async_unload(second_entry.entry_id)
        )
        await second_entered.wait()

        first_result = await hass.config_entries.async_unload(
            mock_config_entry.entry_id
        )
        assert first_result is True
        cleanup_spy.assert_not_awaited()
        assert DATA_KEY in hass.data

        allow_second_finish.set()
        second_result = await second_unload
        assert second_result is True
        cleanup_spy.assert_awaited_once()
        assert DATA_KEY not in hass.data


@pytest.mark.usefixtures("mock_client")
async def test_setup_during_api_cleanup_uses_fresh_domain_data(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that domain data is dropped before awaiting API cleanup."""
    second_node_id = "node456"
    second_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=second_node_id,
        title="Floor lamp",
        data={**mock_config_entry.data, CONF_NODE_ID: second_node_id},
        options=dict(mock_config_entry.options),
    )
    await setup_integration(hass, mock_config_entry)
    closing_api = hass.data[DATA_KEY].api
    assert closing_api is not None

    cleanup_started = asyncio.Event()
    allow_cleanup_finish = asyncio.Event()
    original_cleanup = closing_api.cleanup

    async def gated_cleanup() -> None:
        cleanup_started.set()
        await allow_cleanup_finish.wait()
        await original_cleanup()

    with patch.object(closing_api, "cleanup", side_effect=gated_cleanup):
        unload_task = asyncio.create_task(
            hass.config_entries.async_unload(mock_config_entry.entry_id)
        )
        await cleanup_started.wait()

        assert DATA_KEY not in hass.data

        await setup_integration(hass, second_entry)
        fresh_data = hass.data[DATA_KEY]
        assert fresh_data.api is not None
        assert fresh_data.api is not closing_api

        allow_cleanup_finish.set()
        assert await unload_task is True

    assert second_entry.state is ConfigEntryState.LOADED
    assert hass.data[DATA_KEY] is fresh_data
    assert fresh_data.api_owners == {second_entry.entry_id}
