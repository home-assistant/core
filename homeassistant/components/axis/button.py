"""Support for Axis buttons."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import override

from axis.errors import AxisException, Unauthorized

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AxisConfigEntry
from .const import DOMAIN
from .entity import AxisDescriptionEntity, AxisEntityDescription
from .hub import AxisHub


async def _async_restart(hub: AxisHub) -> None:
    """Restart the device."""
    vapix = hub.api.vapix
    placeholders = {"name": hub.config.entry.title}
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


@dataclass(frozen=True, kw_only=True)
class AxisButtonDescription(AxisEntityDescription, ButtonEntityDescription):
    """Axis button entity description."""

    press_fn: Callable[[AxisHub], Awaitable[None]]


ENTITY_DESCRIPTIONS = (
    AxisButtonDescription(
        key="restart",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        press_fn=_async_restart,
        # Companion devices reject the reboot request sent by axis 75
        supported_fn=lambda hub: not hub.api.config.is_companion,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: AxisConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Axis button platform."""
    config_entry.runtime_data.entity_loader.register_platform(
        async_add_entities, AxisButton, ENTITY_DESCRIPTIONS
    )


class AxisButton(AxisDescriptionEntity, ButtonEntity):
    """Representation of an Axis button."""

    entity_description: AxisButtonDescription

    @override
    async def async_press(self) -> None:
        """Press the button."""
        await self.entity_description.press_fn(self.hub)
