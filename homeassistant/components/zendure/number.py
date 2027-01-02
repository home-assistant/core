"""Number platform for Zendure devices."""

from collections.abc import Mapping
import math
from typing import override

from zendure import ControlDescription, PropertyValue
from zendure.catalog import control

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfPower
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import ZendureConfigEntry, ZendureDataUpdateCoordinator
from .entity import ZendureEntity

PARALLEL_UPDATES = 1

NUMBERS: tuple[NumberEntityDescription, ...] = (
    NumberEntityDescription(
        key="outputLimit",
        translation_key="output_limit",
        device_class=NumberDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        native_step=1,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
    ),
    NumberEntityDescription(
        key="inputLimit",
        translation_key="input_limit",
        device_class=NumberDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        native_step=1,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
    ),
    NumberEntityDescription(
        key="socSet",
        translation_key="charge_limit",
        device_class=NumberDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        mode=NumberMode.SLIDER,
        entity_category=EntityCategory.CONFIG,
    ),
)


def _extract_upper_bound(
    properties: Mapping[str, PropertyValue],
    limits: ControlDescription,
) -> float | None:
    """Return the upper bound for a control, if known."""
    if (source := limits.max_source_key) is not None:
        bound = properties.get(source)
        if isinstance(bound, int | float) and not isinstance(bound, bool):
            return float(bound)
        return None
    return limits.native_max


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZendureConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Zendure numbers based on a config entry."""
    coordinator = entry.runtime_data
    reported = coordinator.data.properties
    async_add_entities(
        ZendureNumberEntity(coordinator, description, limits, upper_bound)
        for description in NUMBERS
        if description.key in reported
        and (limits := control(description.key)) is not None
        and (upper_bound := _extract_upper_bound(reported, limits)) is not None
    )


class ZendureNumberEntity(ZendureEntity, NumberEntity):
    """A writable numeric setting of the Zendure device."""

    def __init__(
        self,
        coordinator: ZendureDataUpdateCoordinator,
        description: NumberEntityDescription,
        limits: ControlDescription,
        upper_bound: float,
    ) -> None:
        """Initialize the number."""
        super().__init__(coordinator, description)
        self._limits = limits
        self._last_upper_bound = upper_bound
        if limits.native_min is not None:
            self._attr_native_min_value = limits.native_min
        if limits.step is not None:
            self._attr_native_step = limits.step

    @property
    def _upper_bound(self) -> float | None:
        """Return the current upper bound, if known."""
        return _extract_upper_bound(self.coordinator.data.properties, self._limits)

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Remember the latest reported upper bound."""
        if (bound := self._upper_bound) is not None:
            self._last_upper_bound = bound
        super()._handle_coordinator_update()

    @property
    @override
    def native_max_value(self) -> float:
        """Return the maximum the device currently accepts."""
        return self._last_upper_bound

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current setting."""
        if self._upper_bound is None:
            return None
        value = self.raw_value
        if isinstance(value, int | float) and not isinstance(value, bool):
            return float(value)
        return None

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Change the setting."""
        rounded = round(value) if math.isfinite(value) else None
        if rounded is None or not math.isclose(
            value, rounded, rel_tol=0.0, abs_tol=1e-9
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_value",
            )
        await self.coordinator.async_set(self.entity_description.key, rounded)
