"""Support for VeSync buttons."""

from abc import abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final, override

from pyvesync.base_devices.fryer_base import VeSyncFryer
from pyvesync.base_devices.purifier_base import VeSyncPurifier
from pyvesync.base_devices.vesyncbasedevice import VeSyncBaseDevice
from pyvesync.const import (
    AirFryerCookStatus,
    AirFryerFeatures,
    AirFryerPresetRecipe,
    AirFryerSyncType,
    PurifierFeatures,
)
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
                        VeSyncFryerSendCookButtonEntity(dev, coordinator, chamber)
                        for chamber in chambers
                    )
                    if AirFryerFeatures.CHAMBER_MODES in dev.features:
                        entities.extend(
                            VeSyncFryerSendBothButtonEntity(
                                dev, coordinator, key, sync_type
                            )
                            for key, sync_type in (
                                ("send_sync", AirFryerSyncType.SYNC),
                                ("send_match", AirFryerSyncType.MATCH),
                            )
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


class VeSyncFryerSendButtonEntity(ButtonEntity, VeSyncBaseEntity[VeSyncFryer]):
    """Base class for a button that sends the selected cook; it starts on the fryer."""

    _chambers: tuple[int, ...]

    @abstractmethod
    def _send(self, recipes: list[AirFryerPresetRecipe]) -> Awaitable[bool]:
        """Return the command that sends the recipes of the baskets."""

    @override
    async def async_press(self) -> None:
        """Send the cooking mode, temperature and time to the baskets."""
        # No poll in between, so the status checked is the one just reported
        async with self.coordinator.update_lock:
            await self._async_send_cook()
        await self.coordinator.async_request_refresh()

    async def _async_send_cook(self) -> None:
        """Send the cook if the baskets are free."""
        recipes = [
            self.coordinator.fryer_recipe(self.device, chamber)
            for chamber in self._chambers
        ]
        # The last poll can be up to a minute old; check the baskets as they are now
        try:
            cook_statuses = await self._async_reported_statuses()
        finally:
            # The other entities of the fryer show the state that was just read,
            # or the last one again if the update failed
            self.coordinator.async_update_device_listeners(self.device)
        if recipes[0].temp_unit != self.device.temp_unit.code:
            # The fryer changed its unit, so the shown settings started over
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="fryer_unit_changed"
            )
        if None in cook_statuses:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fryer_status_unknown"
            )
        if not FRYER_IDLE_STATUSES.issuperset(cook_statuses):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="fryer_basket_busy"
            )
        await self._async_send_command(self._send(recipes))

    async def _async_reported_statuses(self) -> list[AirFryerCookStatus | None]:
        """Update the fryer and return the status each basket reported, if any."""
        states = [
            self.device.state_chamber_2 if chamber == 2 else self.device.state_chamber_1
            for chamber in self._chambers
        ]
        # pyvesync keeps the last status if the fryer doesn't report a valid one,
        # so clear it for the update and put it back if no new one came in
        last = [(state.cook_status, state.last_timestamp) for state in states]
        self.coordinator.checked_fryer = self.device
        for state in states:
            state.cook_status = None
        try:
            await self.device.update()
        except VeSyncError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="api_response_error"
            ) from err
        finally:
            cook_statuses = [state.cook_status for state in states]
            for state, (cook_status, last_timestamp) in zip(states, last, strict=True):
                if state.cook_status is None:
                    state.cook_status = cook_status
                    state.last_timestamp = last_timestamp
            self.coordinator.checked_fryer = None
        return cook_statuses


class VeSyncFryerSendCookButtonEntity(
    VeSyncFryerSendButtonEntity, VeSyncFryerBasketEntity
):
    """Send the selected cook to one basket."""

    def __init__(
        self,
        device: VeSyncFryer,
        coordinator: VeSyncDataCoordinator,
        chamber: int,
    ) -> None:
        """Initialize the button."""
        super().__init__(device, coordinator, "send_cook", "send_cook", chamber)
        self._chambers = (chamber,)

    @override
    def _send(self, recipes: list[AirFryerPresetRecipe]) -> Awaitable[bool]:
        # ready_start: the fryer shows the cook and waits for its start button
        return self.device.set_mode_from_recipe(
            recipes[0], chamber=self._chamber, ready_start=True
        )


class VeSyncFryerSendBothButtonEntity(VeSyncFryerSendButtonEntity):
    """Send a cook to both baskets: in sync, or basket 1's settings for both."""

    _chambers = (1, 2)

    def __init__(
        self,
        device: VeSyncFryer,
        coordinator: VeSyncDataCoordinator,
        key: str,
        sync_type: AirFryerSyncType,
    ) -> None:
        """Initialize the button."""
        super().__init__(device, coordinator)
        self._sync_type = sync_type
        self._attr_unique_id = f"{super().unique_id}-{key}"
        self._attr_translation_key = key

    @override
    def _send(self, recipes: list[AirFryerPresetRecipe]) -> Awaitable[bool]:
        # Sync takes a recipe per basket; Match takes one and uses it for both
        if self._sync_type == AirFryerSyncType.MATCH:
            recipes = recipes[:1]
        return self.device.set_chamber_modes(
            *recipes, sync_type=self._sync_type, ready_start=True
        )
