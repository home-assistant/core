"""Support for AsusWrt switches."""

from typing import Any, override

from asusrouter import AsusRouterError

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)
from homeassistant.util import slugify

from . import AsusWrtConfigEntry
from .bridge import SENSORS_TYPE_LED
from .const import DOMAIN, KEY_COORDINATOR, SENSORS_LED
from .router import AsusWrtRouter


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AsusWrtConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches."""
    router = entry.runtime_data
    if led_data := router.sensors_coordinator.get(SENSORS_TYPE_LED):
        async_add_entities([AsusWrtLedSwitch(led_data[KEY_COORDINATOR], router)])


class AsusWrtLedSwitch(
    CoordinatorEntity[DataUpdateCoordinator[dict[str, bool | None]]], SwitchEntity
):
    """Switch to turn the router LEDs on or off."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_has_entity_name = True
    _attr_translation_key = "led"

    def __init__(
        self,
        coordinator: DataUpdateCoordinator[dict[str, bool | None]],
        router: AsusWrtRouter,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator)
        self._router = router
        self._attr_unique_id = slugify(f"{router.unique_id}_{SENSORS_LED[0]}")
        self._attr_device_info = router.device_info

    @property
    @override
    def is_on(self) -> bool | None:
        """Return if the LEDs are on."""
        return self.coordinator.data.get(SENSORS_LED[0])

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the LEDs on."""
        await self._async_set_led(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the LEDs off."""
        await self._async_set_led(False)

    async def _async_set_led(self, turn_on: bool) -> None:
        try:
            await self._router.api.async_set_led(turn_on)
        except AsusRouterError as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="led_failed"
            ) from ex
        await self.coordinator.async_request_refresh()
