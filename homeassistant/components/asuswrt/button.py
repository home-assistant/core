"""Support for AsusWrt buttons."""

from typing import override

from asusrouter import AsusRouterError

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from . import AsusWrtConfigEntry
from .const import DOMAIN
from .router import AsusWrtRouter


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AsusWrtConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons."""
    router = entry.runtime_data
    if router.api.supports_reboot:
        async_add_entities([AsusWrtRebootButton(router)])


class AsusWrtRebootButton(ButtonEntity):
    """Button to reboot the router."""

    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG
    _attr_has_entity_name = True

    def __init__(self, router: AsusWrtRouter) -> None:
        """Initialize the button."""
        self._router = router
        self._attr_unique_id = slugify(f"{router.unique_id}_reboot")
        self._attr_device_info = router.device_info

    @override
    async def async_press(self) -> None:
        """Reboot the router."""
        try:
            await self._router.api.async_reboot()
        except AsusRouterError as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="reboot_failed"
            ) from ex
