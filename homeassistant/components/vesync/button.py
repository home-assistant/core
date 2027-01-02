"""Support for VeSync buttons."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final, override

from pyvesync.base_devices.fryer_base import VeSyncFryer
from pyvesync.base_devices.purifier_base import VeSyncPurifier
from pyvesync.base_devices.vesyncbasedevice import VeSyncBaseDevice
from pyvesync.const import AirFryerCookStatus, AirFryerFeatures, PurifierFeatures
from pyvesync.device_container import DeviceContainer
from pyvesync.utils.errors import VeSyncError

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .common import fryer_chambers, is_air_fryer, is_purifier
from .const import DOMAIN, VS_DISCOVERY
from .coordinator import VesyncConfigEntry, VeSyncDataCoordinator
from .entity import VeSyncBaseEntity, VeSyncFryerBasketEntity

PARALLEL_UPDATES = 1

# A cook is only sent to a basket that is idle or has finished its cook
FRYER_IDLE_STATUSES = {AirFryerCookStatus.STANDBY, AirFryerCookStatus.COOK_END}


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
                chambers = fryer_chambers(dev)
                entities.extend(
                    VeSyncFryerButtonEntity(dev, description, coordinator, chamber)
                    for description in FRYER_BUTTON_DESCRIPTIONS
                    if description.supported_fn(dev)
                    for chamber in chambers
                )
                if dev.cook_modes:
                    entities.extend(
                        VeSyncFryerCookButtonEntity(
                            dev, coordinator, chamber, ready_start=ready_start
                        )
                        for chamber in chambers
                        for ready_start in (True, False)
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
        await self._async_send_command(self.entity_description.press_fn(self.device))
        # Sensors read the new values from the next poll.
        await self.coordinator.async_request_refresh()


class VeSyncFryerButtonEntity(ButtonEntity, VeSyncFryerBasketEntity):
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
        super().__init__(
            device, coordinator, description.key, description.translation_key, chamber
        )
        self.entity_description = description

    @override
    async def async_press(self) -> None:
        """Press the button."""
        await self._async_send_command(
            self.entity_description.press_fn(self.device, self._chamber)
        )
        await self.coordinator.async_request_refresh()


class VeSyncFryerCookButtonEntity(ButtonEntity, VeSyncFryerBasketEntity):
    """Send the selected cook to one basket, or start it right away."""

    def __init__(
        self,
        device: VeSyncFryer,
        coordinator: VeSyncDataCoordinator,
        chamber: int,
        *,
        ready_start: bool,
    ) -> None:
        """Initialize the button."""
        key = "send_cook" if ready_start else "start_cook"
        super().__init__(device, coordinator, key, key, chamber)
        self._ready_start = ready_start
        # Starting from afar heats the fryer with no one at it; opt in only
        self._attr_entity_registry_enabled_default = ready_start

    @override
    async def async_press(self) -> None:
        """Send the cooking mode, temperature and time to the basket."""
        # No poll in between, so the status checked is the one just reported
        async with self.coordinator.update_lock:
            await self._async_send_cook()
        await self.coordinator.async_request_refresh()

    async def _async_send_cook(self) -> None:
        """Send the cook if the basket is free."""
        recipe = self.coordinator.fryer_recipe(self.device, self._chamber)
        # The last poll can be up to a minute old; check the basket as it is now
        try:
            cook_status = await self._async_reported_status()
        finally:
            # The other entities of the fryer show the state that was just read,
            # or the last one again if the update failed
            self.coordinator.async_update_device_listeners(self.device)
        if recipe.temp_unit != self.device.temp_unit.code:
            # The fryer changed its unit, so the shown settings started over
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="fryer_unit_changed"
            )
        if cook_status is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fryer_status_unknown"
            )
        if cook_status not in FRYER_IDLE_STATUSES:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="fryer_basket_busy"
            )
        # ready_start: the fryer shows the cook and waits for its start button
        await self._async_send_command(
            self.device.set_mode_from_recipe(
                recipe, chamber=self._chamber, ready_start=self._ready_start
            )
        )

    async def _async_reported_status(self) -> AirFryerCookStatus | None:
        """Update the fryer and return the basket status it reported, if any."""
        state = self.device.get_chamber_state(self._chamber)
        if state is None:
            return None
        # pyvesync keeps the last status if the fryer doesn't report a valid one,
        # so clear it for the update and put it back if no new one came in
        last_status, last_timestamp = state.cook_status, state.last_timestamp
        self.coordinator.checked_fryer = self.device
        state.cook_status = None
        try:
            await self.device.update()
        except VeSyncError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="api_response_error"
            ) from err
        finally:
            cook_status = state.cook_status
            if cook_status is None:
                state.cook_status = last_status
                state.last_timestamp = last_timestamp
            self.coordinator.checked_fryer = None
        return cook_status
