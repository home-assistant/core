"""Support for VeSync numeric entities."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING, Any, override

from pyvesync.base_devices import VeSyncBaseDevice
from pyvesync.base_devices.fryer_base import VeSyncFryer
from pyvesync.const import PurifierAutoPreference
from pyvesync.device_container import DeviceContainer

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .common import (
    fryer_chambers,
    is_air_fryer,
    is_humidifier,
    is_outlet,
    is_purifier,
    rgetattr,
)
from .const import (
    DOMAIN,
    HUMIDIFIER_NIGHT_LIGHT_LEVEL_BRIGHT,
    HUMIDIFIER_NIGHT_LIGHT_LEVEL_DIM,
    HUMIDIFIER_NIGHT_LIGHT_LEVEL_OFF,
    OUTLET_NIGHT_LIGHT_LEVEL_AUTO,
    OUTLET_NIGHT_LIGHT_LEVEL_OFF,
    OUTLET_NIGHT_LIGHT_LEVEL_ON,
    PURIFIER_NIGHT_LIGHT_LEVEL_DIM,
    PURIFIER_NIGHT_LIGHT_LEVEL_OFF,
    PURIFIER_NIGHT_LIGHT_LEVEL_ON,
    VS_DISCOVERY,
)
from .coordinator import VesyncConfigEntry, VeSyncDataCoordinator
from .entity import VeSyncBaseEntity, VeSyncFryerBasketEntity

_LOGGER = logging.getLogger(__name__)

VS_TO_HA_HUMIDIFIER_NIGHT_LIGHT_LEVEL_MAP = {
    100: HUMIDIFIER_NIGHT_LIGHT_LEVEL_BRIGHT,
    50: HUMIDIFIER_NIGHT_LIGHT_LEVEL_DIM,
    0: HUMIDIFIER_NIGHT_LIGHT_LEVEL_OFF,
}

HA_TO_VS_HUMIDIFIER_NIGHT_LIGHT_LEVEL_MAP = {
    v: k for k, v in VS_TO_HA_HUMIDIFIER_NIGHT_LIGHT_LEVEL_MAP.items()
}

PARALLEL_UPDATES = 1


def _set_humidifier_nightlight(
    device: VeSyncBaseDevice[Any], *args: Any
) -> Awaitable[bool]:
    """Toggle humidifier nightlight on."""
    if is_humidifier(device):
        return device.set_nightlight_brightness(*args)
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="nightlight_not_supported"
    )


def _toggle_purifier_nightlight(
    device: VeSyncBaseDevice[Any], *args: Any
) -> Awaitable[bool]:
    """Toggle air purifier nightlight on."""
    if is_purifier(device):
        return device.set_nightlight_mode(*args)
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="nightlight_not_supported"
    )


def _toggle_outlet_nightlight(
    device: VeSyncBaseDevice[Any], *args: Any
) -> Awaitable[bool]:
    """Toggle outlet nightlight on."""
    if is_outlet(device) and device.supports_nightlight:
        return device.set_nightlight_state(*args)
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="nightlight_not_supported"
    )


def _set_purifier_auto_preference(
    device: VeSyncBaseDevice[Any], preference: str
) -> Awaitable[bool]:
    """Set the auto mode preference of a purifier."""
    if is_purifier(device):
        # pyvesync sends a default room size unless one is passed
        if room_size := device.state.auto_room_size:
            return device.set_auto_preference(preference, room_size)
        return device.set_auto_preference(preference)
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="auto_preference_not_supported"
    )


@dataclass(frozen=True, kw_only=True)
class VeSyncSelectEntityDescription(SelectEntityDescription):
    """Class to describe a Vesync select entity."""

    exists_fn: Callable[[VeSyncBaseDevice[Any]], bool]
    current_option_fn: Callable[[VeSyncBaseDevice[Any]], str | None]
    select_option_fn: Callable[[VeSyncBaseDevice[Any], str], Awaitable[bool]]


SELECT_DESCRIPTIONS: list[VeSyncSelectEntityDescription] = [
    # night_light for humidifier
    VeSyncSelectEntityDescription(
        key="night_light_level",
        translation_key="night_light_level",
        options=list(VS_TO_HA_HUMIDIFIER_NIGHT_LIGHT_LEVEL_MAP.values()),
        entity_category=EntityCategory.CONFIG,
        exists_fn=lambda device: is_humidifier(device) and device.supports_nightlight,
        # The select_option service framework ensures that only options specified are
        # accepted. ServiceValidationError gets raised for invalid value.
        select_option_fn=lambda device, value: _set_humidifier_nightlight(
            device, HA_TO_VS_HUMIDIFIER_NIGHT_LIGHT_LEVEL_MAP.get(value, 0)
        ),
        current_option_fn=lambda device: VS_TO_HA_HUMIDIFIER_NIGHT_LIGHT_LEVEL_MAP.get(
            device.state.nightlight_brightness
        ),
    ),
    # night_light for air purifiers
    VeSyncSelectEntityDescription(
        key="night_light_level",
        translation_key="night_light_level",
        options=[
            PURIFIER_NIGHT_LIGHT_LEVEL_OFF,
            PURIFIER_NIGHT_LIGHT_LEVEL_DIM,
            PURIFIER_NIGHT_LIGHT_LEVEL_ON,
        ],
        entity_category=EntityCategory.CONFIG,
        exists_fn=lambda device: is_purifier(device) and device.supports_nightlight,
        select_option_fn=_toggle_purifier_nightlight,
        current_option_fn=lambda device: device.state.nightlight_status,
    ),
    # auto_preference for air purifiers
    VeSyncSelectEntityDescription(
        key="auto_preference",
        translation_key="auto_preference",
        options=[
            PurifierAutoPreference.DEFAULT,
            PurifierAutoPreference.EFFICIENT,
            PurifierAutoPreference.QUIET,
        ],
        entity_category=EntityCategory.CONFIG,
        exists_fn=(
            lambda device: (
                is_purifier(device)
                and bool(getattr(device, "auto_preferences", None))
                and rgetattr(device, "state.auto_preference_type") is not None
            )
        ),
        select_option_fn=_set_purifier_auto_preference,
        current_option_fn=lambda device: device.state.auto_preference_type,
    ),
    # night_light for outlets
    VeSyncSelectEntityDescription(
        key="night_light_level",
        translation_key="night_light_level",
        options=[
            OUTLET_NIGHT_LIGHT_LEVEL_OFF,
            OUTLET_NIGHT_LIGHT_LEVEL_ON,
            OUTLET_NIGHT_LIGHT_LEVEL_AUTO,
        ],
        entity_category=EntityCategory.CONFIG,
        exists_fn=lambda device: is_outlet(device) and device.supports_nightlight,
        select_option_fn=_toggle_outlet_nightlight,
        current_option_fn=lambda device: device.state.nightlight_status,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: VesyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up select entities."""

    coordinator = config_entry.runtime_data

    @callback
    def discover(devices: list[VeSyncBaseDevice[Any]]) -> None:
        """Add new devices to platform."""
        _setup_entities(devices, async_add_entities, coordinator)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass, VS_DISCOVERY.format(config_entry.entry_id), discover
        )
    )

    _setup_entities(
        config_entry.runtime_data.manager.devices, async_add_entities, coordinator
    )


@callback
def _setup_entities(
    devices: DeviceContainer | list[VeSyncBaseDevice[Any]],
    async_add_entities: AddConfigEntryEntitiesCallback,
    coordinator: VeSyncDataCoordinator,
) -> None:
    """Add select entities."""

    entities: list[SelectEntity] = [
        VeSyncSelectEntity(dev, description, coordinator)
        for dev in devices
        for description in SELECT_DESCRIPTIONS
        if description.exists_fn(dev)
    ]
    entities.extend(
        VeSyncFryerCookModeSelectEntity(dev, coordinator, chamber)
        for dev in devices
        if is_air_fryer(dev) and dev.cook_modes
        for chamber in fryer_chambers(dev)
    )
    async_add_entities(entities)


class VeSyncSelectEntity(VeSyncBaseEntity[VeSyncBaseDevice[Any]], SelectEntity):
    """A class to set numeric options on Vesync device."""

    entity_description: VeSyncSelectEntityDescription

    def __init__(
        self,
        device: VeSyncBaseDevice[Any],
        description: VeSyncSelectEntityDescription,
        coordinator: VeSyncDataCoordinator,
    ) -> None:
        """Initialize the VeSync select device."""
        super().__init__(device, coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{super().unique_id}-{description.key}"

    @property
    @override
    def current_option(self) -> str | None:
        """Return an option."""
        return self.entity_description.current_option_fn(self.device)

    @override
    async def async_select_option(self, option: str) -> None:
        """Set an option."""
        await self._async_send_command(
            self.entity_description.select_option_fn(self.device, option)
        )
        self.async_write_ha_state()


class VeSyncFryerCookModeSelectEntity(SelectEntity, VeSyncFryerBasketEntity):
    """Cooking mode to send to one basket of an air fryer."""

    def __init__(
        self,
        device: VeSyncFryer,
        coordinator: VeSyncDataCoordinator,
        chamber: int,
    ) -> None:
        """Initialize the select."""
        super().__init__(device, coordinator, "cook_mode", "cook_mode", chamber)
        # A recipe holds the name the fryer uses for the mode
        self._modes = {
            mode.api_mode: str(key) for key, mode in device.cook_modes.items()
        }
        self._attr_options = list(self._modes.values())

    @property
    @override
    def current_option(self) -> str:
        """Return the selected cooking mode."""
        recipe = self.coordinator.fryer_recipe(self.device, self._chamber)
        return self._modes[recipe.cook_mode]

    @override
    async def async_select_option(self, option: str) -> None:
        """Select a cooking mode with its default temperature and time."""
        recipe = self.device.get_mode_recipe(option)
        if TYPE_CHECKING:
            assert recipe is not None
        self.coordinator.set_fryer_recipe(self.device, self._chamber, recipe)
