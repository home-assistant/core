"""The bluetooth integration apis.

These APIs are the only documented way to interact with the bluetooth integration.
"""

import asyncio
from asyncio import Future
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from typing import TYPE_CHECKING, cast

from bleak import BleakScanner
from habluetooth import (
    BaseHaScanner,
    BluetoothReachabilityIntent,
    BluetoothScannerDevice,
    BluetoothScanningMode,
    HaBleakScannerWrapper,
    get_manager,
)
from home_assistant_bluetooth import BluetoothServiceInfoBleak

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback as hass_callback
from homeassistant.helpers.singleton import singleton

from .const import CONF_SOURCE_CONFIG_ENTRY_ID, DATA_MANAGER, DOMAIN
from .manager import HomeAssistantBluetoothManager
from .match import BluetoothCallbackMatcher
from .models import (
    BluetoothCallback,
    BluetoothCallbackReplay,
    BluetoothChange,
    ProcessAdvertisementCallback,
)

if TYPE_CHECKING:
    from bleak.backends.device import BLEDevice


@singleton(DATA_MANAGER)
def _get_manager(hass: HomeAssistant) -> HomeAssistantBluetoothManager:
    """Get the bluetooth manager."""
    return cast(HomeAssistantBluetoothManager, get_manager())


@hass_callback
def async_get_scanner(hass: HomeAssistant) -> BleakScanner:
    """Return a HaBleakScannerWrapper cast to BleakScanner.

    This is a wrapper around our BleakScanner singleton that allows
    multiple integrations to share the same BleakScanner.

    The wrapper is cast to BleakScanner for type compatibility with
    libraries expecting a BleakScanner instance.
    """
    return cast(BleakScanner, HaBleakScannerWrapper())


@hass_callback
def async_scanner_by_source(hass: HomeAssistant, source: str) -> BaseHaScanner | None:
    """Return a scanner for a given source.

    This method is only intended to be used by integrations that implement
    a bluetooth client and need to interact with a scanner directly.

    It is not intended to be used by integrations that need to interact
    with a device.
    """
    return _get_manager(hass).async_scanner_by_source(source)


@hass_callback
def async_scanner_count(hass: HomeAssistant, connectable: bool = True) -> int:
    """Return the number of scanners currently in use."""
    return _get_manager(hass).async_scanner_count(connectable)


@hass_callback
def async_current_scanners(hass: HomeAssistant) -> list[BaseHaScanner]:
    """Return the list of currently active scanners.

    This method returns a list of all active Bluetooth scanners registered
    with Home Assistant, including both connectable and non-connectable scanners.

    Args:
        hass: Home Assistant instance

    Returns:
        List of all active scanner instances
    """
    return _get_manager(hass).async_current_scanners()


@hass_callback
def async_discovered_service_info(
    hass: HomeAssistant, connectable: bool = True
) -> Iterable[BluetoothServiceInfoBleak]:
    """Return the discovered devices list."""
    return _get_manager(hass).async_discovered_service_info(connectable)


@hass_callback
def async_last_service_info(
    hass: HomeAssistant, address: str, connectable: bool = True
) -> BluetoothServiceInfoBleak | None:
    """Return the last service info for an address."""
    return _get_manager(hass).async_last_service_info(address, connectable)


@hass_callback
def async_ble_device_from_address(
    hass: HomeAssistant, address: str, connectable: bool = True
) -> BLEDevice | None:
    """Return BLEDevice for an address if its present."""
    return _get_manager(hass).async_ble_device_from_address(address, connectable)


@hass_callback
def async_address_reachability_diagnostics(
    hass: HomeAssistant, address: str, intent: BluetoothReachabilityIntent
) -> str:
    """Return a human readable explanation of why an address may be unreachable."""
    return _get_manager(hass).async_address_reachability_diagnostics(address, intent)


@hass_callback
def async_scanner_devices_by_address(
    hass: HomeAssistant, address: str, connectable: bool = True
) -> list[BluetoothScannerDevice]:
    """Return all discovered BluetoothScannerDevice for an address."""
    return _get_manager(hass).async_scanner_devices_by_address(address, connectable)


@hass_callback
def async_address_present(
    hass: HomeAssistant, address: str, connectable: bool = True
) -> bool:
    """Check if an address is present in the bluetooth device list."""
    return _get_manager(hass).async_address_present(address, connectable)


@hass_callback
def async_register_callback(
    hass: HomeAssistant,
    callback: BluetoothCallback,
    match_dict: BluetoothCallbackMatcher | None,
    mode: BluetoothScanningMode,
    *,
    scan_interval: float | None = None,
    scan_duration: float | None = None,
    replay: BluetoothCallbackReplay = BluetoothCallbackReplay.OLDEST_FIRST,
) -> Callable[[], None]:
    """Register to receive a callback on bluetooth change.

    When ``mode`` is not PASSIVE and ``match_dict["address"]`` is set,
    the address is registered with habluetooth's active-scan scheduler
    so AUTO-mode scanners flip ACTIVE on demand for that device.
    ``scan_interval`` / ``scan_duration`` default to habluetooth's
    DEFAULT_ACTIVE_SCAN_* (5 minutes / 10 seconds) when not provided;
    integrations that need a different cadence can pass explicit
    values. Without an address in the matcher the active-scan request
    is skipped; the callback itself still fires normally.

    ``replay`` controls which cached advertisements are replayed to the
    callback on registration; defaults to OLDEST_FIRST.

    Returns a callback that can be used to cancel the registration.
    """
    return _get_manager(hass).async_register_callback(
        callback, match_dict, mode, scan_interval, scan_duration, replay
    )


async def async_process_advertisements(
    hass: HomeAssistant,
    callback: ProcessAdvertisementCallback,
    match_dict: BluetoothCallbackMatcher,
    mode: BluetoothScanningMode,
    timeout: int,
) -> BluetoothServiceInfoBleak:
    """Process advertisements until callback returns true or timeout expires."""
    done: Future[BluetoothServiceInfoBleak] = hass.loop.create_future()

    @hass_callback
    def _async_discovered_device(
        service_info: BluetoothServiceInfoBleak, change: BluetoothChange
    ) -> None:
        if not done.done() and callback(service_info):
            done.set_result(service_info)

    manager = _get_manager(hass)

    with ExitStack() as stack:
        unload = manager.async_register_callback(
            _async_discovered_device, match_dict, mode
        )
        stack.callback(unload)

        if mode is BluetoothScanningMode.ACTIVE:
            task = hass.async_create_task(manager.async_request_active_scan(timeout))
            stack.callback(task.cancel)

        async with asyncio.timeout(timeout):
            return await done


@hass_callback
def async_track_unavailable(
    hass: HomeAssistant,
    callback: Callable[[BluetoothServiceInfoBleak], None],
    address: str,
    connectable: bool = True,
) -> Callable[[], None]:
    """Register to receive a callback when an address is unavailable.

    Returns a callback that can be used to cancel the registration.
    """
    return _get_manager(hass).async_track_unavailable(callback, address, connectable)


@hass_callback
def async_register_advertisement_callback(
    hass: HomeAssistant,
    callback: Callable[[BluetoothServiceInfoBleak], None],
    address: str,
) -> Callable[[], None]:
    """Register to receive every advertisement from an address.

    Fires even when the advertisement data is unchanged, unlike
    async_register_callback. Returns a callback to cancel the registration.
    """
    return _get_manager(hass).async_register_advertisement_callback(callback, address)


@hass_callback
def async_rediscover_address(hass: HomeAssistant, address: str) -> None:
    """Trigger discovery of devices which have already been seen."""
    _get_manager(hass).async_rediscover_address(address)


@hass_callback
def async_clear_address_from_match_history(hass: HomeAssistant, address: str) -> None:
    """Clear an address from the integration matcher history.

    This allows future advertisements from this address to trigger discovery
    even if the advertisement content has changed but the service data UUIDs
    remain the same.

    Unlike async_rediscover_address, this does not immediately re-trigger
    discovery with the current advertisement in history.
    """
    _get_manager(hass).async_clear_address_from_match_history(address)


@hass_callback
def async_clear_advertisement_history(hass: HomeAssistant, address: str) -> None:
    """Clear cached advertisement history for a device.

    Causes the next advertisement from this address to be treated as new
    data, bypassing the change-detection guard in the Bluetooth manager.
    Intended for devices that emit static advertisements as a wake-up
    signal, for example, devices that require an active GATT connection
    to read sensor data and whose advertisement payload never changes.
    """
    _get_manager(hass).async_clear_advertisement_history(address)


@hass_callback
def async_register_scanner(
    hass: HomeAssistant,
    scanner: BaseHaScanner,
    connection_slots: int | None = None,
    source_domain: str | None = None,
    source_model: str | None = None,
    source_config_entry_id: str | None = None,
    source_device_id: str | None = None,
) -> CALLBACK_TYPE:
    """Register a BleakScanner."""
    return _get_manager(hass).async_register_hass_scanner(
        scanner,
        connection_slots,
        source_domain,
        source_model,
        source_config_entry_id,
        source_device_id,
    )


@hass_callback
def async_remote_scanner_enabled(
    hass: HomeAssistant, source: str, source_config_entry_id: str
) -> bool:
    """Return if the Bluetooth config entry of a remote scanner allows its use.

    Call this before connecting to the scanner, so a scanner whose entry
    the user disabled does not hold the device. An entry that does not
    exist yet counts as enabled, because the entry is created enabled
    when the scanner registers.
    """
    entries = hass.config_entries
    if not (entry := entries.async_entry_for_domain_unique_id(DOMAIN, source)):
        # The entry can have an outdated address, find it by its source entry
        entry = next(
            (
                entry
                for entry in entries.async_entries(
                    DOMAIN, include_ignore=False, include_disabled=True
                )
                if entry.data.get(CONF_SOURCE_CONFIG_ENTRY_ID) == source_config_entry_id
            ),
            None,
        )
    return entry is None or entry.disabled_by is None


@hass_callback
def async_remove_scanner(hass: HomeAssistant, source: str) -> None:
    """Permanently remove a BleakScanner by source address."""
    return _get_manager(hass).async_remove_scanner(source)


@hass_callback
def async_get_advertisement_callback(
    hass: HomeAssistant,
) -> Callable[[BluetoothServiceInfoBleak], None]:
    """Get the advertisement callback."""
    return _get_manager(hass).scanner_adv_received


@hass_callback
def async_get_learned_advertising_interval(
    hass: HomeAssistant, address: str
) -> float | None:
    """Get the learned advertising interval for a MAC address."""
    return _get_manager(hass).async_get_learned_advertising_interval(address)


@hass_callback
def async_get_fallback_availability_interval(
    hass: HomeAssistant, address: str
) -> float | None:
    """Get the fallback availability timeout for a MAC address."""
    return _get_manager(hass).async_get_fallback_availability_interval(address)


@hass_callback
def async_set_fallback_availability_interval(
    hass: HomeAssistant, address: str, interval: float
) -> None:
    """Override the fallback availability timeout for a MAC address."""
    _get_manager(hass).async_set_fallback_availability_interval(address, interval)


@hass_callback
def async_advertisement_restored(
    hass: HomeAssistant, service_info: BluetoothServiceInfoBleak
) -> bool:
    """Return if an advertisement was restored rather than heard since start."""
    return _get_manager(hass).async_advertisement_restored(service_info)


@hass_callback
def async_register_event_driven(
    hass: HomeAssistant, address: str
) -> Callable[[], None]:
    """Take new payloads of an event-driven device from any scanner."""
    return _get_manager(hass).async_register_event_driven(address)


async def async_request_active_scan(
    hass: HomeAssistant, duration: float | None = None
) -> None:
    """Run an on-demand active sweep across every AUTO scanner.

    Intended for config-flow discovery and other one-shot probes that
    need fresh advertisements without waiting for the periodic
    rediscovery cadence. Awaits ``duration`` seconds so the caller can
    then read newly discovered advertisements. Defaults to habluetooth's
    on-demand sweep duration when ``duration`` is not provided; the
    scheduler clamps the value to its allowed range. Concurrent callers
    dedupe to a single bus-wide window.
    """
    await _get_manager(hass).async_request_active_scan(duration)
