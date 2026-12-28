"""Test the Flic sensors."""

from datetime import timedelta
import math
import time
from unittest.mock import MagicMock

from pyflic_ble import DeviceType
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.components.bluetooth import (
    generate_advertisement_data,
    inject_advertisement_with_time_and_source_connectable,
    inject_bluetooth_service_info_bleak,
    patch_all_discovered_devices,
    patch_bluetooth_time,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.bluetooth import (
    FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS,
)
from homeassistant.components.bluetooth.const import UNAVAILABLE_TRACK_SECONDS
from homeassistant.components.flic_button.sensor import (
    SIGNAL_STRENGTH_COOLDOWN,
    _estimate_battery_percentage,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import FLIC2_ADDRESS, create_flic2_service_info, setup_integration

BATTERY_ENTITY_ID = "sensor.flic_2_b12345_battery"
VOLTAGE_ENTITY_ID = "sensor.flic_2_b12345_battery_voltage"
SIGNAL_ENTITY_ID = "sensor.flic_2_b12345_signal_strength"


@pytest.fixture
def platforms() -> list[Platform]:
    """Set up only sensors."""
    return [Platform.SENSOR]


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "mock_flic_client",
    "mock_no_ble_device_from_address",
    "mock_bluetooth_register_callback",
)
@pytest.mark.parametrize("device_type", list(DeviceType))
async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Expose voltage for all models and percentage only for Flic 2."""
    await setup_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures(
    "mock_no_ble_device_from_address", "mock_bluetooth_register_callback"
)
async def test_voltage_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_flic_client: MagicMock,
) -> None:
    """Only enable the percentage sensor by default."""
    await setup_integration(hass, mock_config_entry)
    entry = entity_registry.async_get(VOLTAGE_ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == f"{FLIC2_ADDRESS}-battery_voltage"
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(VOLTAGE_ENTITY_ID) is None
    assert hass.states.get(BATTERY_ENTITY_ID) is not None
    mock_flic_client.get_battery_voltage.assert_not_called()
    mock_flic_client.get_battery_level.assert_not_called()


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "mock_no_ble_device_from_address",
    "mock_bluetooth_register_callback",
)
async def test_state_updates_and_availability(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_flic_client: MagicMock,
) -> None:
    """Follow the connection state and refresh the measurements on reconnect."""
    await setup_integration(hass, mock_config_entry)
    state_callbacks = [
        call.args[0] for call in mock_flic_client.register_state_callback.call_args_list
    ]

    mock_flic_client.state.connected = False
    for state_callback in state_callbacks:
        state_callback(mock_flic_client.state)
    await hass.async_block_till_done()
    assert hass.states.get(BATTERY_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get(VOLTAGE_ENTITY_ID).state == STATE_UNAVAILABLE

    mock_flic_client.state.connected = True
    mock_flic_client.state.battery_voltage = 2.9
    for state_callback in state_callbacks:
        state_callback(mock_flic_client.state)
    await hass.async_block_till_done()
    assert hass.states.get(BATTERY_ENTITY_ID).state == "42"
    assert hass.states.get(VOLTAGE_ENTITY_ID).state == "2.9"
    mock_flic_client.get_battery_voltage.assert_not_called()


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "mock_no_ble_device_from_address",
    "mock_bluetooth_register_callback",
)
@pytest.mark.parametrize("voltage", [None, math.nan, math.inf])
async def test_unknown_battery_voltage(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_flic_client: MagicMock,
    voltage: float | None,
) -> None:
    """Do not invent a measurement when a connected button has no valid reading."""
    mock_flic_client.state.battery_voltage = voltage
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(BATTERY_ENTITY_ID).state == STATE_UNKNOWN
    assert hass.states.get(VOLTAGE_ENTITY_ID).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("voltage", "expected"),
    [
        (2.0, 0),
        (2.1, 0),
        (2.27, 3),
        (2.44, 6),
        (2.59, 12),
        (2.74, 18),
        (2.82, 30),
        (2.9, 42),
        (2.95, 71),
        (3.0, 100),
        (3.2, 100),
        (None, None),
    ],
)
def test_manufacturer_battery_curve(
    voltage: float | None, expected: int | None
) -> None:
    """Match the SDK's curve boundaries, interpolation and limits."""
    assert _estimate_battery_percentage(voltage) == expected


def _inject_advertisement(
    hass: HomeAssistant, rssi: int, source: str, *, connectable: bool = True
) -> None:
    """Inject an advertisement of the Flic 2 in which only the RSSI changes."""
    service_info = create_flic2_service_info()
    inject_advertisement_with_time_and_source_connectable(
        hass,
        service_info.device,
        generate_advertisement_data(
            local_name=service_info.name,
            service_uuids=service_info.service_uuids,
            rssi=rssi,
        ),
        time.monotonic(),
        source,
        connectable,
    )


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "mock_no_ble_device_from_address"
)
@pytest.mark.parametrize(
    ("source", "connectable", "expected"),
    [
        pytest.param("local", True, "-80", id="preferred_source"),
        pytest.param("proxy", True, "-60", id="other_source"),
        pytest.param("local", False, "-60", id="not_connectable"),
    ],
)
async def test_signal_strength_updates(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_flic_client: MagicMock,
    source: str,
    connectable: bool,
    expected: str,
) -> None:
    """Follow the RSSI of the preferred connectable source only."""
    inject_bluetooth_service_info_bleak(hass, create_flic2_service_info())
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(SIGNAL_ENTITY_ID).state == "-60"

    _inject_advertisement(hass, -80, source, connectable=connectable)
    assert hass.states.get(SIGNAL_ENTITY_ID).state == expected


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "mock_no_ble_device_from_address"
)
async def test_signal_strength_availability(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_flic_client: MagicMock,
) -> None:
    """Only be unavailable while the button is neither connected nor advertising."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(SIGNAL_ENTITY_ID).state == STATE_UNKNOWN

    mock_flic_client.state.connected = False
    for call in mock_flic_client.register_state_callback.call_args_list:
        call.args[0](mock_flic_client.state)
    assert hass.states.get(SIGNAL_ENTITY_ID).state == STATE_UNAVAILABLE

    start = time.monotonic()
    _inject_advertisement(hass, -70, "local")
    assert hass.states.get(SIGNAL_ENTITY_ID).state == "-70"

    # An unchanged RSSI does not write the state again
    last_reported = hass.states.get(SIGNAL_ENTITY_ID).last_reported
    _inject_advertisement(hass, -70, "local")
    assert hass.states.get(SIGNAL_ENTITY_ID).last_reported == last_reported

    with (
        patch_bluetooth_time(start + FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1),
        patch_all_discovered_devices([]),
    ):
        async_fire_time_changed(
            hass, dt_util.utcnow() + timedelta(seconds=UNAVAILABLE_TRACK_SECONDS)
        )
        await hass.async_block_till_done()
    assert hass.states.get(SIGNAL_ENTITY_ID).state == STATE_UNAVAILABLE

    # The same RSSI makes the sensor available again
    _inject_advertisement(hass, -70, "local")
    assert hass.states.get(SIGNAL_ENTITY_ID).state == "-70"


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "mock_flic_client",
    "mock_no_ble_device_from_address",
)
async def test_signal_strength_is_debounced(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_flic_client: MagicMock,
) -> None:
    """Do not write every advertisement of a button that wakes up."""
    # The first discovery adds its key to the entry, which reloads the entry
    inject_bluetooth_service_info_bleak(hass, create_flic2_service_info())
    await setup_integration(hass, mock_config_entry)
    await hass.async_block_till_done()
    assert hass.states.get(SIGNAL_ENTITY_ID).state == "-60"

    _inject_advertisement(hass, -70, "local")
    assert hass.states.get(SIGNAL_ENTITY_ID).state == "-70"

    _inject_advertisement(hass, -75, "local")
    _inject_advertisement(hass, -72, "local")
    assert hass.states.get(SIGNAL_ENTITY_ID).state == "-70"

    # A connection state update does not write the pending value early
    for call in mock_flic_client.register_state_callback.call_args_list:
        call.args[0](mock_flic_client.state)
    assert hass.states.get(SIGNAL_ENTITY_ID).state == "-70"

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=SIGNAL_STRENGTH_COOLDOWN)
    )
    await hass.async_block_till_done()
    assert hass.states.get(SIGNAL_ENTITY_ID).state == "-72"
