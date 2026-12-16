"""Test AlarmDecoder entities with more than one config entry."""

from collections.abc import Callable, Generator
from types import SimpleNamespace
from typing import Self
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.alarmdecoder.const import (
    CONF_ZONE_NAME,
    CONF_ZONE_TYPE,
    DOMAIN,
    OPTIONS_ZONES,
    PROTOCOL_SOCKET,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_PROTOCOL, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

SERIAL = "ffffffff"


class Handlers(list):
    """Stand-in for an alarmdecoder event: `+=` adds a handler."""

    def __iadd__(self, handler: Callable[..., None]) -> Self:
        """Add a handler."""
        self.append(handler)
        return self


def _make_controller() -> MagicMock:
    """Return a connected controller that reports the shared serial."""
    controller = MagicMock()
    controller.is_init = AsyncMock(return_value=True)
    controller.serial_number = SERIAL
    controller.version_number = "V2.2a.8.8"
    for event in (
        "on_message",
        "on_rfx_message",
        "on_zone_fault",
        "on_zone_restore",
        "on_close",
        "on_expander_message",
    ):
        setattr(controller, event, Handlers())
    return controller


@pytest.fixture
def controllers() -> Generator[dict[str, MagicMock]]:
    """Patch the connection; return each host's controller."""
    controllers = {host: _make_controller() for host in ("first", "second")}
    with (
        patch(
            "homeassistant.components.alarmdecoder.SocketDevice",
            side_effect=lambda interface: interface[0],
        ),
        patch(
            "homeassistant.components.alarmdecoder.AdExt",
            side_effect=controllers.__getitem__,
        ),
    ):
        yield controllers


def _add_entry(
    hass: HomeAssistant, host: str, minor_version: int = 2
) -> MockConfigEntry:
    """Add a socket entry with zone 1 configured."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=host,
        minor_version=minor_version,
        data={CONF_PROTOCOL: PROTOCOL_SOCKET, CONF_HOST: host, CONF_PORT: 10000},
        options={
            OPTIONS_ZONES: {"1": {CONF_ZONE_NAME: "Door", CONF_ZONE_TYPE: "door"}}
        },
    )
    entry.add_to_hass(hass)
    return entry


def _panel_message(text: str) -> SimpleNamespace:
    """Return a disarmed panel message showing text."""
    return SimpleNamespace(
        text=text,
        alarm_sounding=False,
        fire_alarm=False,
        armed_away=False,
        armed_home=False,
        entry_delay_off=False,
        perimeter_only=False,
        ac_power=True,
        alarm_event_occurred=False,
        backlight_on=False,
        battery_low=False,
        check_zone=False,
        chime_on=False,
        programming_mode=False,
        ready=True,
        zone_bypassed=False,
    )


def _entity_id(
    entity_registry: er.EntityRegistry, platform: str, unique_id: str
) -> str:
    """Return the entity ID registered for a unique ID."""
    entity_id = entity_registry.async_get_entity_id(platform, DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


async def _async_setup(hass: HomeAssistant, *entries: MockConfigEntry) -> None:
    """Set up the integration, which sets up every entry, and check them."""
    await hass.config_entries.async_setup(entries[0].entry_id)
    await hass.async_block_till_done()
    for entry in entries:
        assert entry.state is ConfigEntryState.LOADED


async def test_entries_with_same_serial(
    hass: HomeAssistant,
    controllers: dict[str, MagicMock],
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Two entries whose devices report one serial get their own entities."""
    first = _add_entry(hass, "first")
    second = _add_entry(hass, "second")
    await _async_setup(hass, first, second)

    for entry in (first, second):
        entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        assert sorted(entity.unique_id for entity in entities) == [
            f"{entry.entry_id}-display",
            f"{entry.entry_id}-panel",
            f"{entry.entry_id}-zone-1",
        ]
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, SERIAL), entry.entry_id
        )
        assert device is not None
        assert device.serial_number == SERIAL


async def test_messages_reach_only_their_entry(
    hass: HomeAssistant,
    controllers: dict[str, MagicMock],
    entity_registry: er.EntityRegistry,
) -> None:
    """A message from one interface updates only that entry's entities."""
    first = _add_entry(hass, "first")
    second = _add_entry(hass, "second")
    await _async_setup(hass, first, second)

    def ids(entry: MockConfigEntry) -> tuple[str, str]:
        return (
            _entity_id(entity_registry, "sensor", f"{entry.entry_id}-display"),
            _entity_id(entity_registry, "binary_sensor", f"{entry.entry_id}-zone-1"),
        )

    first_display, first_zone = ids(first)
    second_display, second_zone = ids(second)

    controller = controllers["first"]
    for handler in controller.on_message:
        handler(controller, _panel_message("FIRST READY"))
    for handler in controller.on_zone_fault:
        handler(controller, 1)
    await hass.async_block_till_done()

    assert hass.states.get(first_display).state == "FIRST READY"
    assert hass.states.get(first_zone).state == STATE_ON
    assert hass.states.get(second_display).state != "FIRST READY"
    assert hass.states.get(second_zone).state == STATE_OFF


async def test_migrate_unique_ids(
    hass: HomeAssistant,
    controllers: dict[str, MagicMock],
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Serial-based unique IDs and device move to the config entry."""
    entry = _add_entry(hass, "first", minor_version=1)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, SERIAL)}
    )
    old = {
        "alarm_control_panel": f"{SERIAL}-panel",
        "sensor": f"{SERIAL}-display",
        "binary_sensor": f"{SERIAL}-zone-1",
    }
    entity_ids = {
        platform: entity_registry.async_get_or_create(
            platform,
            DOMAIN,
            unique_id,
            config_entry=entry,
            device_id=device.id,
            suggested_object_id=f"kept_{platform}",
        ).entity_id
        for platform, unique_id in old.items()
    }

    await _async_setup(hass, entry)

    assert entry.minor_version == 2
    for platform, unique_id in old.items():
        new_unique_id = unique_id.replace(SERIAL, entry.entry_id)
        assert (
            _entity_id(entity_registry, platform, new_unique_id) == entity_ids[platform]
        )
        assert entity_registry.async_get(entity_ids[platform]).device_id == device.id


async def test_migrate_shared_device(
    hass: HomeAssistant,
    controllers: dict[str, MagicMock],
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Entries that shared a device through one serial each end up with their own."""
    first = _add_entry(hass, "first", minor_version=1)
    second = _add_entry(hass, "second", minor_version=1)
    # Before the per-entry device registry, the entry that set up last took
    # the device; the other entry's panel was dropped as a duplicate.
    device = device_registry.async_get_or_create(
        config_entry_id=second.entry_id, identifiers={(DOMAIN, SERIAL)}
    )
    first_panel = entity_registry.async_get_or_create(
        "alarm_control_panel",
        DOMAIN,
        f"{SERIAL}-panel",
        config_entry=first,
        device_id=device.id,
    ).entity_id

    await _async_setup(hass, first, second)

    assert (
        _entity_id(entity_registry, "alarm_control_panel", f"{first.entry_id}-panel")
        == first_panel
    )
    for entry in (first, second):
        own_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, SERIAL), entry.entry_id
        )
        assert own_device is not None
        panel = entity_registry.async_get(
            _entity_id(
                entity_registry, "alarm_control_panel", f"{entry.entry_id}-panel"
            )
        )
        assert panel.device_id == own_device.id
