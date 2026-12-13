"""Velbus switch platform tests."""

from collections.abc import Awaitable, Callable
from typing import Literal, cast
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import EntityStateAttribute, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import get_entity_id, init_integration

StatusUpdateCallback = Callable[[], Awaitable[None]]

SetterName = Literal["set_inhibit", "set_forced_on", "set_forced_off"]

CHANNEL_ACTION_SERVICE_CASES: list[tuple[str, SetterName, str]] = [
    ("qwerty123-55-inhibit", "set_inhibit", "mock_relay"),
    ("qwerty123-55-forced_on", "set_forced_on", "mock_relay"),
    ("qwerty123-55-forced_off", "set_forced_off", "mock_relay"),
    ("a1b2c3d4e5f6g7-10-inhibit", "set_inhibit", "mock_dimmer"),
    ("a1b2c3d4e5f6g7-10-forced_on", "set_forced_on", "mock_dimmer"),
    ("a1b2c3d4e5f6g7-10-forced_off", "set_forced_off", "mock_dimmer"),
    ("1234-9-inhibit", "set_inhibit", "mock_cover"),
    ("1234-9-forced_up", "set_forced_on", "mock_cover"),
    ("1234-9-forced_down", "set_forced_off", "mock_cover"),
]

CHANNEL_ACTION_STATE_CASES: list[tuple[str, str, dict[str, bool]]] = [
    ("qwerty123-55-inhibit", "mock_relay", {"is_inhibit": True}),
    ("qwerty123-55-forced_on", "mock_relay", {"is_forced_on": True}),
    ("qwerty123-55-forced_off", "mock_relay", {"is_forced_off": True}),
    ("1234-9-forced_up", "mock_cover", {"is_forced_on": True}),
    ("1234-9-forced_down", "mock_cover", {"is_forced_off": True}),
]


async def _fire_channel_status_updates(channel: AsyncMock) -> None:
    """Run every entity callback registered on a Velbus channel."""
    channel.on_status_update.assert_called()
    for call in channel.on_status_update.call_args_list:
        await cast(StatusUpdateCallback, call.args[0])()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_switch_disabled(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_relay: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disabled switch entity."""
    # make sure the valbuasio channel is_connected method returns false
    mock_relay.is_connected.return_value = False

    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_switch_on_off(
    hass: HomeAssistant,
    mock_relay: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test switching relay on and off press."""
    await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, SWITCH_DOMAIN, "qwerty123-55")
    # turn off
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_relay.turn_off.assert_called_once_with()
    # turn on
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_relay.turn_on.assert_called_once_with()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_channel_action_switch_child_device_naming(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Child-device action switches use action-only translated names."""
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, config_entry)

    entity_id = get_entity_id(entity_registry, SWITCH_DOMAIN, "qwerty123-55-inhibit")
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.translation_key == "inhibit"

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "RelayName Inhibit"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_channel_action_switch_module_channel_naming(
    hass: HomeAssistant,
    mock_dimmer: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Module-level channels include the channel name in action labels."""
    mock_dimmer.is_sub_device.return_value = False

    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, config_entry)

    entity_id = get_entity_id(
        entity_registry, SWITCH_DOMAIN, "a1b2c3d4e5f6g7-10-inhibit"
    )
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.translation_key == "inhibit_channel"

    state = hass.states.get(entity_id)
    assert state is not None
    friendly_name = state.attributes[EntityStateAttribute.FRIENDLY_NAME]
    assert friendly_name is not None
    assert friendly_name.startswith("Dimmer full name ")
    assert friendly_name.endswith(" Dimmer Inhibit")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("unique_id", "channel_fixture", "active_flags"), CHANNEL_ACTION_STATE_CASES
)
async def test_channel_action_switch_state_updates(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    request: pytest.FixtureRequest,
    unique_id: str,
    channel_fixture: str,
    active_flags: dict[str, bool],
) -> None:
    """Published state follows inhibit/forced flags (cover up/down map to on/off)."""
    channel: AsyncMock = request.getfixturevalue(channel_fixture)
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, config_entry)

    entity_id = get_entity_id(entity_registry, SWITCH_DOMAIN, unique_id)
    assert hass.states.get(entity_id).state == "off"

    channel.is_inhibit.return_value = active_flags.get("is_inhibit", False)
    channel.is_forced_on.return_value = active_flags.get("is_forced_on", False)
    channel.is_forced_off.return_value = active_flags.get("is_forced_off", False)
    await _fire_channel_status_updates(channel)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "on"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("unique_id", "setter_name", "channel_fixture"), CHANNEL_ACTION_SERVICE_CASES
)
@pytest.mark.parametrize(
    ("service", "expected_value"),
    [(SwitchService.TURN_ON, True), (SwitchService.TURN_OFF, False)],
)
async def test_channel_action_switch_services(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    request: pytest.FixtureRequest,
    unique_id: str,
    setter_name: SetterName,
    channel_fixture: str,
    service: str,
    expected_value: bool,
) -> None:
    """Activate and cancel inhibit/forced actions on relay, dimmer, and cover."""
    channel: AsyncMock = request.getfixturevalue(channel_fixture)
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, SWITCH_DOMAIN, unique_id)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    setter = getattr(channel, setter_name)
    setter.assert_awaited_once_with(expected_value)
