"""The bluetooth integration utilities."""

from collections.abc import Mapping
import logging
from typing import Any

from bluetooth_adapters import (
    ADAPTER_ADDRESS,
    ADAPTER_MANUFACTURER,
    ADAPTER_PRODUCT,
    AdapterDetails,
    BluetoothAdapters,
    adapter_unique_name,
)
from bluetooth_data_tools import monotonic_time_coarse
from habluetooth import BluetoothScanningMode, get_manager
from home_assistant_bluetooth import BluetoothServiceInfoBleak

from homeassistant.const import CONF_MODE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .const import CONF_PASSIVE, DEFAULT_MODE
from .storage import BluetoothStorage

_LOGGER = logging.getLogger(__name__)


def resolve_scanning_mode(options: Mapping[str, Any]) -> BluetoothScanningMode:
    """Resolve CONF_MODE, falling back to legacy CONF_PASSIVE or DEFAULT_MODE."""
    if (mode_value := options.get(CONF_MODE)) is not None:
        try:
            return BluetoothScanningMode(mode_value)
        except TypeError, ValueError:
            _LOGGER.warning("Unknown bluetooth scanning mode %r", mode_value)
            return BluetoothScanningMode(DEFAULT_MODE)
    if (legacy_passive := options.get(CONF_PASSIVE)) is True:
        return BluetoothScanningMode.PASSIVE
    if legacy_passive is False:
        return BluetoothScanningMode.ACTIVE
    return BluetoothScanningMode(DEFAULT_MODE)


class InvalidConfigEntryID(HomeAssistantError):
    """Invalid config entry id."""


class InvalidSource(HomeAssistantError):
    """Invalid source."""


@callback
def async_load_history_from_system(
    adapters: BluetoothAdapters, storage: BluetoothStorage
) -> tuple[dict[str, BluetoothServiceInfoBleak], dict[str, BluetoothServiceInfoBleak]]:
    """Load the device and advertisement_data history.

    Only loads if available on the current system.
    """
    now_monotonic = monotonic_time_coarse()
    connectable_loaded_history: dict[str, BluetoothServiceInfoBleak] = {}
    all_loaded_history: dict[str, BluetoothServiceInfoBleak] = {}
    adapter_to_source_address = {
        adapter: details[ADAPTER_ADDRESS]
        for adapter, details in adapters.adapters.items()
    }

    # Restore local adapters
    for address, history in adapters.history.items():
        if (
            not (existing_all := connectable_loaded_history.get(address))
            or history.advertisement_data.rssi > existing_all.rssi
        ):
            connectable_loaded_history[address] = all_loaded_history[address] = (
                BluetoothServiceInfoBleak.from_device_and_advertisement_data(
                    history.device,
                    history.advertisement_data,
                    # history.source is really the adapter name
                    # for historical compatibility since BlueZ
                    # does not know the MAC address of the adapter
                    # so we need to convert it to the source address (MAC)
                    adapter_to_source_address.get(history.source, history.source),
                    now_monotonic,
                    True,
                )
            )

    # Restore remote adapters
    for scanner in storage.scanners():
        if not (adv_history := storage.async_get_advertisement_history(scanner)):
            continue

        connectable = adv_history.connectable
        discovered_device_timestamps = adv_history.discovered_device_timestamps
        for (
            address,
            (device, advertisement_data),
        ) in adv_history.discovered_device_advertisement_datas.items():
            service_info = BluetoothServiceInfoBleak.from_device_and_advertisement_data(
                device,
                advertisement_data,
                scanner,
                discovered_device_timestamps[address],
                connectable,
            )
            if (
                not (existing_all := all_loaded_history.get(address))
                or service_info.rssi > existing_all.rssi
            ):
                all_loaded_history[address] = service_info
            if connectable and (
                not (existing_connectable := connectable_loaded_history.get(address))
                or service_info.rssi > existing_connectable.rssi
            ):
                connectable_loaded_history[address] = service_info

    return all_loaded_history, connectable_loaded_history


@callback
def adapter_title(adapter: str, details: AdapterDetails) -> str:
    """Return the adapter title."""
    unique_name = adapter_unique_name(adapter, details[ADAPTER_ADDRESS])
    model = details.get(ADAPTER_PRODUCT, "Unknown")
    manufacturer = details[ADAPTER_MANUFACTURER] or "Unknown"
    return f"{manufacturer} {model} ({unique_name})"


@callback
def async_resolve_source_device_id(
    hass: HomeAssistant, device_id: str, source_config_entry_id: str | None
) -> str | None:
    """Return the id of a scanner's source device.

    A stored source device id can predate a device split, then the device of the
    config entry that provides the scanner is returned.
    """
    if not (
        split_devices := dr.async_get(hass).async_get_devices_for_composite_device_id(
            device_id
        )
    ):
        return device_id
    return next(
        (
            split_device.id
            for split_device in split_devices
            if split_device.config_entry_id == source_config_entry_id
        ),
        None,
    )


def config_entry_id_to_source(hass: HomeAssistant, config_entry_id: str) -> str:
    """Convert a config entry id to a source."""
    if not (entry := hass.config_entries.async_get_entry(config_entry_id)):
        raise InvalidConfigEntryID(f"Config entry {config_entry_id} not found")
    source = entry.unique_id
    assert source is not None
    if not get_manager().async_scanner_by_source(source):
        raise InvalidSource(f"Source {source} not found")
    return source
