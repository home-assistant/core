"""The Victron Bluetooth Low Energy integration."""

from dataclasses import dataclass
import logging
from struct import error as struct_error

from sensor_state_data import SensorUpdate
from victron_ble_ha_parser import VictronBluetoothDeviceData
from victron_ble_ha_parser.parser import detect_device_type

from homeassistant.components.bluetooth import (
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_rediscover_address,
)
from homeassistant.components.bluetooth.passive_update_processor import (
    PassiveBluetoothProcessorCoordinator,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ACCESS_TOKEN, Platform
from homeassistant.core import HomeAssistant

from .const import CONF_ALLOW_CONTROL, REAUTH_AFTER_FAILURES, VICTRON_IDENTIFIER
from .coordinator import VictronControlCoordinator

_LOGGER = logging.getLogger(__name__)


@dataclass
class VictronBLERuntimeData:
    """The broadcast readings, and the paired connection if control is allowed."""

    broadcast: PassiveBluetoothProcessorCoordinator[SensorUpdate]
    control: VictronControlCoordinator | None
    platforms: list[Platform]


type VictronBLEConfigEntry = ConfigEntry[VictronBLERuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: VictronBLEConfigEntry) -> None:
    """Set up Victron BLE device from a config entry."""
    address = entry.unique_id
    assert address is not None
    key = entry.data[CONF_ACCESS_TOKEN]
    data = VictronBluetoothDeviceData(key)
    consecutive_failures = 0

    def _update(
        service_info: BluetoothServiceInfoBleak,
    ) -> SensorUpdate:
        nonlocal consecutive_failures
        update = data.update(service_info)

        # Only assess key validity for instant-readout advertisements
        # (0x10 prefix) whose device type the parser actually recognizes.
        # Unrecognized mode bytes or non-instant-readout packets are neutral:
        # they say nothing about whether the encryption key is correct, so
        # they must not increment or reset the failure counter.
        raw_data = service_info.manufacturer_data.get(VICTRON_IDENTIFIER)
        if update.devices and raw_data is not None:
            try:
                is_recognizable = (
                    raw_data[:1] == b"\x10" and detect_device_type(raw_data) is not None
                )
            except struct_error, IndexError:
                is_recognizable = False

            if is_recognizable:
                if not data.validate_advertisement_key(raw_data):
                    consecutive_failures += 1
                    if consecutive_failures >= REAUTH_AFTER_FAILURES:
                        _LOGGER.debug(
                            "Triggering reauth for %s after %d consecutive failures",
                            address,
                            consecutive_failures,
                        )
                        entry.async_start_reauth(hass)
                        consecutive_failures = 0
                else:
                    consecutive_failures = 0
        else:
            consecutive_failures = 0

        return update

    coordinator = PassiveBluetoothProcessorCoordinator(
        hass,
        _LOGGER,
        address=address,
        mode=BluetoothScanningMode.ACTIVE,
        update_method=_update,
    )
    control: VictronControlCoordinator | None = None
    platforms = [Platform.SENSOR]
    if entry.options.get(CONF_ALLOW_CONTROL):
        control = VictronControlCoordinator(hass, entry, address)
        platforms.append(Platform.NUMBER)
    entry.runtime_data = VictronBLERuntimeData(coordinator, control, platforms)

    await hass.config_entries.async_forward_entry_setups(entry, platforms)
    entry.async_on_unload(coordinator.async_start())
    if control is not None:
        # In the background, as the broadcast readings work without a connection
        entry.async_create_background_task(
            hass, control.async_refresh(), f"victron_ble first read {address}"
        )


async def async_unload_entry(hass: HomeAssistant, entry: VictronBLEConfigEntry) -> None:
    """Unload a config entry."""

    await hass.config_entries.async_unload_platforms_or_raise(
        entry, entry.runtime_data.platforms
    )

    async_rediscover_address(hass, entry.entry_id)
