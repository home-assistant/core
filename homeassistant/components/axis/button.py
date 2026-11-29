"""Support for Axis buttons."""

from typing import override

from axis.errors import AxisException, Unauthorized

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AxisConfigEntry
from .const import DOMAIN
from .entity import AxisEntity
from .hub import AxisHub


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: AxisConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Axis button platform."""
    async_add_entities([AxisRestartButton(config_entry.runtime_data)])


class AxisRestartButton(AxisEntity, ButtonEntity):
    """Restart an Axis device."""

    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, hub: AxisHub) -> None:
        """Initialize the Axis restart button."""
        super().__init__(hub)
        self._attr_unique_id = f"{hub.unique_id}-restart"

    @override
    async def async_press(self) -> None:
        """Restart the device."""
        vapix = self.hub.api.vapix
        placeholders = {"name": self.hub.config.entry.title}
        try:
            # Firmware management replaces restart.cgi from AXIS OS 7.40
            if vapix.firmware_management.supported:
                await vapix.firmware_management.reboot()
            else:
                await vapix.restart_cgi.restart()
        except Unauthorized as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="restart_unauthorized",
                translation_placeholders=placeholders,
            ) from err
        except AxisException as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="restart_failed",
                translation_placeholders=placeholders,
            ) from err
