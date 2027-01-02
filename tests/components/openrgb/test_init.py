"""Tests for the OpenRGB integration init."""

from collections.abc import Awaitable, Callable
import copy
import errno
import socket
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from openrgb.utils import ControllerParsingError, OpenRGBDisconnected, SDKVersionError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.openrgb import async_remove_config_entry_device
from homeassistant.components.openrgb.const import DOMAIN, SCAN_INTERVAL, UID_SEPARATOR
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util.file import WriteError


async def test_entry_setup_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
) -> None:
    """Test entry setup and unload."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data is not None

    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert mock_openrgb_client.disconnect.called


@pytest.mark.usefixtures("mock_openrgb_client")
async def test_remove_config_entry_device_server(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that server device cannot be removed."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    server_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.entry_id), mock_config_entry.entry_id
    )

    assert server_device is not None

    # Try to remove server device - should be blocked
    result = await async_remove_config_entry_device(
        hass, mock_config_entry, server_device
    )

    assert result is False


@pytest.mark.usefixtures("mock_openrgb_client")
async def test_remove_config_entry_device_still_connected(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that connected devices cannot be removed."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Get a device that's in coordinator.data (still connected)
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    rgb_device = next(
        (d for d in devices if d.identifiers != {(DOMAIN, mock_config_entry.entry_id)}),
        None,
    )

    # pylint: disable-next=home-assistant-test-non-deterministic
    if rgb_device:
        # Try to remove device that's still connected - should be blocked
        result = await async_remove_config_entry_device(
            hass, mock_config_entry, rgb_device
        )
        assert result is False


@pytest.mark.usefixtures("mock_openrgb_client")
async def test_remove_config_entry_device_disconnected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that disconnected devices can be removed."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Create a device that's not in coordinator.data (disconnected)
    entry_id = mock_config_entry.entry_id
    server_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry_id), entry_id
    )
    disconnected_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={
            (
                DOMAIN,
                UID_SEPARATOR.join(
                    [
                        entry_id,
                        "KEYBOARD",
                        "Old Vendor",
                        "Old Device",
                        "OLD123",
                        "Old Location",
                    ]
                ),
            )
        },
        name="Old Disconnected Device",
        via_device_id=server_device.id,
    )

    # Try to remove disconnected device - should succeed
    result = await async_remove_config_entry_device(
        hass, mock_config_entry, disconnected_device
    )

    assert result is True


@pytest.mark.usefixtures("mock_openrgb_client")
async def test_remove_config_entry_device_with_multiple_identifiers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device removal with multiple domain identifiers."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entry_id = mock_config_entry.entry_id
    server_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry_id), entry_id
    )

    # Create a device with identifiers from multiple domains
    device_with_multiple_identifiers = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={
            ("other_domain", "some_other_id"),  # This should be skipped
            (
                DOMAIN,
                UID_SEPARATOR.join(
                    [
                        entry_id,
                        "DEVICE",
                        "Vendor",
                        "Name",
                        "SERIAL123",
                        "Location",
                    ]
                ),
            ),  # This is a disconnected OpenRGB device
        },
        name="Multi-Domain Device",
        via_device_id=server_device.id,
    )

    # Try to remove device - should succeed because the OpenRGB
    # identifier is disconnected
    result = await async_remove_config_entry_device(
        hass, mock_config_entry, device_with_multiple_identifiers
    )

    assert result is True


@pytest.mark.parametrize(
    ("exception", "expected_state"),
    [
        (ConnectionRefusedError, ConfigEntryState.SETUP_RETRY),
        (OpenRGBDisconnected, ConfigEntryState.SETUP_RETRY),
        (ControllerParsingError, ConfigEntryState.SETUP_RETRY),
        (TimeoutError, ConfigEntryState.SETUP_RETRY),
        (socket.gaierror, ConfigEntryState.SETUP_RETRY),
        (
            OSError(errno.EHOSTUNREACH, "Host is unreachable"),
            ConfigEntryState.SETUP_RETRY,
        ),
        (SDKVersionError, ConfigEntryState.SETUP_RETRY),
        (RuntimeError("Test error"), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_entry_exceptions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    exception: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test setup entry with various exceptions."""
    mock_config_entry.add_to_hass(hass)

    mock_openrgb_client.client_class_mock.side_effect = exception

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is expected_state


async def test_reconnection_on_update_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that coordinator reconnects when update fails."""
    mock_config_entry.add_to_hass(hass)

    # Set up the integration
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Verify initial state
    state = hass.states.get("light.ene_dram")
    assert state
    assert state.state == STATE_ON

    # Reset mock call counts after initial setup
    mock_openrgb_client.update.reset_mock()
    mock_openrgb_client.connect.reset_mock()

    # Simulate the first update call failing, then second succeeding
    mock_openrgb_client.update.side_effect = [
        OpenRGBDisconnected(),
        None,  # Second call succeeds after reconnect
    ]

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Verify that disconnect and connect were called (reconnection happened)
    mock_openrgb_client.disconnect.assert_called_once()
    mock_openrgb_client.connect.assert_called_once()

    # Verify that update was called twice (once failed, once after reconnect)
    assert mock_openrgb_client.update.call_count == 2

    # Verify that the light is still available after successful reconnect
    state = hass.states.get("light.ene_dram")
    assert state
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    "connect_exception",
    [
        pytest.param(ConnectionRefusedError(), id="connection_refused"),
        pytest.param(
            OSError(errno.EHOSTUNREACH, "Host is unreachable"), id="host_unreachable"
        ),
    ],
)
async def test_reconnection_fails_second_attempt(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    connect_exception: Exception,
) -> None:
    """Test that coordinator fails when reconnection also fails."""
    mock_config_entry.add_to_hass(hass)

    # Set up the integration
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Verify initial state
    state = hass.states.get("light.ene_dram")
    assert state
    assert state.state == STATE_ON

    # Reset mock call counts after initial setup
    mock_openrgb_client.update.reset_mock()
    mock_openrgb_client.connect.reset_mock()

    # Simulate the first update call failing, and reconnection also failing
    mock_openrgb_client.update.side_effect = [
        OpenRGBDisconnected(),
        None,  # Second call would succeed if reconnect worked
    ]

    # Simulate connect raising an exception to mimic failed reconnection
    mock_openrgb_client.connect.side_effect = connect_exception

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Verify that the light became unavailable after failed reconnection
    state = hass.states.get("light.ene_dram")
    assert state
    assert state.state == STATE_UNAVAILABLE
    # A connection failure is expected, not an unexpected error with a traceback
    assert "Unexpected error fetching" not in caplog.text

    # Verify that disconnect and connect were called (reconnection was attempted)
    mock_openrgb_client.disconnect.assert_called_once()
    mock_openrgb_client.connect.assert_called_once()

    # Verify that update was only called in the first attempt
    mock_openrgb_client.update.assert_called_once()


async def test_normal_update_without_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that normal updates work without triggering reconnection."""
    mock_config_entry.add_to_hass(hass)

    # Set up the integration
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Verify initial state
    state = hass.states.get("light.ene_dram")
    assert state
    assert state.state == STATE_ON

    # Reset mock call counts after initial setup
    mock_openrgb_client.update.reset_mock()
    mock_openrgb_client.connect.reset_mock()

    # Simulate successful update
    mock_openrgb_client.update.side_effect = None
    mock_openrgb_client.update.return_value = None

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Verify that disconnect and connect were NOT called (no reconnection needed)
    mock_openrgb_client.disconnect.assert_not_called()
    mock_openrgb_client.connect.assert_not_called()

    # Verify that update was called only once
    mock_openrgb_client.update.assert_called_once()

    # Verify that the light is still available
    state = hass.states.get("light.ene_dram")
    assert state
    assert state.state == STATE_ON


def _light_unique_ids(
    entity_registry: er.EntityRegistry, entry: MockConfigEntry
) -> set[str]:
    """Return the unique ids of every light registered for the entry."""
    return {
        registry_entry.unique_id
        for registry_entry in er.async_entries_for_config_entry(
            entity_registry, entry.entry_id
        )
        if registry_entry.domain == Platform.LIGHT
    }


def _device_at(device: MagicMock, serial: str, location: str) -> MagicMock:
    """Return a copy of the mocked device with the given serial and location."""
    copied = copy.deepcopy(device)
    copied.metadata.serial = serial
    copied.metadata.location = location
    return copied


def _key(entry: MockConfigEntry, serial: str, location: str) -> str:
    """Build a device key for the mocked device."""
    return UID_SEPARATOR.join(
        [entry.entry_id, "DRAM", "ENE", "ENE SMBus Device", serial, location]
    )


async def _assert_light_targets(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_id: str,
    expected: MagicMock,
    *others: MagicMock,
) -> None:
    """Assert that turning on the light reaches only the expected controller."""
    freezer.tick(SCAN_INTERVAL * 3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    for device in (expected, *others):
        device.set_color.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGB_COLOR: (0, 255, 0),
        },
        blocking=True,
    )
    assert expected.set_color.called
    for other in others:
        assert not other.set_color.called


@pytest.mark.parametrize(
    ("location", "expected_location"),
    [
        ("HID: /dev/hidraw14", "hid_0"),
        # USB locations are libusb bus paths and move the same way
        ("USB: 1-8.2.2.1.1", "usb_0"),
    ],
)
async def test_device_key_replaces_unstable_location(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    location: str,
    expected_location: str,
) -> None:
    """Test that an unstable connection path is replaced given a serial."""
    mock_openrgb_client.devices = [
        _device_at(mock_openrgb_device, "IO2105F28204577", location)
    ]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == {
        _key(mock_config_entry, "IO2105F28204577", expected_location)
    }


async def test_device_key_normalizes_padded_serial(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a serial of only padding is treated as not reported.

    Some controllers answer a serial request with padding when the hardware
    cannot supply one, which must not be mistaken for a real serial.
    """
    mock_openrgb_client.devices = [
        _device_at(mock_openrgb_device, "        ", "HID: /dev/hidraw14")
    ]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == {
        _key(mock_config_entry, "none", "hid_0")
    }


@pytest.mark.parametrize(
    ("serial", "expected_location"),
    [
        ("", "i2c_0, address 0x70"),
        ("SERIAL123", "i2c_0, address 0x70"),
    ],
)
async def test_device_key_replaces_i2c_bus(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    serial: str,
    expected_location: str,
) -> None:
    """Test that an I2C bus is replaced but its address is kept.

    Linux renumbers the I2C bus across reboots while the address stays fixed, so
    only the bus may be dropped. Dropping the address too would let two devices
    on different addresses collapse onto one key.
    """
    mock_openrgb_client.devices = [
        _device_at(mock_openrgb_device, serial, "I2C: PIIX4, address 0x70")
    ]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == {
        _key(mock_config_entry, serial or "none", expected_location)
    }


async def test_device_key_survives_renumbered_i2c_bus(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that renumbering the I2C bus does not register the device again."""
    device = _device_at(mock_openrgb_device, "SERIAL123", "I2C: i2c-1, address 0x70")
    mock_openrgb_client.devices = [device]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    before = _light_unique_ids(entity_registry, mock_config_entry)

    device.metadata.location = "I2C: i2c-3, address 0x70"
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == before
    assert before == {_key(mock_config_entry, "SERIAL123", "i2c_0, address 0x70")}


async def test_device_key_keeps_unsplittable_i2c_location(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that an I2C location with no address part is left alone.

    There is nothing to keep once the bus is dropped, so replacing it would
    discard the only discriminator the device has.
    """
    location = "I2C: PIIX4"
    mock_openrgb_client.devices = [
        _device_at(mock_openrgb_device, "SERIAL123", location)
    ]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == {
        _key(mock_config_entry, "SERIAL123", location)
    }


async def test_device_key_survives_changed_connection_path(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that unchanged hardware keeps its identity on a new path.

    Connection paths are reassigned when a device reconnects and on every
    reboot, which previously registered the device again as a duplicate.
    """
    device = _device_at(mock_openrgb_device, "IO2105F28204577", "HID: /dev/hidraw14")
    mock_openrgb_client.devices = [device]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    unique_ids_before = _light_unique_ids(entity_registry, mock_config_entry)
    assert len(unique_ids_before) == 1

    # Same hardware, reconnected on a different path
    device.metadata.location = "HID: /dev/hidraw31"

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == unique_ids_before


async def test_migrate_hid_device_key(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that already registered keys drop the HID connection path."""
    mock_openrgb_client.devices = [
        _device_at(mock_openrgb_device, "IO2105F28204577", "HID: /dev/hidraw31")
    ]

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=1)

    # Registered by version 1, on a path that has since changed
    legacy_key = _key(mock_config_entry, "IO2105F28204577       ", "HID: /dev/hidraw14")
    legacy_entity = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_key, config_entry=mock_config_entry
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_key)},
    )
    foreign_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={("other_domain", legacy_key)},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    stable_key = _key(mock_config_entry, "IO2105F28204577", "hid_0")

    # The existing entity was reused rather than replaced by a duplicate
    migrated = entity_registry.async_get(legacy_entity.entity_id)
    assert migrated
    assert migrated.unique_id == stable_key
    assert _light_unique_ids(entity_registry, mock_config_entry) == {stable_key}

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, stable_key), mock_config_entry.entry_id
    )
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, legacy_key), mock_config_entry.entry_id
    )

    # Identifiers owned by another integration are left untouched
    assert device_registry.async_get_device_by_identifier(
        ("other_domain", legacy_key), mock_config_entry.entry_id
    ) == device_registry.async_get(foreign_device.id)

    # The migration ran once and will not run again
    assert mock_config_entry.version == 3


@pytest.mark.usefixtures("mock_openrgb_client")
async def test_migrate_i2c_device_key(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that a version 1 I2C key has its bus replaced and its address kept."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=1)

    legacy_key = _key(mock_config_entry, "SERIAL123", "I2C: i2c-1, address 0x70")
    legacy_entity = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_key, config_entry=mock_config_entry
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_key)},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    stable_key = _key(mock_config_entry, "SERIAL123", "i2c_0, address 0x70")

    migrated = entity_registry.async_get(legacy_entity.entity_id)
    assert migrated
    assert migrated.unique_id == stable_key

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, stable_key), mock_config_entry.entry_id
    )
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, legacy_key), mock_config_entry.entry_id
    )
    assert mock_config_entry.version == 3


@pytest.mark.parametrize(
    ("legacy_serial", "legacy_location"),
    [
        # Nothing would be left to tell devices apart once the bus is dropped
        ("SERIAL123", "I2C: PIIX4"),
        ("none", "I2C: PIIX4"),
    ],
)
@pytest.mark.usefixtures("mock_openrgb_client")
async def test_migrate_leaves_other_keys_alone(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    legacy_serial: str,
    legacy_location: str,
) -> None:
    """Test that a key with no replaceable unstable part is left alone."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=1)

    legacy_key = _key(mock_config_entry, legacy_serial, legacy_location)
    legacy_entity = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_key, config_entry=mock_config_entry
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    untouched = entity_registry.async_get(legacy_entity.entity_id)
    assert untouched
    assert untouched.unique_id == legacy_key
    assert mock_config_entry.version == 3


async def test_migrate_keeps_existing_duplicate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that migration does not collide with an existing registration.

    A duplicate registered before the fix may already occupy the stable key, so
    the legacy entry has to be left alone instead of failing the migration.
    """
    mock_openrgb_client.devices = [
        _device_at(mock_openrgb_device, "IO2105F28204577", "HID: /dev/hidraw14")
    ]

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=1)

    stable_key = _key(mock_config_entry, "IO2105F28204577", "hid_0")
    legacy_key = _key(mock_config_entry, "IO2105F28204577       ", "HID: /dev/hidraw14")
    entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, stable_key, config_entry=mock_config_entry
    )
    legacy_entity = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_key, config_entry=mock_config_entry
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, stable_key)},
    )
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_key)},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    untouched = entity_registry.async_get(legacy_entity.entity_id)
    assert untouched
    assert untouched.unique_id == legacy_key

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, legacy_key), mock_config_entry.entry_id
    ) == device_registry.async_get(legacy_device.id)


@pytest.mark.usefixtures("mock_openrgb_client")
async def test_migrate_ignores_non_device_keys(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that keys which are not device keys are left alone.

    The SDK server device and the profile select entity do not carry a
    location, so they are not in the six part device shape.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=1)

    profile_key = UID_SEPARATOR.join([mock_config_entry.entry_id, "profile"])
    profile_entity = entity_registry.async_get_or_create(
        Platform.SELECT, DOMAIN, profile_key, config_entry=mock_config_entry
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    untouched = entity_registry.async_get(profile_entity.entity_id)
    assert untouched
    assert untouched.unique_id == profile_key


@pytest.mark.usefixtures("mock_openrgb_client")
async def test_migrate_skipped_for_current_version(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that an entry already on the current version is not migrated."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=3)

    legacy_key = _key(mock_config_entry, "IO2105F28204577", "HID: /dev/hidraw14")
    legacy_entity = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_key, config_entry=mock_config_entry
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    untouched = entity_registry.async_get(legacy_entity.entity_id)
    assert untouched
    assert untouched.unique_id == legacy_key


async def test_migrate_device_with_two_openrgb_identifiers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that every identifier on one device is migrated.

    A device carrying more than one identifier must be updated once with all of
    the replacements, otherwise each write reverts the previous one.
    """
    mock_openrgb_client.devices = [
        _device_at(mock_openrgb_device, "IO2105F28204577", "HID: /dev/hidraw14")
    ]

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=1)

    first = _key(mock_config_entry, "IO2105F28204577", "HID: /dev/hidraw14")
    second = _key(mock_config_entry, "382042V02105657", "USB: 1-8.2.2.1.1")
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, first), (DOMAIN, second)},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for serial, bus in (("IO2105F28204577", "hid_0"), ("382042V02105657", "usb_0")):
        assert device_registry.async_get_device_by_identifier(
            (DOMAIN, _key(mock_config_entry, serial, bus)),
            mock_config_entry.entry_id,
        ), f"{serial} was not migrated"

    for stale in (first, second):
        assert not device_registry.async_get_device_by_identifier(
            (DOMAIN, stale), mock_config_entry.entry_id
        )


async def test_device_key_treats_reserved_serial_as_absent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a serial of "none" is treated as not reported.

    "none" is what the key builder writes for a value the device did not report,
    so it cannot also act as one. Reading it both ways would make setup and
    migration disagree and register the device twice.
    """
    mock_openrgb_client.devices = [
        _device_at(mock_openrgb_device, "none", "HID: /dev/hidraw14")
    ]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == {
        _key(mock_config_entry, "none", "hid_0")
    }


@pytest.mark.parametrize(
    ("initial_location", "reconnected_location", "expected_location"),
    [
        ("HID: /dev/hidraw14", "HID: /dev/hidraw31", "hid_0"),
        ("USB: 1-8.2.2.1.1", "USB: 1-8.2.3.1.1", "usb_0"),
    ],
)
async def test_device_key_without_serial_survives_changed_connection_path(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    initial_location: str,
    reconnected_location: str,
    expected_location: str,
) -> None:
    """Test that a serial-less device keeps its identity when its path changes."""
    device = _device_at(mock_openrgb_device, "", initial_location)
    mock_openrgb_client.devices = [device]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    expected = {_key(mock_config_entry, "none", expected_location)}
    assert _light_unique_ids(entity_registry, mock_config_entry) == expected

    device.metadata.location = reconnected_location
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == expected


@pytest.mark.parametrize(
    ("first_location", "second_location", "expected_locations"),
    [
        ("HID: /dev/hidraw14", "HID: /dev/hidraw15", ("hid_0", "hid_1")),
        (
            "I2C: i2c-0, address 0x70",
            "I2C: i2c-1, address 0x70",
            ("i2c_0, address 0x70", "i2c_1, address 0x70"),
        ),
    ],
)
async def test_device_key_disambiguates_identical_devices_without_serial(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    first_location: str,
    second_location: str,
    expected_locations: tuple[str, str],
) -> None:
    """Test that identical serial-less devices receive distinct indexed keys."""
    first = _device_at(mock_openrgb_device, "", first_location)
    first.id = 0
    second = _device_at(mock_openrgb_device, "", second_location)
    second.id = 1
    mock_openrgb_client.devices = [first, second]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == {
        _key(mock_config_entry, "none", expected_locations[0]),
        _key(mock_config_entry, "none", expected_locations[1]),
    }


async def test_device_key_preserves_slots_across_refresh_disconnect_and_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that identical serial-less devices keep their slots and target hardware.

    Disconnecting, reordering, or reloading must not shift the remaining device
    onto the missing device's entity, and reconnecting on a new path should
    reclaim the free slot.
    """
    first = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    first.id = 0
    second = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    second.id = 1
    mock_openrgb_client.devices = [first, second]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    key_0 = _key(mock_config_entry, "none", "hid_0")
    key_1 = _key(mock_config_entry, "none", "hid_1")
    entity_0 = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, key_0)
    entity_1 = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, key_1)
    assert entity_0 is not None
    assert entity_1 is not None

    # Reordering the device list across both a poll and a reload keeps slot bindings
    mock_openrgb_client.devices = [second, first]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await _assert_light_targets(hass, freezer, entity_0, first, second)
    await _assert_light_targets(hass, freezer, entity_1, second, first)

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await _assert_light_targets(hass, freezer, entity_0, first, second)
    await _assert_light_targets(hass, freezer, entity_1, second, first)

    # Disconnecting the first device leaves entity_0 unavailable and entity_1 on second
    mock_openrgb_client.devices = [second]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    state_0 = hass.states.get(entity_0)
    state_1 = hass.states.get(entity_1)
    assert state_0 and state_0.state == STATE_UNAVAILABLE
    assert state_1 and state_1.state == STATE_ON
    await _assert_light_targets(hass, freezer, entity_1, second, first)

    # Reloading while the first device is disconnected still preserves entity_1 on hid_1
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state_0 = hass.states.get(entity_0)
    state_1 = hass.states.get(entity_1)
    assert state_0 and state_0.state == STATE_UNAVAILABLE
    assert state_1 and state_1.state == STATE_ON
    await _assert_light_targets(hass, freezer, entity_1, second, first)

    # Reconnecting the first device on a new HID path reclaims hid_0 (entity_0)
    first.metadata.location = "HID: /dev/hidraw31"
    mock_openrgb_client.devices = [second, first]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state_0 = hass.states.get(entity_0)
    state_1 = hass.states.get(entity_1)
    assert state_0 and state_0.state == STATE_ON
    assert state_1 and state_1.state == STATE_ON
    await _assert_light_targets(hass, freezer, entity_0, first, second)
    await _assert_light_targets(hass, freezer, entity_1, second, first)


async def _poll(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Advance to the next coordinator poll."""
    freezer.tick(SCAN_INTERVAL * 3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _reload(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Reload the config entry."""
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "reconnect",
    [pytest.param(_poll, id="poll"), pytest.param(_reload, id="reload")],
)
async def test_device_key_keeps_unsaved_path_before_peer_reuses_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    fail_slot_saves: Callable[[int], None],
    reconnect: Callable[
        [HomeAssistant, MockConfigEntry, FrozenDateTimeFactory], Awaitable[None]
    ],
) -> None:
    """Test a peer cannot claim a path whose replacement failed to persist."""
    first = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    first.id = 0
    second = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    second.id = 1
    mock_openrgb_client.devices = [first, second]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    key_0 = _key(mock_config_entry, "none", "hid_0")
    key_1 = _key(mock_config_entry, "none", "hid_1")
    entity_0 = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, key_0)
    entity_1 = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, key_1)
    assert entity_0 is not None
    assert entity_1 is not None

    fail_slot_saves(1)
    first.metadata.location = "HID: /dev/hidraw31"
    await _poll(hass, mock_config_entry, freezer)

    second.metadata.location = "HID: /dev/hidraw14"
    mock_openrgb_client.devices = [first, second]
    await reconnect(hass, mock_config_entry, freezer)

    await _assert_light_targets(hass, freezer, entity_0, first, second)
    await _assert_light_targets(hass, freezer, entity_1, second, first)


async def test_device_key_survives_rename_at_unchanged_path(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test renaming one connected composite channel keeps both lights."""
    first = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    first.id = 0
    first.name = "Model"
    second = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    second.id = 1
    second.name = "Model"
    mock_openrgb_client.devices = [first, second]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    key_0 = _key(mock_config_entry, "none", "hid_0")
    key_1 = _key(mock_config_entry, "none", "hid_1")
    entity_0 = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, key_0)
    entity_1 = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, key_1)
    assert entity_0 is not None
    assert entity_1 is not None

    first.name = "Model v2"
    await _assert_light_targets(hass, freezer, entity_0, first, second)
    await _assert_light_targets(hass, freezer, entity_1, second, first)
    assert _light_unique_ids(entity_registry, mock_config_entry) == {key_0, key_1}


async def _disconnect_by_poll(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
) -> None:
    """Poll once while no controller is connected."""
    client.devices = []
    await _poll(hass, entry, freezer)


async def _disconnect_by_sdk_reconnect(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
) -> None:
    """Make the next poll recover from a dropped SDK connection."""
    client.update.side_effect = [OpenRGBDisconnected(), None]


async def _disconnect_by_failed_update(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
) -> None:
    """Poll once while the SDK reconnects but its following update fails."""
    client.update.side_effect = OpenRGBDisconnected()
    await _poll(hass, entry, freezer)
    client.update.side_effect = None


@pytest.mark.parametrize(
    "disconnect",
    [
        pytest.param(_disconnect_by_poll, id="poll"),
        pytest.param(_disconnect_by_sdk_reconnect, id="sdk_reconnect"),
        pytest.param(_disconnect_by_failed_update, id="failed_update"),
    ],
)
async def test_device_key_new_model_at_disconnected_path_gets_new_slot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    disconnect: Callable[
        [HomeAssistant, MockConfigEntry, FrozenDateTimeFactory, MagicMock],
        Awaitable[None],
    ],
) -> None:
    """Test a different model reusing a disconnected device's path gets a new light."""
    model_a = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    model_a.name = "Model A"
    mock_openrgb_client.devices = [model_a]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_a = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_0")
    )
    assert entity_a is not None

    await disconnect(hass, mock_config_entry, freezer, mock_openrgb_client)

    model_b = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    model_b.name = "Model B"
    mock_openrgb_client.devices = [model_b]
    await _poll(hass, mock_config_entry, freezer)
    mock_openrgb_client.update.side_effect = None

    state_a = hass.states.get(entity_a)
    assert state_a and state_a.state == STATE_UNAVAILABLE
    entity_b = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_1")
    )
    assert entity_b is not None
    await _assert_light_targets(hass, freezer, entity_b, model_b, model_a)


async def test_device_key_moved_peer_of_disconnected_device_gets_new_slot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    fail_slot_saves: Callable[[int], None],
) -> None:
    """Test an identical peer moving while the other is away does not guess a slot."""
    first = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    first.id = 0
    second = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    second.id = 1
    mock_openrgb_client.devices = [first, second]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_ids = [
        entity_registry.async_get_entity_id(
            Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", f"hid_{index}")
        )
        for index in (0, 1)
    ]

    second.id = 0
    mock_openrgb_client.devices = [second]
    await _poll(hass, mock_config_entry, freezer)

    # A failed write during an ambiguous move must not retire the persisted slots
    fail_slot_saves(1)
    second.metadata.location = "HID: /dev/hidraw31"
    await _poll(hass, mock_config_entry, freezer)
    assert (
        entity_registry.async_get_entity_id(
            Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_2")
        )
        is None
    )

    await _poll(hass, mock_config_entry, freezer)

    for entity_id in entity_ids:
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state and state.state == STATE_UNAVAILABLE
    entity_moved = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_2")
    )
    assert entity_moved is not None
    await _assert_light_targets(hass, freezer, entity_moved, second, first)

    # Ambiguous old slots are retired, so later path changes keep hid_2
    second.metadata.location = "HID: /dev/hidraw14"
    await _assert_light_targets(hass, freezer, entity_moved, second, first)
    assert _light_unique_ids(entity_registry, mock_config_entry) == {
        _key(mock_config_entry, "none", f"hid_{index}") for index in range(3)
    }

    # If the peer later returns at a new path, later reboots keep hid_2 and hid_3
    first.id = 1
    first.metadata.location = "HID: /dev/hidraw41"
    mock_openrgb_client.devices = [second, first]
    await _poll(hass, mock_config_entry, freezer)

    entity_returned = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_3")
    )
    assert entity_returned is not None

    second.metadata.location = "HID: /dev/hidraw50"
    first.metadata.location = "HID: /dev/hidraw51"
    await _poll(hass, mock_config_entry, freezer)

    await _assert_light_targets(hass, freezer, entity_moved, second, first)
    await _assert_light_targets(hass, freezer, entity_returned, first, second)
    assert _light_unique_ids(entity_registry, mock_config_entry) == {
        _key(mock_config_entry, "none", f"hid_{index}") for index in range(4)
    }


async def test_remove_disconnected_device_retires_slot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    fail_slot_saves: Callable[[int], None],
) -> None:
    """Test removing a disconnected device retires its slot without recycling its ID."""
    first = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    first.id = 0
    second = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    second.id = 1
    mock_openrgb_client.devices = [first, second]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    key_0 = _key(mock_config_entry, "none", "hid_0")
    key_1 = _key(mock_config_entry, "none", "hid_1")
    entity_0 = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, key_0)
    entity_1 = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, key_1)
    assert entity_0 is not None
    assert entity_1 is not None
    entity_registry.async_update_entity(entity_0, new_entity_id="light.retired_panel")

    second.id = 0
    mock_openrgb_client.devices = [second]
    await _poll(hass, mock_config_entry, freezer)

    device_0 = device_registry.async_get_device_by_identifier(
        (DOMAIN, key_0), mock_config_entry.entry_id
    )
    assert device_0 is not None

    fail_slot_saves(1)
    assert not await async_remove_config_entry_device(hass, mock_config_entry, device_0)
    assert await async_remove_config_entry_device(hass, mock_config_entry, device_0)
    device_registry.async_remove_device(device_0.id)

    # The survivor keeps hid_1 when its path changes and across reloads
    second.metadata.location = "HID: /dev/hidraw31"
    await _poll(hass, mock_config_entry, freezer)
    await _reload(hass, mock_config_entry, freezer)

    second.metadata.location = "HID: /dev/hidraw40"
    await _assert_light_targets(hass, freezer, entity_1, second, first)
    assert _light_unique_ids(entity_registry, mock_config_entry) == {key_1}

    # Replacement hardware gets a fresh slot instead of resurrecting deleted hid_0
    replacement = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    replacement.id = 1
    mock_openrgb_client.devices = [second, replacement]
    await _poll(hass, mock_config_entry, freezer)

    key_2 = _key(mock_config_entry, "none", "hid_2")
    assert _light_unique_ids(entity_registry, mock_config_entry) == {key_1, key_2}
    entity_2 = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, key_2)
    assert entity_2 is not None
    assert entity_2 != "light.retired_panel"
    await _assert_light_targets(hass, freezer, entity_2, replacement, second)


async def test_composite_channel_compatibility_beats_lower_slot_index(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a moved composite channel matches its saved ordinal over a lower slot."""
    first_x = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    first_x.id = 0
    first_x.name = "X"
    first_left = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    first_left.id = 1
    first_left.name = "Left"
    second_right = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    second_right.id = 2
    second_right.name = "Right"
    second_x = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    second_x.id = 3
    second_x.name = "X"
    mock_openrgb_client.devices = [first_x, first_left, second_right, second_x]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entities = [
        entity_registry.async_get_entity_id(
            Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", f"hid_{index}")
        )
        for index in range(4)
    ]
    assert all(entity_id is not None for entity_id in entities)
    entity_0, entity_1, entity_2, entity_3 = entities
    assert entity_0 is not None
    assert entity_1 is not None
    assert entity_2 is not None
    assert entity_3 is not None

    second_right.id = 0
    second_right.metadata.location = "HID: /dev/hidraw31"
    second_x.id = 1
    second_x.metadata.location = "HID: /dev/hidraw31"
    mock_openrgb_client.devices = [second_right, second_x]
    await _poll(hass, mock_config_entry, freezer)

    state_0 = hass.states.get(entity_0)
    state_1 = hass.states.get(entity_1)
    assert state_0 and state_0.state == STATE_UNAVAILABLE
    assert state_1 and state_1.state == STATE_UNAVAILABLE
    await _assert_light_targets(
        hass, freezer, entity_2, second_right, first_x, first_left, second_x
    )
    await _assert_light_targets(
        hass, freezer, entity_3, second_x, first_x, first_left, second_right
    )


async def test_device_key_preserves_duplicate_raw_locations_across_refreshes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test two identical serial-less controllers sharing the same raw location."""
    first = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    first.id = 0
    second = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    second.id = 1
    mock_openrgb_client.devices = [first, second]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_0 = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_0")
    )
    entity_1 = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_1")
    )
    assert entity_0 is not None
    assert entity_1 is not None

    # Subsequent refreshes and reloads must keep both lights distinct and available
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state_0 = hass.states.get(entity_0)
    state_1 = hass.states.get(entity_1)
    assert state_0 and state_0.state == STATE_ON
    assert state_1 and state_1.state == STATE_ON

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_0,
            LightServiceArgument.RGB_COLOR: (0, 0, 255),
        },
        blocking=True,
    )
    assert first.set_color.called
    assert not second.set_color.called


async def test_v3_singleton_keeps_slot_when_second_channel_appears_at_same_path(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a v3 singleton keeps hid_0 when a second same-name channel joins its path."""
    first = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    first.id = 0
    mock_openrgb_client.devices = [first]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_0 = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_0")
    )
    assert entity_0 is not None

    second = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    second.id = 1
    mock_openrgb_client.devices = [first, second]
    await _poll(hass, mock_config_entry, freezer)

    entity_1 = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_1")
    )
    assert entity_1 is not None
    await _assert_light_targets(hass, freezer, entity_0, first, second)
    await _assert_light_targets(hass, freezer, entity_1, second, first)


async def test_migrate_v2_to_v3_serial_less_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test migrating a v2 entry with unambiguous serial-less devices."""
    device = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw21")
    mock_openrgb_client.devices = [device]

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=2)

    legacy_hid = _key(mock_config_entry, "none", "HID: /dev/hidraw14")
    legacy_i2c = _key(mock_config_entry, "none", "I2C: PIIX4, address 0x70")

    entity_hid = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_hid, config_entry=mock_config_entry
    )
    entity_i2c = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_i2c, config_entry=mock_config_entry
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_hid)},
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_i2c)},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    stable_hid = _key(mock_config_entry, "none", "hid_0")
    stable_i2c = _key(mock_config_entry, "none", "i2c_0, address 0x70")

    migrated_hid = entity_registry.async_get(entity_hid.entity_id)
    migrated_i2c = entity_registry.async_get(entity_i2c.entity_id)
    assert migrated_hid and migrated_hid.unique_id == stable_hid
    assert migrated_i2c and migrated_i2c.unique_id == stable_i2c

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, stable_hid), mock_config_entry.entry_id
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, stable_i2c), mock_config_entry.entry_id
    )
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, legacy_hid), mock_config_entry.entry_id
    )
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, legacy_i2c), mock_config_entry.entry_id
    )
    assert mock_config_entry.version == 3


@pytest.mark.usefixtures("mock_openrgb_client")
async def test_migrate_v2_to_v3_skips_ambiguous_serial_less_group(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that ambiguous multi-key serial-less groups are left untouched."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=2)

    legacy_first = _key(mock_config_entry, "none", "HID: /dev/hidraw14")
    legacy_second = _key(mock_config_entry, "none", "HID: /dev/hidraw15")

    entity_first = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_first, config_entry=mock_config_entry
    )
    entity_second = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_second, config_entry=mock_config_entry
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_first)},
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_second)},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    untouched_first = entity_registry.async_get(entity_first.entity_id)
    untouched_second = entity_registry.async_get(entity_second.entity_id)
    assert untouched_first and untouched_first.unique_id == legacy_first
    assert untouched_second and untouched_second.unique_id == legacy_second

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, legacy_first), mock_config_entry.entry_id
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, legacy_second), mock_config_entry.entry_id
    )
    assert mock_config_entry.version == 3


async def test_migrate_v2_to_v3_preserves_singleton_path_on_multi_device_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a migrated singleton keeps hid_0 when a second device appears first."""
    device_a = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    device_a.id = 1
    device_b = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    device_b.id = 0
    # Setup discovers device_b before device_a
    mock_openrgb_client.devices = [device_b, device_a]

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=2)

    legacy_a = _key(mock_config_entry, "none", "HID: /dev/hidraw14")
    migrated_entity = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_a, config_entry=mock_config_entry
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # The migrated entity (hid_0) must still control device_a, not device_b
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: migrated_entity.entity_id,
            LightServiceArgument.RGB_COLOR: (255, 255, 0),
        },
        blocking=True,
    )
    assert device_a.set_color.called
    assert not device_b.set_color.called

    entity_b = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_1")
    )
    assert entity_b is not None


@pytest.mark.usefixtures("mock_openrgb_client")
async def test_remove_entry_cleans_up_slot_store(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Test that removing the config entry deletes the persisted slot store."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    storage_key = f"{DOMAIN}.{mock_config_entry.entry_id}"
    assert storage_key in hass_storage

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert storage_key not in hass_storage


async def test_slot_save_retries_after_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    fail_slot_saves: Callable[[int], None],
) -> None:
    """Test that unsaved slot assignments are not exposed before they persist."""
    storage_key = f"{DOMAIN}.{mock_config_entry.entry_id}"
    device_a = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    device_a.id = 0
    device_a.name = "Model A"
    device_b = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    device_b.id = 1
    device_b.name = "Model B"
    mock_openrgb_client.devices = [device_a, device_b]

    fail_slot_saves(1)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert storage_key not in hass_storage
    assert not _light_unique_ids(entity_registry, mock_config_entry)

    device_a.metadata.location = "HID: /dev/hidraw31"
    device_b.metadata.location = "HID: /dev/hidraw32"
    mock_openrgb_client.devices = [device_b, device_a]
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert storage_key in hass_storage
    key_0 = _key(mock_config_entry, "none", "hid_0")
    key_1 = _key(mock_config_entry, "none", "hid_1")
    assert _light_unique_ids(entity_registry, mock_config_entry) == {key_0, key_1}

    entity_0 = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, key_0)
    assert entity_0 is not None
    device_a.set_color.reset_mock()
    device_b.set_color.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_0,
            LightServiceArgument.RGB_COLOR: (255, 0, 0),
        },
        blocking=True,
    )
    assert device_b.set_color.called
    assert not device_a.set_color.called


@pytest.mark.usefixtures("mock_openrgb_client")
async def test_migrate_v2_to_v3_retries_on_slot_save_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a transient slot-save failure puts migration in SETUP_RETRY."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=2)

    legacy_key = _key(mock_config_entry, "none", "HID: /dev/hidraw14")
    legacy_entity = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_key, config_entry=mock_config_entry
    )

    with patch.object(Store, "async_save", side_effect=WriteError("disk full")):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.version == 2
    untouched = entity_registry.async_get(legacy_entity.entity_id)
    assert untouched and untouched.unique_id == legacy_key


@pytest.mark.parametrize(
    ("name_a", "name_b"),
    [("Model A", "Model B"), ("Model 2", "Model")],
)
async def test_device_key_matches_reused_slots_by_device_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    name_a: str,
    name_b: str,
) -> None:
    """Test serial-less devices with distinct names keep their slots on path change.

    Two models that share type, vendor, description and bus but report different
    controller names must not swap slots when both paths change in reversed order.
    """
    model_a = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    model_a.id = 0
    model_a.name = name_a
    model_b = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    model_b.id = 1
    model_b.name = name_b
    mock_openrgb_client.devices = [model_a, model_b]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_a = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_0")
    )
    entity_b = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_1")
    )
    assert entity_a is not None
    assert entity_b is not None

    # Simulate reboot: both paths change and discovery order reverses
    model_a.metadata.location = "HID: /dev/hidraw31"
    model_b.metadata.location = "HID: /dev/hidraw32"
    mock_openrgb_client.devices = [model_b, model_a]

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(SCAN_INTERVAL * 3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_a,
            LightServiceArgument.RGB_COLOR: (255, 0, 0),
        },
        blocking=True,
    )
    assert model_a.set_color.called
    assert not model_b.set_color.called

    # Disconnecting model_a while model_b changes path must not move model_b onto hid_0
    model_a.set_color.reset_mock()
    model_b.set_color.reset_mock()
    model_b.metadata.location = "HID: /dev/hidraw40"
    mock_openrgb_client.devices = [model_b]

    freezer.tick(SCAN_INTERVAL * 3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state_a = hass.states.get(entity_a)
    state_b = hass.states.get(entity_b)
    assert state_a and state_a.state == STATE_UNAVAILABLE
    assert state_b and state_b.state == STATE_ON

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_b,
            LightServiceArgument.RGB_COLOR: (0, 255, 0),
        },
        blocking=True,
    )
    assert model_b.set_color.called
    assert not model_a.set_color.called


async def test_migrate_v2_to_v3_preserves_suffixed_dram_names(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test migrating two DRAM sticks whose registry names carry numeric suffixes."""
    stick_1 = _device_at(mock_openrgb_device, "", "I2C: PIIX4, address 0x71")
    stick_1.id = 0
    stick_1.name = "ENE DRAM"
    stick_2 = _device_at(mock_openrgb_device, "", "I2C: i2c-3, address 0x72")
    stick_2.id = 1
    stick_2.name = "ENE DRAM"
    mock_openrgb_client.devices = [stick_1, stick_2]

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=2)

    legacy_1 = _key(mock_config_entry, "none", "I2C: PIIX4, address 0x71")
    legacy_2 = _key(mock_config_entry, "none", "I2C: PIIX4, address 0x72")
    entity_1 = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_1, config_entry=mock_config_entry
    )
    entity_2 = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_2, config_entry=mock_config_entry
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_1)},
        name="ENE DRAM 1",
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_2)},
        name="ENE DRAM 2",
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    expected_1 = _key(mock_config_entry, "none", "i2c_0, address 0x71")
    expected_2 = _key(mock_config_entry, "none", "i2c_0, address 0x72")
    assert _light_unique_ids(entity_registry, mock_config_entry) == {
        expected_1,
        expected_2,
    }
    state_1 = hass.states.get(entity_1.entity_id)
    state_2 = hass.states.get(entity_2.entity_id)
    assert state_1 and state_1.state == STATE_ON
    assert state_2 and state_2.state == STATE_ON


async def test_migrated_suffix_slot_prefers_exact_device_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a migrated suffixed slot stays with its exact controller name."""
    model = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw31")
    model.name = "Model"
    model_2 = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw32")
    model_2.id = 1
    model_2.name = "Model 2"
    mock_openrgb_client.devices = [model, model_2]

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=2)

    legacy_key = _key(mock_config_entry, "none", "HID: /dev/hidraw14")
    entity = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_key, config_entry=mock_config_entry
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_key)},
        name="Model 2",
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    migrated_key = _key(mock_config_entry, "none", "hid_0")
    migrated_entity = entity_registry.async_get(entity.entity_id)
    assert migrated_entity and migrated_entity.unique_id == migrated_key

    model.set_color.reset_mock()
    model_2.set_color.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            LightServiceArgument.RGB_COLOR: (255, 0, 0),
        },
        blocking=True,
    )

    assert model_2.set_color.called
    assert not model.set_color.called


async def test_migrated_suffix_conflict_stays_unbound(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a conflicting migrated slot stays unbound while both controllers work."""
    model = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    model.name = "Model"
    model_2 = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw31")
    model_2.id = 1
    model_2.name = "Model 2"
    mock_openrgb_client.devices = [model, model_2]

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=2)

    legacy_key = _key(mock_config_entry, "none", "HID: /dev/hidraw14")
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_key)},
        name="Model 2",
    )
    entity = entity_registry.async_get_or_create(
        Platform.LIGHT,
        DOMAIN,
        legacy_key,
        config_entry=mock_config_entry,
        device_id=legacy_device.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Both controllers stay usable under new lights; the migrated light stays unbound
    assert hass.states.get(entity.entity_id) is None
    entity_model = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_1")
    )
    entity_model_2 = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_2")
    )
    assert entity_model is not None
    assert entity_model_2 is not None
    await _assert_light_targets(hass, freezer, entity_model, model, model_2)
    await _assert_light_targets(hass, freezer, entity_model_2, model_2, model)

    # The literal name cannot claim the migrated light once the other controller leaves
    model_2.id = 0
    mock_openrgb_client.devices = [model_2]
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(entity.entity_id) is None
    await _assert_light_targets(hass, freezer, entity_model_2, model_2, model)

    # The unbound migrated device can still be removed
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, _key(mock_config_entry, "none", "hid_0")), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert await async_remove_config_entry_device(hass, mock_config_entry, device_entry)


@pytest.mark.parametrize("registry_name", ["Model", "Model 1"])
async def test_migrated_duplicate_path_keeps_v2_selected_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    registry_name: str,
) -> None:
    """Test a migrated duplicate key keeps the channel v2 selected.

    V2 kept the last of the controllers sharing a legacy key. The selection must
    survive OpenRGB renumbering its device IDs and must not move to an
    identical controller at another path.
    """
    first = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    first.id = 0
    first.name = "Model"
    last = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw14")
    last.id = 1
    last.name = "Model"
    peer = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    peer.id = 2
    peer.name = "Model"
    peer_2 = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw15")
    peer_2.id = 3
    peer_2.name = "Model"
    mock_openrgb_client.devices = [first, last, peer, peer_2]

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=2)

    legacy_key = _key(mock_config_entry, "none", "HID: /dev/hidraw14")
    entity = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_key, config_entry=mock_config_entry
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_key)},
        name=registry_name,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    others = (first, peer, peer_2)
    await _assert_light_targets(hass, freezer, entity.entity_id, last, *others)
    entity_peer_2 = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_3")
    )
    assert entity_peer_2 is not None
    await _assert_light_targets(hass, freezer, entity_peer_2, peer_2, first, last, peer)

    # An unrelated controller listed first shifts every OpenRGB device ID
    unrelated = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw40")
    unrelated.metadata.description = "Other Device"
    unrelated.id = 0
    peer.id = 1
    peer_2.id = 2
    first.id = 3
    last.id = 4
    mock_openrgb_client.devices = [unrelated, peer, peer_2, first, last]
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await _assert_light_targets(hass, freezer, entity.entity_id, last, *others)

    # The pair reconnecting at a new path keeps the saved channel
    first.metadata.location = "HID: /dev/hidraw31"
    last.metadata.location = "HID: /dev/hidraw31"
    await _assert_light_targets(hass, freezer, entity.entity_id, last, *others)

    # The peer at the other path keeps its own light when the original pair leaves
    peer.id = 0
    peer_2.id = 1
    mock_openrgb_client.devices = [peer, peer_2]
    await _assert_light_targets(hass, freezer, entity_peer_2, peer_2, peer)
    state = hass.states.get(entity.entity_id)
    assert state and state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("registry_name", ["Model", "Model 1"])
async def test_migrated_duplicate_changed_path_keeps_v2_selected_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    registry_name: str,
) -> None:
    """Test a migrated composite controller keeps v2's last channel on a new path."""
    first = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw31")
    first.id = 0
    first.name = "Model"
    last = _device_at(mock_openrgb_device, "", "HID: /dev/hidraw31")
    last.id = 1
    last.name = "Model"
    mock_openrgb_client.devices = [first, last]

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=2)

    legacy_key = _key(mock_config_entry, "none", "HID: /dev/hidraw14")
    entity = entity_registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, legacy_key, config_entry=mock_config_entry
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, legacy_key)},
        name=registry_name,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await _assert_light_targets(hass, freezer, entity.entity_id, last, first)
    entity_first = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, _key(mock_config_entry, "none", "hid_1")
    )
    assert entity_first is not None
    await _assert_light_targets(hass, freezer, entity_first, first, last)


async def test_serialized_device_keeps_key_when_name_changes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a serialized device keeps its index-0 key if its name changes."""
    device = _device_at(mock_openrgb_device, "IO2105F28204577", "HID: /dev/hidraw14")
    device.name = "Razer Mouse"
    mock_openrgb_client.devices = [device]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    expected = {_key(mock_config_entry, "IO2105F28204577", "hid_0")}
    assert _light_unique_ids(entity_registry, mock_config_entry) == expected
    entity_id = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, next(iter(expected))
    )
    assert entity_id is not None

    # Controller name changes across a refresh and reload
    device.name = "Razer Mouse (Wireless)"
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == expected
    state = hass.states.get(entity_id)
    assert state and state.state == STATE_ON


async def test_repeated_serialized_devices_keep_index_zero(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openrgb_client: MagicMock,
    mock_openrgb_device: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test repeated serialized identities keep v2's single index-0 key."""
    first = _device_at(mock_openrgb_device, "IO2105F28204577", "HID: /dev/hidraw14")
    first.id = 0
    second = _device_at(mock_openrgb_device, "IO2105F28204577", "HID: /dev/hidraw15")
    second.id = 1
    mock_openrgb_client.devices = [first, second]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _light_unique_ids(entity_registry, mock_config_entry) == {
        _key(mock_config_entry, "IO2105F28204577", "hid_0")
    }
