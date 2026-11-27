"""Tests for the Anova BLE integration."""

import time

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import (
    generate_advertisement_data,
    generate_ble_device,
    inject_bluetooth_service_info,
)

from homeassistant.components.anova_ble.client import SERVICE_UUID
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.core import HomeAssistant


def make_service_info(
    name: str,
    address: str,
    service_uuids: list[str] | None = None,
) -> BluetoothServiceInfoBleak:
    """Return Bluetooth discovery info for a device."""
    service_uuids = service_uuids or []
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        rssi=-60,
        manufacturer_data={},
        service_uuids=service_uuids,
        service_data={},
        source="local",
        device=generate_ble_device(address=address, name=name),
        advertisement=generate_advertisement_data(
            local_name=name, service_uuids=service_uuids
        ),
        time=time.monotonic(),
        connectable=True,
        tx_power=-127,
    )


ANOVA_DISCOVERY_INFO = make_service_info("Anova", "AA:BB:CC:DD:EE:FF")

UNNAMED_ANOVA_DISCOVERY_INFO = make_service_info(
    "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:01", service_uuids=[SERVICE_UUID]
)

NOT_ANOVA_DISCOVERY_INFO = make_service_info("Other", "AA:BB:CC:DD:EE:02")


async def setup_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the Anova BLE integration."""
    entry.add_to_hass(hass)
    inject_bluetooth_service_info(
        hass, make_service_info(ANOVA_DISCOVERY_INFO.name, ANOVA_DISCOVERY_INFO.address)
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
