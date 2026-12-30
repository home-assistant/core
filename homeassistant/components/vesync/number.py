"""Support for VeSync numeric entities."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
import logging
from typing import Any, override

from pyvesync.base_devices import VeSyncHumidifier
from pyvesync.base_devices.fryer_base import VeSyncFryer
from pyvesync.base_devices.vesyncbasedevice import VeSyncBaseDevice
from pyvesync.const import (
    AirFryerPresetRecipe,
    AirFryerTempLimits,
    AirFryerTimeLimits,
    TemperatureUnits,
)
from pyvesync.device_container import DeviceContainer

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .common import fryer_chambers, is_air_fryer, is_humidifier
from .const import VS_DISCOVERY
from .coordinator import VesyncConfigEntry, VeSyncDataCoordinator
from .entity import VeSyncBaseEntity, VeSyncFryerBasketEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

# For cooking modes without time limits in pyvesync
DEFAULT_TIME_LIMITS = AirFryerTimeLimits(
    min_seconds=60, max_seconds=24 * 60 * 60, step_seconds=60
)


@dataclass(frozen=True, kw_only=True)
class VeSyncNumberEntityDescription(NumberEntityDescription):
    """Class to describe a Vesync number entity."""

    exists_fn: Callable[[VeSyncHumidifier], bool] = lambda _: True
    value_fn: Callable[[VeSyncHumidifier], float | None]
    native_min_value_fn: Callable[[VeSyncHumidifier], float]
    native_max_value_fn: Callable[[VeSyncHumidifier], float]
    set_value_fn: Callable[[VeSyncHumidifier, float], Awaitable[bool]]


NUMBER_DESCRIPTIONS: list[VeSyncNumberEntityDescription] = [
    VeSyncNumberEntityDescription(
        key="mist_level",
        translation_key="mist_level",
        native_min_value_fn=lambda device: min(device.mist_levels),
        native_max_value_fn=lambda device: max(device.mist_levels),
        native_step=1,
        mode=NumberMode.SLIDER,
        set_value_fn=lambda device, value: device.set_mist_level(int(value)),
        value_fn=lambda device: device.state.mist_virtual_level,
    ),
    VeSyncNumberEntityDescription(
        key="warm_mist_level",
        translation_key="warm_mist_level",
        native_min_value_fn=lambda device: min(device.warm_mist_levels),
        native_max_value_fn=lambda device: max(device.warm_mist_levels),
        native_step=1,
        mode=NumberMode.SLIDER,
        exists_fn=lambda device: device.supports_warm_mist,
        set_value_fn=lambda device, value: device.set_warm_level(int(value)),
        value_fn=lambda device: device.state.warm_mist_level or 0,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: VesyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up number entities."""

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
    """Add number entities."""

    entities: list[NumberEntity] = [
        VeSyncNumberEntity(dev, description, coordinator)
        for dev in devices
        if is_humidifier(dev)
        for description in NUMBER_DESCRIPTIONS
        if description.exists_fn(dev)
    ]
    for dev in devices:
        if is_air_fryer(dev) and dev.cook_modes:
            for chamber in fryer_chambers(dev):
                entities.append(
                    VeSyncFryerCookTempNumberEntity(dev, coordinator, chamber)
                )
                entities.append(
                    VeSyncFryerCookTimeNumberEntity(dev, coordinator, chamber)
                )
    async_add_entities(entities)


class VeSyncNumberEntity(VeSyncBaseEntity[VeSyncHumidifier], NumberEntity):
    """A class to set numeric options on Vesync device."""

    entity_description: VeSyncNumberEntityDescription

    def __init__(
        self,
        device: VeSyncHumidifier,
        description: VeSyncNumberEntityDescription,
        coordinator: VeSyncDataCoordinator,
    ) -> None:
        """Initialize the VeSync number device."""
        super().__init__(device, coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{super().unique_id}-{description.key}"

    @property
    @override
    def native_value(self) -> float | None:
        """Return the value reported by the number."""
        return self.entity_description.value_fn(self.device)

    @property
    @override
    def native_min_value(self) -> float:
        """Return the value reported by the number."""
        return self.entity_description.native_min_value_fn(self.device)

    @property
    @override
    def native_max_value(self) -> float:
        """Return the value reported by the number."""
        return self.entity_description.native_max_value_fn(self.device)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        await self._async_send_command(
            self.entity_description.set_value_fn(self.device, value)
        )
        self.async_write_ha_state()


class VeSyncFryerNumberEntity(NumberEntity, VeSyncFryerBasketEntity):
    """A cook setting to send to one basket of an air fryer."""

    _attr_mode = NumberMode.BOX
    _key: str

    def __init__(
        self,
        device: VeSyncFryer,
        coordinator: VeSyncDataCoordinator,
        chamber: int,
    ) -> None:
        """Initialize the number."""
        super().__init__(device, coordinator, self._key, self._key, chamber)

    @property
    def _recipe(self) -> AirFryerPresetRecipe:
        """Return the recipe selected for the basket."""
        return self.coordinator.fryer_recipe(self.device, self._chamber)

    def _store(self, recipe: AirFryerPresetRecipe) -> None:
        """Store the changed recipe."""
        self.coordinator.set_fryer_recipe(self.device, self._chamber, recipe)


class VeSyncFryerCookTempNumberEntity(VeSyncFryerNumberEntity):
    """Cooking temperature, within the limits of the selected mode."""

    _key = "cook_temp"
    _attr_device_class = NumberDeviceClass.TEMPERATURE

    @property
    def _limits(self) -> AirFryerTempLimits:
        """Return the temperature limits of the selected mode."""
        return self.device.temp_limits(self._recipe.cook_mode)

    @property
    @override
    def native_unit_of_measurement(self) -> str:
        """Return the fryer's temperature unit."""
        if self._recipe.temp_unit == TemperatureUnits.FAHRENHEIT.code:
            return UnitOfTemperature.FAHRENHEIT
        return UnitOfTemperature.CELSIUS

    @property
    @override
    def native_value(self) -> float:
        """Return the selected temperature."""
        return self._recipe.target_temp

    @property
    @override
    def native_min_value(self) -> float:
        """Return the lowest temperature of the selected mode."""
        return self._limits.min_temp

    @property
    @override
    def native_max_value(self) -> float:
        """Return the highest temperature of the selected mode."""
        return self._limits.max_temp

    @property
    @override
    def native_step(self) -> float:
        """Return the temperature step of the selected mode."""
        if self.unit_of_measurement != self.native_unit_of_measurement:
            # Home Assistant converts the value and limits but not the step;
            # setting a value rounds it to the mode's step
            return 1
        return self._limits.step

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Select a temperature, rounded to the step of the selected mode."""
        # The value has decimals when it was converted from another unit
        step = self._limits.step
        temperature = round(value / step) * step
        self._store(replace(self._recipe, target_temp=temperature))


class VeSyncFryerCookTimeNumberEntity(VeSyncFryerNumberEntity):
    """Cooking time in minutes, within the limits of the selected mode."""

    _key = "cook_time"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    @property
    def _limits(self) -> AirFryerTimeLimits:
        """Return the time limits of the selected mode."""
        mode = self.device.get_cook_mode(self._recipe.cook_mode)
        if mode is None or mode.time_limits is None:
            return DEFAULT_TIME_LIMITS
        return mode.time_limits

    @property
    @override
    def native_value(self) -> float:
        """Return the selected time."""
        return self._recipe.cook_time // 60

    @property
    @override
    def native_min_value(self) -> float:
        """Return the shortest time of the selected mode."""
        return self._limits.min_seconds // 60

    @property
    @override
    def native_max_value(self) -> float:
        """Return the longest time of the selected mode."""
        return self._limits.max_seconds // 60

    @property
    @override
    def native_step(self) -> float:
        """Return the time step of the selected mode."""
        return self._limits.step_seconds // 60

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Select a time, rounded to the step of the selected mode."""
        limits = self._limits
        steps = round((value * 60 - limits.min_seconds) / limits.step_seconds)
        cook_time = limits.min_seconds + steps * limits.step_seconds
        self._store(replace(self._recipe, cook_time=cook_time))
