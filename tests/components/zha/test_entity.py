"""Test ZHA entities."""

from collections.abc import Callable, Coroutine
from datetime import timedelta
import time
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from zha.application.platforms import EntityStateChangedEvent
from zigpy.device import ZigbeeDevice
from zigpy.profiles import zha
from zigpy.zcl.clusters import general
from zigpy.zcl.foundation import Status

from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.zha.const import DOMAIN
from homeassistant.components.zha.helpers import get_zha_gateway, get_zha_gateway_proxy
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .common import find_entity_id
from .conftest import (
    FIXTURE_GRP_WITH_ENTITIES_ID,
    FIXTURE_GRP_WITH_ENTITIES_NAME,
    SIG_EP_INPUT,
    SIG_EP_OUTPUT,
    SIG_EP_PROFILE,
    SIG_EP_TYPE,
)


async def test_device_registry_via_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_device_mock: Callable[..., ZigbeeDevice],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a ZHA device links to the coordinator device via via_device_id."""

    await setup_zha()
    gateway = get_zha_gateway(hass)

    zigpy_device = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [general.Basic.cluster_id],
                SIG_EP_OUTPUT: [],
                SIG_EP_TYPE: zha.DeviceType.ON_OFF_SWITCH,
                SIG_EP_PROFILE: zha.PROFILE_ID,
            }
        },
    )

    zha_device = gateway.get_or_create_device(zigpy_device)
    await gateway.async_device_initialized(zigpy_device)
    await hass.async_block_till_done(wait_background_tasks=True)

    coordinator_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(gateway.state.node_info.ieee)), config_entry.entry_id
    )
    assert coordinator_device is not None
    # The coordinator itself is not linked to a via device
    assert coordinator_device.via_device_id is None

    reg_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(zha_device.ieee)), config_entry.entry_id
    )
    assert reg_device is not None
    assert reg_device.via_device_id == coordinator_device.id


async def test_device_registry_via_device_without_entities(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_device_mock: Callable[..., ZigbeeDevice],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a ZHA device without entities links to the coordinator device."""

    await setup_zha()
    gateway = get_zha_gateway(hass)

    zigpy_device = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [],
                SIG_EP_OUTPUT: [],
                SIG_EP_TYPE: zha.DeviceType.ON_OFF_SWITCH,
                SIG_EP_PROFILE: zha.PROFILE_ID,
            }
        },
        ieee="11:22:33:44:55:66:77:88",
    )

    zha_device = gateway.get_or_create_device(zigpy_device)
    await gateway.async_device_initialized(zigpy_device)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not zha_device.platform_entities

    coordinator_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(gateway.state.node_info.ieee)), config_entry.entry_id
    )
    assert coordinator_device is not None

    reg_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(zha_device.ieee)), config_entry.entry_id
    )
    assert reg_device is not None
    assert reg_device.via_device_id == coordinator_device.id


@pytest.mark.usefixtures("zigpy_app_controller_with_group")
async def test_group_entity_name_and_device_info(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[Any, Any, None]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that group entities use group device info and return None for name."""
    await setup_zha()

    gateway_proxy = get_zha_gateway_proxy(hass)
    group_proxy = gateway_proxy.group_proxies[FIXTURE_GRP_WITH_ENTITIES_ID]
    assert group_proxy.device_id is not None

    # Find the group entity
    entity_entries = er.async_entries_for_device(
        entity_registry, group_proxy.device_id, include_disabled_entities=True
    )
    assert len(entity_entries) > 0

    # The entity should use the group device name (friendly name = group name)
    entity = hass.states.get(entity_entries[0].entity_id)
    assert entity is not None
    assert entity.name == FIXTURE_GRP_WITH_ENTITIES_NAME

    # Verify device info points to the group device
    device = device_registry.async_get(group_proxy.device_id)
    assert device is not None
    config_entry_id = gateway_proxy.config_entry.entry_id
    expected_identifier = (
        f"{config_entry_id}_group_0x{FIXTURE_GRP_WITH_ENTITIES_ID:04x}"
    )
    assert group_proxy.device_identifier == expected_identifier
    assert ("zha", expected_identifier) in device.identifiers
    assert device.manufacturer == "Zigbee"
    assert device.model == "Group"
    assert device.entry_type == dr.DeviceEntryType.SERVICE


def _group_and_member_switches(hass: HomeAssistant) -> tuple[str, list[str]]:
    """Return the Zigbee group switch and the switches of its members."""
    gateway_proxy = get_zha_gateway_proxy(hass)
    group_proxy = gateway_proxy.group_proxies[FIXTURE_GRP_WITH_ENTITIES_ID]
    assert group_proxy.device_id is not None
    registry = er.async_get(hass)
    group_switches = [
        entry.entity_id
        for entry in er.async_entries_for_device(
            registry, group_proxy.device_id, include_disabled_entities=True
        )
        if entry.domain == SWITCH_DOMAIN
    ]
    assert len(group_switches) == 1

    member_ids: list[str] = []
    for device_proxy in gateway_proxy.device_proxies.values():
        entity_id = find_entity_id(SWITCH_DOMAIN, device_proxy, hass)
        if entity_id is not None and entity_id not in group_switches:
            member_ids.append(entity_id)
    assert len(member_ids) == 2
    return group_switches[0], member_ids


async def _call_switch(
    hass: HomeAssistant, entity_id: str, service: str, user_name: str
) -> Context:
    """Call a switch service as a specific user."""
    user = await hass.auth.async_create_user(user_name, group_ids=[GROUP_ID_ADMIN])
    context = Context(user_id=user.id)
    with patch(
        "zigpy.zcl.Cluster.request",
        new=AsyncMock(return_value=[0x00, Status.SUCCESS]),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {"entity_id": entity_id},
            blocking=True,
            context=context,
        )
    return context


async def _wait_for_group_refresh(hass: HomeAssistant) -> None:
    """Run the library's debounced group update.

    The group schedules that update with call_soon_threadsafe, so the timer does
    not exist until the loop has run the queued callback.
    """
    await hass.async_block_till_done(wait_background_tasks=True)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("zigpy_app_controller_with_group")
async def test_group_state_inherits_member_context(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[Any, Any, None]],
) -> None:
    """A member command is the cause of the Zigbee group's state change."""
    await setup_zha()
    group_id, member_ids = _group_and_member_switches(hass)
    assert hass.states.get(group_id).state == STATE_OFF

    context = await _call_switch(hass, member_ids[0], "turn_on", "member-user")

    member_state = hass.states.get(member_ids[0])
    assert member_state is not None
    assert member_state.state == STATE_ON
    assert member_state.context.id == context.id

    await _wait_for_group_refresh(hass)

    group_state = hass.states.get(group_id)
    assert group_state is not None
    assert group_state.state == STATE_ON
    assert group_state.context.id == context.id
    assert group_state.context.user_id == context.user_id


@pytest.mark.usefixtures("zigpy_app_controller_with_group")
async def test_group_uses_the_latest_member_in_one_refresh(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[Any, Any, None]],
) -> None:
    """Two member commands before one refresh record the later command."""
    await setup_zha()
    group_id, member_ids = _group_and_member_switches(hass)

    await _call_switch(hass, member_ids[0], "turn_on", "alice")
    second = await _call_switch(hass, member_ids[1], "turn_on", "bob")
    await _wait_for_group_refresh(hass)

    group_state = hass.states.get(group_id)
    assert group_state is not None
    assert group_state.state == STATE_ON
    assert group_state.context.id == second.id
    assert group_state.context.user_id == second.user_id


@pytest.mark.usefixtures("zigpy_app_controller_with_group")
async def test_group_keeps_a_member_context_with_no_user(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[Any, Any, None]],
) -> None:
    """A member command that has no user is still the group's cause."""
    await setup_zha()
    group_id, member_ids = _group_and_member_switches(hass)
    context = Context()
    with patch(
        "zigpy.zcl.Cluster.request",
        new=AsyncMock(return_value=[0x00, Status.SUCCESS]),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            "turn_on",
            {"entity_id": member_ids[0]},
            blocking=True,
            context=context,
        )
    await _wait_for_group_refresh(hass)

    group_state = hass.states.get(group_id)
    assert group_state is not None
    assert group_state.state == STATE_ON
    assert group_state.context.id == context.id
    assert group_state.context.user_id is None


@pytest.mark.usefixtures("zigpy_app_controller_with_group")
async def test_unchanged_member_does_not_replace_the_group_cause(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[Any, Any, None]],
) -> None:
    """A member whose state did not change does not take the group's cause."""
    await setup_zha()
    group_id, member_ids = _group_and_member_switches(hass)
    context = await _call_switch(hass, member_ids[0], "turn_on", "alice")

    other = hass.data[SWITCH_DOMAIN].get_entity(member_ids[1])
    assert other is not None
    other._handle_zha_entity_state_changed(
        EntityStateChangedEvent(
            platform=SWITCH_DOMAIN,
            unique_id=other.unique_id,
            state_diff={"is_on": False},
        )
    )
    await _wait_for_group_refresh(hass)

    group_state = hass.states.get(group_id)
    assert group_state is not None
    assert group_state.state == STATE_ON
    assert group_state.context.user_id == context.user_id


@pytest.mark.usefixtures("zigpy_app_controller_with_group")
async def test_group_command_context_is_not_replaced_by_members(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[Any, Any, None]],
) -> None:
    """A command sent to the group keeps its own cause."""
    await setup_zha()
    group_id, _member_ids = _group_and_member_switches(hass)

    context = await _call_switch(hass, group_id, "turn_on", "group-user")
    await _wait_for_group_refresh(hass)

    group_state = hass.states.get(group_id)
    assert group_state is not None
    assert group_state.state == STATE_ON
    assert group_state.context.id == context.id
    assert group_state.context.user_id == context.user_id

    # A member report with no user of its own is the echo of this command.
    member_id = _group_and_member_switches(hass)[1][0]
    hass.states.async_set(member_id, STATE_ON)
    member_entity = hass.data[SWITCH_DOMAIN].get_entity(member_id)
    assert member_entity is not None
    member_entity._async_forward_context_to_groups()
    entity = hass.data[SWITCH_DOMAIN].get_entity(group_id)
    assert entity is not None
    entity._handle_zha_entity_state_changed(
        EntityStateChangedEvent(
            platform=SWITCH_DOMAIN,
            unique_id=entity.unique_id,
            group_id=FIXTURE_GRP_WITH_ENTITIES_ID,
            state_diff={"available": False},
        )
    )

    group_state = hass.states.get(group_id)
    assert group_state is not None
    assert group_state.state == STATE_UNAVAILABLE
    assert group_state.context.user_id == context.user_id


@pytest.mark.usefixtures("zigpy_app_controller_with_group")
async def test_group_drops_a_member_context_after_the_refresh_window(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[Any, Any, None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member context is not reused for a group update that comes later."""
    await setup_zha()
    group_id, member_ids = _group_and_member_switches(hass)

    await _call_switch(hass, member_ids[0], "turn_on", "member-user")
    entity = hass.data[SWITCH_DOMAIN].get_entity(group_id)
    assert entity is not None
    later = time.time() + 10
    monkeypatch.setattr("homeassistant.components.zha.entity.time.time", lambda: later)
    entity._handle_zha_entity_state_changed(
        EntityStateChangedEvent(
            platform=SWITCH_DOMAIN,
            unique_id=entity.unique_id,
            group_id=FIXTURE_GRP_WITH_ENTITIES_ID,
            state_diff={"is_on": True},
        )
    )
    monkeypatch.undo()
    await _wait_for_group_refresh(hass)

    group_state = hass.states.get(group_id)
    assert group_state is not None
    assert group_state.state == STATE_ON
    assert group_state.context.user_id is None


@pytest.mark.usefixtures("zigpy_app_controller_with_group")
async def test_group_context_follows_a_later_member_command(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[Any, Any, None]],
) -> None:
    """A new member command replaces a context the group inherited earlier."""
    await setup_zha()
    group_id, member_ids = _group_and_member_switches(hass)

    first = await _call_switch(hass, member_ids[0], "turn_on", "user-a")
    await _wait_for_group_refresh(hass)
    assert hass.states.get(group_id).context.user_id == first.user_id

    context = await _call_switch(hass, member_ids[0], "turn_off", "user-b")
    await _wait_for_group_refresh(hass)

    group_state = hass.states.get(group_id)
    assert group_state is not None
    assert group_state.state == STATE_OFF
    assert group_state.context.id == context.id
    assert group_state.context.user_id == context.user_id


@pytest.mark.usefixtures("zigpy_app_controller_with_group")
async def test_group_ignores_a_member_context_it_was_not_given(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[Any, Any, None]],
) -> None:
    """Only a context the member handed over can become the group's cause."""
    await setup_zha()
    group_id, member_ids = _group_and_member_switches(hass)

    context = await _call_switch(hass, member_ids[0], "turn_on", "member-user")
    await _wait_for_group_refresh(hass)
    assert hass.states.get(group_id).context.user_id == context.user_id

    other = await hass.auth.async_create_user("other-user", group_ids=[GROUP_ID_ADMIN])
    hass.states.async_set(member_ids[1], STATE_ON, context=Context(user_id=other.id))

    entity = hass.data[SWITCH_DOMAIN].get_entity(group_id)
    assert entity is not None
    entity._handle_zha_entity_state_changed(
        EntityStateChangedEvent(
            platform=SWITCH_DOMAIN,
            unique_id=entity.unique_id,
            group_id=FIXTURE_GRP_WITH_ENTITIES_ID,
            state_diff={"available": False},
        )
    )

    group_state = hass.states.get(group_id)
    assert group_state is not None
    assert group_state.state == STATE_UNAVAILABLE
    assert group_state.context.user_id == context.user_id
