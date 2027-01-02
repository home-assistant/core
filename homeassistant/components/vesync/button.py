"""Support for VeSync buttons."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final, override

from pyvesync.base_devices.fryer_base import VeSyncFryer
from pyvesync.base_devices.purifier_base import VeSyncPurifier
from pyvesync.base_devices.vesyncbasedevice import VeSyncBaseDevice
from pyvesync.const import AirFryerFeatures, PurifierFeatures
from pyvesync.device_container import DeviceContainer

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .common import is_air_fryer, is_purifier
from .const import VS_DISCOVERY
from .coordinator import VesyncConfigEntry, VeSyncDataCoordinator
from .entity import VeSyncBaseEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class VeSyncButtonEntityDescription[T: VeSyncBaseDevice[Any]](ButtonEntityDescription):
    """A class that describes custom button entities."""

    supported_fn: Callable[[T], bool]
    press_fn: Callable[[T], Awaitable[bool]]


BUTTON_DESCRIPTIONS: Final[
    tuple[VeSyncButtonEntityDescription[VeSyncPurifier], ...]
] = (
    VeSyncButtonEntityDescription(
        key="reset_filter",
        translation_key="reset_filter",
        entity_category=EntityCategory.CONFIG,
        supported_fn=lambda device: PurifierFeatures.RESET_FILTER in device.features,
        press_fn=lambda device: device.reset_filter(),
    ),
)

FRYER_DEVICE_BUTTON_DESCRIPTIONS: Final[
    tuple[VeSyncButtonEntityDescription[VeSyncFryer], ...]
] = (
    VeSyncButtonEntityDescription(
        key="quit_sync",
        translation_key="quit_sync",
        supported_fn=lambda device: AirFryerFeatures.CHAMBER_MODES in device.features,
        press_fn=lambda device: device.quit_sync(),
    ),
)


@dataclass(frozen=True, kw_only=True)
class VeSyncFryerButtonEntityDescription(ButtonEntityDescription):
    """Describe an air fryer button that acts on one basket."""

    supported_fn: Callable[[VeSyncFryer], bool] = lambda _: True
    press_fn: Callable[[VeSyncFryer, int], Awaitable[bool]]


FRYER_BUTTON_DESCRIPTIONS: Final[tuple[VeSyncFryerButtonEntityDescription, ...]] = (
    VeSyncFryerButtonEntityDescription(
        key="stop_cooking",
        translation_key="stop_cooking",
        press_fn=lambda device, chamber: device.end(chamber),
    ),
    VeSyncFryerButtonEntityDescription(
        key="pause_cooking",
        translation_key="pause_cooking",
        supported_fn=lambda device: AirFryerFeatures.RESUMABLE in device.features,
        press_fn=lambda device, chamber: device.stop(chamber),
    ),
    VeSyncFryerButtonEntityDescription(
        key="resume_cooking",
        translation_key="resume_cooking",
        supported_fn=lambda device: AirFryerFeatures.RESUMABLE in device.features,
        press_fn=lambda device, chamber: device.resume(chamber),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: VesyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up button platform."""

    coordinator = config_entry.runtime_data

    @callback
    def discover(devices: DeviceContainer) -> None:
        """Add a button entity for each supported device."""
        entities: list[ButtonEntity] = []
        for dev in devices:
            if is_purifier(dev):
                entities.extend(
                    VeSyncButtonEntity(dev, description, coordinator)
                    for description in BUTTON_DESCRIPTIONS
                    if description.supported_fn(dev)
                )
            elif is_air_fryer(dev):
                entities.extend(
                    VeSyncButtonEntity(dev, description, coordinator)
                    for description in FRYER_DEVICE_BUTTON_DESCRIPTIONS
                    if description.supported_fn(dev)
                )
                chambers = (1, 2) if dev.is_dual_chamber else (1,)
                entities.extend(
                    VeSyncFryerButtonEntity(dev, description, coordinator, chamber)
                    for description in FRYER_BUTTON_DESCRIPTIONS
                    if description.supported_fn(dev)
                    for chamber in chambers
                )
        async_add_entities(entities)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass, VS_DISCOVERY.format(config_entry.entry_id), discover
        )
    )

    discover(coordinator.manager.devices)


class VeSyncButtonEntity[T: VeSyncBaseDevice[Any]](ButtonEntity, VeSyncBaseEntity[T]):
    """VeSync button that acts on the whole device."""

    entity_description: VeSyncButtonEntityDescription[T]

    def __init__(
        self,
        device: T,
        description: VeSyncButtonEntityDescription[T],
        coordinator: VeSyncDataCoordinator,
    ) -> None:
        """Initialize the button."""
        super().__init__(device, coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{super().unique_id}-{description.key}"

    @override
    async def async_press(self) -> None:
        """Press the button."""
        await self._async_send_command(
            self.entity_description.press_fn(self.device), hold=False
        )
        # Sensors read the new values from the next poll.
        await self.coordinator.async_request_refresh()


class VeSyncFryerButtonEntity(ButtonEntity, VeSyncBaseEntity[VeSyncFryer]):
    """Air fryer button for one basket."""

    entity_description: VeSyncFryerButtonEntityDescription

    def __init__(
        self,
        device: VeSyncFryer,
        description: VeSyncFryerButtonEntityDescription,
        coordinator: VeSyncDataCoordinator,
        chamber: int,
    ) -> None:
        """Initialize the button."""
        super().__init__(device, coordinator)
        self.entity_description = description
        self._chamber = chamber
        self._attr_unique_id = f"{super().unique_id}-{description.key}"
        if device.is_dual_chamber:
            self._attr_translation_key = f"{description.translation_key}_basket"
            self._attr_translation_placeholders = {"basket": str(chamber)}
        if chamber == 2:
            self._attr_unique_id += "-chamber_2"

    @override
    async def async_press(self) -> None:
        """Press the button."""
        await self._async_send_command(
            self.entity_description.press_fn(self.device, self._chamber), hold=False
        )
        await self.coordinator.async_request_refresh()
