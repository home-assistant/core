"""The Home Assistant SkyConnect integration."""

from dataclasses import dataclass
import logging

from homeassistant.components.homeassistant_hardware.coordinator import (
    FirmwareUpdateCoordinator,
)
from homeassistant.components.homeassistant_hardware.helpers import (
    async_get_serial_port_via_device_id,
)
from homeassistant.components.homeassistant_hardware.repair_helpers import (
    async_create_multi_pan_migration_issue,
    async_delete_multi_pan_migration_issue,
)
from homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon import (
    multi_pan_addon_using_device,
)
from homeassistant.components.homeassistant_hardware.util import guess_firmware_info
from homeassistant.components.usb import (
    USBDevice,
    async_is_serial_port_present,
    async_register_port_event_callback,
    async_scan_serial_ports,
)
from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import (
    DESCRIPTION,
    DEVICE,
    DOMAIN,
    FIRMWARE,
    FIRMWARE_VERSION,
    MANUFACTURER,
    NABU_CASA_FIRMWARE_RELEASES_URL,
    PID,
    PRODUCT,
    SERIAL_NUMBER,
    VID,
)

_LOGGER = logging.getLogger(__name__)

type HomeAssistantSkyConnectConfigEntry = ConfigEntry[HomeAssistantSkyConnectData]


@dataclass
class HomeAssistantSkyConnectData:
    """Runtime data definition."""

    coordinator: FirmwareUpdateCoordinator
    via_device_id: str | None


CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the ZBT-1 integration."""

    @callback
    def async_port_event_callback(
        added: set[USBDevice], removed: set[USBDevice]
    ) -> None:
        """Handle USB port events."""
        current_entries_by_path = {
            entry.data[DEVICE]: entry
            for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
        }

        for device in added | removed:
            path = device.device
            entry = current_entries_by_path.get(path)

            if entry is not None:
                _LOGGER.debug(
                    "Device %r has changed state, reloading config entry %s",
                    path,
                    entry,
                )
                hass.config_entries.async_schedule_reload(entry.entry_id)

    async_register_port_event_callback(hass, async_port_event_callback)

    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: HomeAssistantSkyConnectConfigEntry
) -> None:
    """Set up a Home Assistant SkyConnect config entry."""

    # Postpone loading the config entry if the device is missing
    device_path = entry.data[DEVICE]
    if not await async_is_serial_port_present(hass, device_path):
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="device_disconnected",
        )

    try:
        uses_multi_pan = await multi_pan_addon_using_device(hass, device_path)
    except HomeAssistantError as err:
        raise ConfigEntryNotReady from err

    if uses_multi_pan:
        async_create_multi_pan_migration_issue(hass, DOMAIN, entry)
    else:
        async_delete_multi_pan_migration_issue(hass, DOMAIN, entry)

    # Create and store the firmware update coordinator in runtime_data
    session = async_get_clientsession(hass)
    coordinator = FirmwareUpdateCoordinator(
        hass,
        entry,
        session,
        NABU_CASA_FIRMWARE_RELEASES_URL,
    )
    entry.runtime_data = HomeAssistantSkyConnectData(
        coordinator=coordinator,
        via_device_id=async_get_serial_port_via_device_id(hass, device_path),
    )

    await hass.config_entries.async_forward_entry_setups(entry, ["switch", "update"])


async def async_unload_entry(
    hass: HomeAssistant, entry: HomeAssistantSkyConnectConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(
        entry, ["switch", "update"]
    )


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: HomeAssistantSkyConnectConfigEntry
) -> None:
    """Migrate old entry."""

    _LOGGER.debug(
        "Migrating from version %s.%s", config_entry.version, config_entry.minor_version
    )

    if config_entry.version == 1:
        if config_entry.minor_version == 1:
            # Add-on startup with type service get started before
            # Core, always (e.g. the Multi-Protocol add-on).
            # Probing the firmware would interfere with the
            # add-on, so we can't safely probe here. Instead,
            # we must make an educated guess!
            firmware_guess = await guess_firmware_info(hass, config_entry.data[DEVICE])

            new_data = {**config_entry.data}
            new_data[FIRMWARE] = firmware_guess.firmware_type.value

            # Copy `description` to `product`
            new_data[PRODUCT] = new_data[DESCRIPTION]

            hass.config_entries.async_update_entry(
                config_entry,
                data=new_data,
                version=1,
                minor_version=2,
            )

        if config_entry.minor_version == 2:
            # Add a `firmware_version` key
            hass.config_entries.async_update_entry(
                config_entry,
                data={
                    **config_entry.data,
                    FIRMWARE_VERSION: None,
                },
                version=1,
                minor_version=3,
            )

        if config_entry.minor_version == 3:
            # Old SkyConnect config entries were missing keys
            if any(
                key not in config_entry.data
                for key in (VID, PID, MANUFACTURER, PRODUCT, SERIAL_NUMBER)
            ):
                serial_ports = await async_scan_serial_ports(hass)
                serial_ports_info = {port.device: port for port in serial_ports}
                device = config_entry.data[DEVICE]

                if not (usb_info := serial_ports_info.get(device)):
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="device_missing_migration",
                        translation_placeholders={"device": device},
                    )

                assert isinstance(usb_info, USBDevice)

                hass.config_entries.async_update_entry(
                    config_entry,
                    data={
                        **config_entry.data,
                        VID: usb_info.vid,
                        PID: usb_info.pid,
                        MANUFACTURER: usb_info.manufacturer,
                        PRODUCT: usb_info.description,
                        DESCRIPTION: usb_info.description,
                        SERIAL_NUMBER: usb_info.serial_number,
                    },
                    version=1,
                    minor_version=4,
                )
            else:
                # Existing entries are migrated by just incrementing the version
                hass.config_entries.async_update_entry(
                    config_entry,
                    version=1,
                    minor_version=4,
                )

        if config_entry.minor_version == 4:
            serial_number = config_entry.data[SERIAL_NUMBER]

            # Installations ended up with multiple config entries per physical adapter
            # in 2026.5.0 and 2026.5.1. We need to delete the older entry.
            duplicates = [
                entry
                for entry in hass.config_entries.async_entries(DOMAIN)
                if entry.data.get(SERIAL_NUMBER) == serial_number
            ]
            canonical = max(
                duplicates,
                key=lambda e: (
                    e.source != SOURCE_IGNORE,
                    e.disabled_by is None,
                    e.minor_version,
                    e.modified_at,
                    e.entry_id,
                ),
            )

            if canonical.entry_id != config_entry.entry_id:
                if canonical.minor_version < 5:
                    # The canonical entry has not been migrated yet and its
                    # migration will remove this duplicate.
                    raise ConfigEntryError(
                        translation_domain=DOMAIN,
                        translation_key="duplicate_entry",
                        translation_placeholders={"serial_number": serial_number},
                    )

                # The canonical entry is already fully migrated and will not run
                # a migration that removes this duplicate, so remove it here. The
                # entry can't remove itself while its setup lock is held, so
                # schedule the removal instead.
                # pylint: disable-next=home-assistant-log-and-raise
                _LOGGER.warning(
                    "Removing duplicate config entry %s for serial %s in favor of %s",
                    config_entry.entry_id,
                    serial_number,
                    canonical.entry_id,
                )
                hass.async_create_task(
                    hass.config_entries.async_remove(config_entry.entry_id)
                )
                raise ConfigEntryError(
                    translation_domain=DOMAIN,
                    translation_key="duplicate_entry",
                    translation_placeholders={"serial_number": serial_number},
                )

            for duplicate in duplicates:
                if duplicate.entry_id == config_entry.entry_id:
                    continue
                _LOGGER.warning(
                    "Removing duplicate config entry %s for serial %s in favor of %s",
                    duplicate.entry_id,
                    serial_number,
                    config_entry.entry_id,
                )
                await hass.config_entries.async_remove(duplicate.entry_id)

            # Replace the synthetic unique ID with the USB serial number
            hass.config_entries.async_update_entry(
                config_entry,
                unique_id=serial_number,
                version=1,
                minor_version=5,
            )

    _LOGGER.debug(
        "Migration to version %s.%s successful",
        config_entry.version,
        config_entry.minor_version,
    )
