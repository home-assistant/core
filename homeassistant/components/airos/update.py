"""AirOS update component for Home Assistant."""

import logging
from typing import Any, override

from airos.exceptions import AirOSConnectionAuthenticationError, AirOSException

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import (
    AirOSConfigEntry,
    AirOSDataUpdateCoordinator,
    AirOSFirmwareUpdateCoordinator,
)
from .entity import AirOSEntity

PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: AirOSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the AirOS update entity from a config entry."""
    runtime_data = config_entry.runtime_data

    if runtime_data.firmware is None:  # Unsupported device
        return
    async_add_entities([AirOSUpdateEntity(runtime_data.status, runtime_data.firmware)])


class AirOSUpdateEntity(AirOSEntity, UpdateEntity):
    """Update entity for AirOS firmware updates."""

    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = UpdateEntityFeature.INSTALL

    def __init__(
        self,
        status: AirOSDataUpdateCoordinator,
        firmware: AirOSFirmwareUpdateCoordinator,
    ) -> None:
        """Initialize the AirOS update entity."""
        super().__init__(status)
        self.status = status
        self.firmware = firmware

        # Legacy format, kept as migrating existing unique IDs is not worth the risk
        self._attr_unique_id = f"{status.data.derived.mac}_firmware_update"  # pylint: disable=home-assistant-entity-unique-id-redundant-platform

    @override
    async def async_added_to_hass(self) -> None:
        """Register for updates from the firmware coordinator.

        A coordinator only schedules its refresh while it has listeners, so
        without this the daily firmware check would only run at setup.
        """
        await super().async_added_to_hass()
        self.async_on_remove(
            self.firmware.async_add_listener(self._handle_coordinator_update)
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the device status and the firmware check are available."""
        return super().available and self.firmware.last_update_success

    @property
    @override
    def installed_version(self) -> str | None:
        """Return the installed firmware version."""
        return self.status.data.host.fwversion

    @property
    @override
    def latest_version(self) -> str | None:
        """Return the latest firmware version."""
        if not self.firmware.data.get("update", False):
            return self.status.data.host.fwversion
        return self.firmware.data.get("version")

    @property
    @override
    def release_url(self) -> str | None:
        """Return the release url of the latest firmware."""
        return self.firmware.data.get("changelog")

    @override
    async def async_install(
        self,
        version: str | None,
        backup: bool,
        **kwargs: Any,
    ) -> None:
        """Handle the firmware update installation."""
        _LOGGER.debug("Starting firmware update")
        try:
            await self.status.airos_device.login()
            await self.status.airos_device.download()
            await self.status.airos_device.install()
        except AirOSConnectionAuthenticationError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="update_connection_authentication_error",
            ) from err
        except AirOSException as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="update_error",
            ) from err
