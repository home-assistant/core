"""Velbus switch platform tests."""

from typing import Literal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from velbusaio.config import ConfigParameter

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.velbus.switch import VelbusChannelActionSwitch
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import get_entity_id, init_integration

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

CHANNEL_ACTION_IS_ON_CASES: list[tuple[str, bool, bool, bool, bool]] = [
    ("inhibit", True, False, False, True),
    ("forced_on", False, True, False, True),
    ("forced_off", False, False, True, True),
    ("forced_up", False, True, False, True),
    ("forced_down", False, False, True, True),
]


def _action_param(key: str) -> ConfigParameter:
    async def _getter() -> bool:
        return False

    async def _setter(_value: bool) -> None:
        return None

    return ConfigParameter(
        key=key,
        label=key,
        kind="bool",
        getter=_getter,
        setter=_setter,
        channel=1,
    )


def test_channel_action_switch_translation_sub_device() -> None:
    """Child devices use action-only entity names."""
    channel = MagicMock()
    channel.is_sub_device.return_value = True
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 1
    channel.get_module_serial.return_value = "abc"

    entity = VelbusChannelActionSwitch(channel, _action_param("inhibit"))

    assert entity.translation_key == "inhibit"
    assert entity.translation_placeholders == {}


def test_channel_action_switch_translation_module_channel() -> None:
    """Module-level channels include the channel name in entity names."""
    channel = MagicMock()
    channel.is_sub_device.return_value = False
    channel.get_name.return_value = "Output 2"
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 2
    channel.get_module_serial.return_value = "abc"

    entity = VelbusChannelActionSwitch(channel, _action_param("inhibit"))

    assert entity.translation_key == "inhibit_channel"
    assert entity.translation_placeholders == {"channel_name": "Output 2"}


@pytest.mark.parametrize(
    ("param_key", "is_inhibit", "is_forced_on", "is_forced_off", "expected"),
    CHANNEL_ACTION_IS_ON_CASES,
)
def test_channel_action_switch_is_on(
    param_key: str,
    is_inhibit: bool,
    is_forced_on: bool,
    is_forced_off: bool,
    expected: bool,
) -> None:
    """Status mapping uses inhibit and forced flags (covers map up/down to on/off)."""
    channel = MagicMock()
    channel.is_sub_device.return_value = True
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 1
    channel.get_module_serial.return_value = "abc"
    channel.is_inhibit.return_value = is_inhibit
    channel.is_forced_on.return_value = is_forced_on
    channel.is_forced_off.return_value = is_forced_off

    entity = VelbusChannelActionSwitch(channel, _action_param(param_key))

    assert entity.is_on is expected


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
