"""Support for VeSync buttons."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, override

from pyvesync.base_devices.fryer_base import VeSyncFryer
from pyvesync.base_devices.purifier_base import VeSyncPurifier
from pyvesync.const import AirFryerCookStatus, AirFryerFeatures, PurifierFeatures
from pyvesync.device_container import DeviceContainer
from pyvesync.utils.errors import VeSyncError

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .common import is_air_fryer, is_purifier
from .const import DOMAIN, VS_DEVICES, VS_DISCOVERY
from .coordinator import VesyncConfigEntry, VeSyncDataCoordinator
from .entity import VeSyncBaseEntity, VeSyncFryerBasketEntity
from .fryer import cook_recipe, fryer_chambers

PARALLEL_UPDATES = 1

# A basket with one of these statuses has a cook that sending would replace
FRYER_BUSY_STATUSES = {
    AirFryerCookStatus.COOKING,
    AirFryerCookStatus.HEATING,
    AirFryerCookStatus.HOLD,
    AirFryerCookStatus.COOK_STOP,
    AirFryerCookStatus.PREHEAT_STOP,
}


@dataclass(frozen=True, kw_only=True)
class VeSyncButtonEntityDescription(ButtonEntityDescription):
    """A class that describes custom button entities."""

    supported_fn: Callable[[VeSyncPurifier], bool]
    press_fn: Callable[[VeSyncPurifier], Awaitable[bool]]


BUTTON_DESCRIPTIONS: Final[tuple[VeSyncButtonEntityDescription, ...]] = (
    VeSyncButtonEntityDescription(
        key="reset_filter",
        translation_key="reset_filter",
        entity_category=EntityCategory.CONFIG,
        supported_fn=lambda device: PurifierFeatures.RESET_FILTER in device.features,
        press_fn=lambda device: device.reset_filter(),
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
        async_add_entities(entities)

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, VS_DISCOVERY.format(VS_DEVICES), discover)
    )

    discover(coordinator.manager.devices)


class VeSyncButtonEntity(ButtonEntity, VeSyncBaseEntity[VeSyncPurifier]):
    """VeSync button entity class."""

    entity_description: VeSyncButtonEntityDescription

    def __init__(
        self,
        device: VeSyncPurifier,
        description: VeSyncButtonEntityDescription,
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
        # The filter life sensor reads the new value from the next poll.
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


class VeSyncFryerSendCookButtonEntity(ButtonEntity, VeSyncFryerBasketEntity):
    """Send the selected cook to one basket; it starts on the fryer."""

    def __init__(
        self,
        device: VeSyncFryer,
        coordinator: VeSyncDataCoordinator,
        chamber: int,
    ) -> None:
        """Initialize the button."""
        super().__init__(device, coordinator, "send_cook", "send_cook", chamber)

    @override
    async def async_press(self) -> None:
        """Send the cooking mode, temperature and time to the basket."""
        settings = self.coordinator.fryer_cook_settings(self.device, self._chamber)
        # The last poll can be up to a minute old; check the basket as it is now
        try:
            await self.device.update()
        except VeSyncError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="api_response_error"
            ) from err
        if settings.temp_unit != self.device.temp_unit:
            # The fryer changed its unit, so the shown settings start over
            self.coordinator.async_update_listeners()
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="fryer_unit_changed"
            )
        state = self.device.get_chamber_state(self._chamber)
        if state is None or state.cook_status is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fryer_status_unknown"
            )
        # A drawer pulled out during a cook keeps its set values; an empty
        # slot reports the same status without them
        if state.cook_status in FRYER_BUSY_STATUSES or (
            state.cook_status == AirFryerCookStatus.PULL_OUT and state.cook_set_time
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="fryer_basket_busy"
            )
        # ready_start: the fryer shows the cook and waits for its start button
        await self._async_send_command(
            self.device.set_mode_from_recipe(
                cook_recipe(self.device, settings),
                chamber=self._chamber,
                ready_start=True,
            )
        )
        await self.coordinator.async_request_refresh()
