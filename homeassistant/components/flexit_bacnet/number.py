"""The Flexit Nordic (BACnet) integration."""

import asyncio.exceptions
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from flexit_bacnet import FlexitBACnet
from flexit_bacnet.bacnet import DecodingError

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import FlexitConfigEntry, FlexitCoordinator
from .entity import FlexitEntity

_MAX_FAN_SETPOINT = 100
_MIN_FAN_SETPOINT = 30

_MAX_RUNTIME_DURATION = 360
_MIN_RUNTIME_DURATION = 1

_MAX_FREE_COOLING_DIFFERENCE = 10
_MIN_FREE_COOLING_DIFFERENCE = 0
_FREE_COOLING_DIFFERENCE_STEP = 0.5


@dataclass(kw_only=True, frozen=True)
class FlexitNumberEntityDescription(NumberEntityDescription):
    """Describes a Flexit number entity."""

    native_value_fn: Callable[[FlexitBACnet], float | None]
    native_max_value_fn: Callable[[FlexitBACnet], float | None]
    native_min_value_fn: Callable[[FlexitBACnet], float | None]
    set_native_value_fn: Callable[[FlexitBACnet], Callable[[Any], Awaitable[None]]]
    convert_fn: Callable[[float], float] = int
    exists_fn: Callable[[FlexitBACnet], bool] = lambda _: True


def _setting(
    key: str,
    value_fn: Callable[[FlexitBACnet], float | None],
    set_value_fn: Callable[[FlexitBACnet], Callable[[Any], Awaitable[None]]],
    min_value: float,
    max_value: float,
    step: float,
    **kwargs: Any,
) -> FlexitNumberEntityDescription:
    """Describe an installer setting with fixed limits, created only if supported."""
    return FlexitNumberEntityDescription(
        key=key,
        translation_key=key,
        entity_category=EntityCategory.CONFIG,
        mode=NumberMode.BOX,
        native_step=step,
        native_value_fn=value_fn,
        set_native_value_fn=set_value_fn,
        native_min_value_fn=lambda _: min_value,
        native_max_value_fn=lambda _: max_value,
        convert_fn=float if step < 1 else int,
        exists_fn=lambda data: value_fn(data) is not None,
        **kwargs,
    )


def _offset(value: float | None, offset: float) -> float | None:
    """Return the value moved by the offset, or None if the value is missing."""
    return None if value is None else value + offset


def _has_free_cooling_differences(device: FlexitBACnet) -> bool:
    """Return whether both differences are reported, as they limit each other."""
    return (
        device.free_cooling_dt_enable_start is not None
        and device.free_cooling_dt_disable is not None
    )


# Setpoints for Away, Home and High are dependent of each
# other. Fireplace and Cooker Hood
# have setpoints between 0 (MIN_FAN_SETPOINT) and 100 (MAX_FAN_SETPOINT).
# See the table below for all the setpoints.
#
# | Mode        | Setpoint | Min                   | Max                   |
# |:------------|----------|:----------------------|:----------------------|
# | HOME        | Supply   | AWAY Supply setpoint  | 100                   |
# | HOME        | Extract  | AWAY Extract setpoint | 100                   |
# | AWAY        | Supply   | 30                    | HOME Supply setpoint  |
# | AWAY        | Extract  | 30                    | HOME Extract setpoint |
# | HIGH        | Supply   | HOME Supply setpoint  | 100                   |
# | HIGH        | Extract  | HOME Extract setpoint | 100                   |
# | COOKER_HOOD | Supply   | 30                    | 100                   |
# | COOKER_HOOD | Extract  | 30                    | 100                   |
# | FIREPLACE   | Supply   | 30                    | 100                   |
# | FIREPLACE   | Extract  | 30                    | 100                   |


NUMBERS: tuple[FlexitNumberEntityDescription, ...] = (
    FlexitNumberEntityDescription(
        key="away_extract_fan_setpoint",
        translation_key="away_extract_fan_setpoint",
        device_class=NumberDeviceClass.POWER_FACTOR,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fan_setpoint_extract_air_away,
        set_native_value_fn=lambda device: device.set_fan_setpoint_extract_air_away,
        native_unit_of_measurement=PERCENTAGE,
        native_max_value_fn=lambda device: device.fan_setpoint_extract_air_home,
        native_min_value_fn=lambda _: _MIN_FAN_SETPOINT,
    ),
    FlexitNumberEntityDescription(
        key="away_supply_fan_setpoint",
        translation_key="away_supply_fan_setpoint",
        device_class=NumberDeviceClass.POWER_FACTOR,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fan_setpoint_supply_air_away,
        set_native_value_fn=lambda device: device.set_fan_setpoint_supply_air_away,
        native_unit_of_measurement=PERCENTAGE,
        native_max_value_fn=lambda device: device.fan_setpoint_supply_air_home,
        native_min_value_fn=lambda _: _MIN_FAN_SETPOINT,
    ),
    FlexitNumberEntityDescription(
        key="cooker_hood_extract_fan_setpoint",
        translation_key="cooker_hood_extract_fan_setpoint",
        device_class=NumberDeviceClass.POWER_FACTOR,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fan_setpoint_extract_air_cooker,
        set_native_value_fn=lambda device: device.set_fan_setpoint_extract_air_cooker,
        native_unit_of_measurement=PERCENTAGE,
        native_max_value_fn=lambda _: _MAX_FAN_SETPOINT,
        native_min_value_fn=lambda _: _MIN_FAN_SETPOINT,
    ),
    FlexitNumberEntityDescription(
        key="cooker_hood_supply_fan_setpoint",
        translation_key="cooker_hood_supply_fan_setpoint",
        device_class=NumberDeviceClass.POWER_FACTOR,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fan_setpoint_supply_air_cooker,
        set_native_value_fn=lambda device: device.set_fan_setpoint_supply_air_cooker,
        native_unit_of_measurement=PERCENTAGE,
        native_max_value_fn=lambda _: _MAX_FAN_SETPOINT,
        native_min_value_fn=lambda _: _MIN_FAN_SETPOINT,
    ),
    FlexitNumberEntityDescription(
        key="fireplace_extract_fan_setpoint",
        translation_key="fireplace_extract_fan_setpoint",
        device_class=NumberDeviceClass.POWER_FACTOR,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fan_setpoint_extract_air_fire,
        set_native_value_fn=lambda device: device.set_fan_setpoint_extract_air_fire,
        native_unit_of_measurement=PERCENTAGE,
        native_max_value_fn=lambda _: _MAX_FAN_SETPOINT,
        native_min_value_fn=lambda _: _MIN_FAN_SETPOINT,
    ),
    FlexitNumberEntityDescription(
        key="fireplace_supply_fan_setpoint",
        translation_key="fireplace_supply_fan_setpoint",
        device_class=NumberDeviceClass.POWER_FACTOR,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fan_setpoint_supply_air_fire,
        set_native_value_fn=lambda device: device.set_fan_setpoint_supply_air_fire,
        native_unit_of_measurement=PERCENTAGE,
        native_max_value_fn=lambda _: _MAX_FAN_SETPOINT,
        native_min_value_fn=lambda _: _MIN_FAN_SETPOINT,
    ),
    FlexitNumberEntityDescription(
        key="high_extract_fan_setpoint",
        translation_key="high_extract_fan_setpoint",
        device_class=NumberDeviceClass.POWER_FACTOR,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fan_setpoint_extract_air_high,
        set_native_value_fn=lambda device: device.set_fan_setpoint_extract_air_high,
        native_unit_of_measurement=PERCENTAGE,
        native_max_value_fn=lambda _: _MAX_FAN_SETPOINT,
        native_min_value_fn=lambda device: device.fan_setpoint_extract_air_home,
    ),
    FlexitNumberEntityDescription(
        key="high_supply_fan_setpoint",
        translation_key="high_supply_fan_setpoint",
        device_class=NumberDeviceClass.POWER_FACTOR,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fan_setpoint_supply_air_high,
        set_native_value_fn=lambda device: device.set_fan_setpoint_supply_air_high,
        native_unit_of_measurement=PERCENTAGE,
        native_max_value_fn=lambda _: _MAX_FAN_SETPOINT,
        native_min_value_fn=lambda device: device.fan_setpoint_supply_air_home,
    ),
    FlexitNumberEntityDescription(
        key="home_extract_fan_setpoint",
        translation_key="home_extract_fan_setpoint",
        device_class=NumberDeviceClass.POWER_FACTOR,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fan_setpoint_extract_air_home,
        set_native_value_fn=lambda device: device.set_fan_setpoint_extract_air_home,
        native_unit_of_measurement=PERCENTAGE,
        native_max_value_fn=lambda _: _MAX_FAN_SETPOINT,
        native_min_value_fn=lambda device: device.fan_setpoint_extract_air_away,
    ),
    FlexitNumberEntityDescription(
        key="home_supply_fan_setpoint",
        translation_key="home_supply_fan_setpoint",
        device_class=NumberDeviceClass.POWER_FACTOR,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fan_setpoint_supply_air_home,
        set_native_value_fn=lambda device: device.set_fan_setpoint_supply_air_home,
        native_unit_of_measurement=PERCENTAGE,
        native_max_value_fn=lambda _: _MAX_FAN_SETPOINT,
        native_min_value_fn=lambda device: device.fan_setpoint_supply_air_away,
    ),
    FlexitNumberEntityDescription(
        key="fireplace_mode_runtime",
        translation_key="fireplace_mode_runtime",
        device_class=NumberDeviceClass.DURATION,
        native_step=1,
        mode=NumberMode.SLIDER,
        native_value_fn=lambda device: device.fireplace_mode_runtime,
        set_native_value_fn=lambda device: device.set_fireplace_mode_runtime,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        native_max_value_fn=lambda _: _MAX_RUNTIME_DURATION,
        native_min_value_fn=lambda _: _MIN_RUNTIME_DURATION,
    ),
    _setting(
        "humidity_setpoint_home",
        lambda data: data.humidity_setpoint_home,
        lambda data: data.set_humidity_setpoint_home,
        30,
        100,
        1,
        device_class=NumberDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
    ),
    _setting(
        "humidity_setpoint_away",
        lambda data: data.humidity_setpoint_away,
        lambda data: data.set_humidity_setpoint_away,
        30,
        100,
        1,
        device_class=NumberDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
    ),
    _setting(
        "humidity_setpoint_high",
        lambda data: data.humidity_setpoint_high,
        lambda data: data.set_humidity_setpoint_high,
        30,
        100,
        1,
        device_class=NumberDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
    ),
    _setting(
        "dehumidification_slope_switch_on",
        lambda data: data.dehumidification_slope_switch_on,
        lambda data: data.set_dehumidification_slope_switch_on,
        0.6,
        10,
        0.1,
    ),
    _setting(
        "dehumidification_slope_switch_off",
        lambda data: data.dehumidification_slope_switch_off,
        lambda data: data.set_dehumidification_slope_switch_off,
        -10,
        -0.3,
        0.1,
    ),
    _setting(
        "dehumidification_slope_on_delay",
        lambda data: data.dehumidification_slope_on_delay,
        lambda data: data.set_dehumidification_slope_on_delay,
        0,
        3600,
        1,
        # Not shown in Flexit GO; factory setting 600 s.
        entity_registry_enabled_default=False,
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
    ),
    _setting(
        "dehumidification_switch_off_delay",
        lambda data: data.dehumidification_switch_off_delay,
        lambda data: data.set_dehumidification_switch_off_delay,
        0,
        120,
        1,
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
    ),
    _setting(
        "dehumidification_max_runtime",
        lambda data: data.dehumidification_max_runtime,
        lambda data: data.set_dehumidification_max_runtime,
        60,
        600,
        1,
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
    ),
    _setting(
        "free_cooling_extract_air_setpoint",
        lambda data: data.free_cooling_extract_temp_setpoint,
        lambda data: data.set_free_cooling_extract_temp_setpoint,
        10,
        30,
        0.5,
        device_class=NumberDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    ),
    _setting(
        "free_cooling_outside_air_limit",
        lambda data: data.free_cooling_outside_temp_limit,
        lambda data: data.set_free_cooling_outside_temp_limit,
        10,
        30,
        0.5,
        device_class=NumberDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    ),
    # Free cooling has to start at a larger difference than it stops at.
    FlexitNumberEntityDescription(
        key="free_cooling_start_difference",
        translation_key="free_cooling_start_difference",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        native_step=_FREE_COOLING_DIFFERENCE_STEP,
        mode=NumberMode.BOX,
        native_value_fn=lambda device: device.free_cooling_dt_enable_start,
        set_native_value_fn=lambda device: device.set_free_cooling_dt_enable_start,
        native_unit_of_measurement=UnitOfTemperature.KELVIN,
        native_max_value_fn=lambda _: _MAX_FREE_COOLING_DIFFERENCE,
        native_min_value_fn=lambda device: _offset(
            device.free_cooling_dt_disable, _FREE_COOLING_DIFFERENCE_STEP
        ),
        convert_fn=float,
        exists_fn=_has_free_cooling_differences,
    ),
    FlexitNumberEntityDescription(
        key="free_cooling_stop_difference",
        translation_key="free_cooling_stop_difference",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        native_step=_FREE_COOLING_DIFFERENCE_STEP,
        mode=NumberMode.BOX,
        native_value_fn=lambda device: device.free_cooling_dt_disable,
        set_native_value_fn=lambda device: device.set_free_cooling_dt_disable,
        native_unit_of_measurement=UnitOfTemperature.KELVIN,
        native_max_value_fn=lambda device: _offset(
            device.free_cooling_dt_enable_start, -_FREE_COOLING_DIFFERENCE_STEP
        ),
        native_min_value_fn=lambda _: _MIN_FREE_COOLING_DIFFERENCE,
        convert_fn=float,
        exists_fn=_has_free_cooling_differences,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: FlexitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Flexit (bacnet) number from a config entry."""
    coordinator = config_entry.runtime_data

    async_add_entities(
        FlexitNumber(coordinator, description)
        for description in NUMBERS
        if description.exists_fn(coordinator.data)
    )


PARALLEL_UPDATES = 1


class FlexitNumber(FlexitEntity, NumberEntity):
    """Representation of a Flexit Number."""

    entity_description: FlexitNumberEntityDescription

    def __init__(
        self,
        coordinator: FlexitCoordinator,
        entity_description: FlexitNumberEntityDescription,
    ) -> None:
        """Initialize Flexit (bacnet) number."""
        super().__init__(coordinator)

        self.entity_description = entity_description
        self._attr_unique_id = (
            f"{coordinator.device.serial_number}-{entity_description.key}"
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether the value and its limits are available."""
        return (
            super().available
            and self.native_value is not None
            and self.entity_description.native_min_value_fn(self.coordinator.device)
            is not None
            and self.entity_description.native_max_value_fn(self.coordinator.device)
            is not None
        )

    @property
    @override
    def native_value(self) -> float | None:
        """Return the state of the number."""
        return self.entity_description.native_value_fn(self.coordinator.device)

    @property
    @override
    def native_max_value(self) -> float:
        """Return the native max value of the number."""
        if (
            value := self.entity_description.native_max_value_fn(
                self.coordinator.device
            )
        ) is None:
            return super().native_max_value
        return value

    @property
    @override
    def native_min_value(self) -> float:
        """Return the native min value of the number."""
        if (
            value := self.entity_description.native_min_value_fn(
                self.coordinator.device
            )
        ) is None:
            return super().native_min_value
        return value

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        set_native_value_fn = self.entity_description.set_native_value_fn(
            self.coordinator.device
        )
        try:
            await set_native_value_fn(self.entity_description.convert_fn(value))
        except (asyncio.exceptions.TimeoutError, ConnectionError, DecodingError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_value_error",
                translation_placeholders={
                    "value": str(value),
                },
            ) from exc
        finally:
            await self.coordinator.async_refresh()
