"""Tests for vacuum websocket API."""

from asyncio import Event
from dataclasses import asdict
from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    MockModule,
    mock_integration,
    setup_test_component_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.vacuum import (
    DOMAIN,
    Segment,
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)
from homeassistant.components.websocket_api import ERR_NOT_FOUND, ERR_NOT_SUPPORTED
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.setup import async_setup_component

from . import (
    MockVacuumWithCleanArea,
    help_async_setup_entry_init,
    help_async_unload_entry,
)


@pytest.mark.usefixtures("config_flow_fixture")
async def test_get_segments(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test vacuum/get_segments websocket command."""
    segments = [
        Segment(id="seg_1", name="Kitchen"),
        Segment(id="seg_2", name="Living Room"),
        Segment(id="seg_3", name="Bedroom", group="Upstairs"),
    ]
    entity = MockVacuumWithCleanArea(
        name="Testing",
        entity_id="vacuum.testing",
        segments=segments,
    )
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [entity], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "vacuum/get_segments", "entity_id": entity.entity_id}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"segments": [asdict(seg) for seg in segments]}


async def test_get_segments_entity_not_found(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test vacuum/get_segments with unknown entity."""
    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "vacuum/get_segments", "entity_id": "vacuum.unknown"}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_NOT_FOUND


@pytest.mark.usefixtures("config_flow_fixture")
async def test_get_segments_not_supported(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test vacuum/get_segments with entity not supporting CLEAN_AREA."""

    class MockVacuumNoCleanArea(MockEntity, StateVacuumEntity):
        _attr_supported_features = VacuumEntityFeature.STATE | VacuumEntityFeature.START
        _attr_activity = VacuumActivity.DOCKED

    entity = MockVacuumNoCleanArea(name="Testing", entity_id="vacuum.testing")
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [entity], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "vacuum/get_segments", "entity_id": entity.entity_id}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_NOT_SUPPORTED


@pytest.mark.usefixtures("config_flow_fixture")
async def test_set_room_settings(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Validate saved settings on a registered vacuum before applying them."""
    profile = {
        "name": "Kitchen",
        "revision": "current",
        "settings": {"passes": {"value": 1, "writable": True, "maximum": 3}},
    }
    updated = {**profile, "revision": "confirmed"}

    class MockRoomSettingsVacuum(MockVacuumWithCleanArea):
        _attr_supported_features = (
            VacuumEntityFeature.STATE
            | VacuumEntityFeature.CLEAN_AREA
            | VacuumEntityFeature.ROOM_SETTINGS
        )
        async_get_room_settings = AsyncMock(return_value={"1": profile})
        async_set_room_settings = AsyncMock(return_value=updated)

    vacuum = MockRoomSettingsVacuum(name="Testing")
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    mock_integration(
        hass, MockModule("test", async_setup_entry=help_async_setup_entry_init)
    )
    setup_test_component_platform(hass, DOMAIN, [vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    area = area_registry.async_create("Kitchen")
    entity_registry.async_update_entity_options(
        vacuum.entity_id, DOMAIN, {"area_mapping": {area.id: ["1"]}}
    )
    client = await hass_ws_client(hass)
    target = {
        "entity_id": vacuum.entity_id,
        "registry_entry_id": entity_registry.async_get(vacuum.entity_id).id,
    }
    request = {
        "type": "vacuum/set_room_settings",
        **target,
        "segment_id": "1",
        "area_id": area.id,
        "revision": "current",
        "settings": {"passes": 2},
    }
    for change, error in (
        ({"revision": "stale"}, "home_assistant_error"),
        ({"area_id": "missing"}, "home_assistant_error"),
        ({"settings": {"passes": 4}}, "invalid_format"),
    ):
        await client.send_json_auto_id(request | change)
        assert (await client.receive_json())["error"]["code"] == error
    read = {**target, "type": "vacuum/get_room_settings"}
    await client.send_json_auto_id(read)
    assert (await client.receive_json())["result"] == {"1": profile}

    started, release = Event(), Event()

    async def save_settings(*_args):
        started.set()
        await release.wait()
        vacuum.async_get_room_settings.return_value = {"1": updated}
        return updated

    vacuum.async_set_room_settings.assert_not_awaited()
    vacuum.async_set_room_settings.side_effect = save_settings
    await client.send_json_auto_id(request)
    await started.wait()
    await client.send_json_auto_id(request)
    # A ping confirms the server received the second request before the first ends.
    await client.send_json_auto_id({"type": "ping"})
    assert (await client.receive_json())["type"] == "pong"
    release.set()
    assert (await client.receive_json())["result"] == updated
    assert (await client.receive_json())["error"]["code"] == "home_assistant_error"
    vacuum.async_set_room_settings.assert_awaited_once_with(
        "1", area.id, "current", {"passes": 2}
    )

    async def lose_room_settings_support():
        vacuum._attr_supported_features = VacuumEntityFeature.CLEAN_AREA
        return {"1": profile}

    vacuum.async_get_room_settings.side_effect = lose_room_settings_support
    await client.send_json_auto_id(request)
    assert (await client.receive_json())["error"]["code"] == ERR_NOT_SUPPORTED
    assert vacuum.async_set_room_settings.await_count == 1
    vacuum._attr_supported_features |= VacuumEntityFeature.ROOM_SETTINGS
    await client.send_json_auto_id(read)
    assert (await client.receive_json())["error"]["code"] == ERR_NOT_SUPPORTED
