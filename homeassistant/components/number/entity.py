"""Base entity for the Number platform."""

from collections.abc import Callable
from contextlib import suppress
import dataclasses
import logging
from math import ceil, floor, isclose, log10, remainder
from typing import TYPE_CHECKING, Any, Self, final, override

from propcache.api import cached_property

from homeassistant.const import CONF_UNIT_OF_MEASUREMENT, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .const import (
    AMBIGUOUS_UNITS,
    DEFAULT_MAX_VALUE,
    DEFAULT_MIN_VALUE,
    DEFAULT_STEP,
    DEVICE_CLASS_UNITS,
    DOMAIN,
    UNIT_CONVERTERS,
    NumberDeviceClass,
    NumberEntityCapabilityAttribute,
    NumberMode,
)

_LOGGER = logging.getLogger(__package__)


class NumberEntityDescription(EntityDescription, frozen_or_thawed=True):
    """A class that describes number entities."""

    device_class: NumberDeviceClass | None = None
    mode: NumberMode | None = None
    native_max_value: float | None = None
    native_min_value: float | None = None
    native_step: float | None = None
    native_unit_of_measurement: str | None = None
    unit_of_measurement: None = None  # Type override, use native_unit_of_measurement


def ceil_decimal(value: float, precision: float = 0) -> float:
    """Return the ceiling of f with d decimals.

    This is a simple implementation which ignores floating point inexactness.
    """
    factor = 10**precision
    return ceil(value * factor) / factor


def floor_decimal(value: float, precision: float = 0) -> float:
    """Return the floor of f with d decimals.

    This is a simple implementation which ignores floating point inexactness.
    """
    factor = 10**precision
    return floor(value * factor) / factor


def _drop_noise(value: float) -> float:
    """Drop floating point noise, like in 2.2 * 100 = 220.00000000000003.

    Returns the nearest whole number, or else the number with 12 digits, if only
    noise separates the value from it.
    """
    for rounded in (float(f"{value:.0f}"), float(f"{value:.12g}")):
        # A unit conversion is off by less than 1e-15
        if isclose(rounded, value, rel_tol=2e-15):
            return rounded
    return value


CACHED_PROPERTIES_WITH_ATTR_ = {
    "device_class",
    "native_max_value",
    "native_min_value",
    "native_step",
    "mode",
    "native_unit_of_measurement",
    "native_value",
}


class NumberEntity(Entity, cached_properties=CACHED_PROPERTIES_WITH_ATTR_):
    """Representation of a Number entity."""

    _entity_component_unrecorded_attributes = frozenset(
        {
            NumberEntityCapabilityAttribute.MIN,
            NumberEntityCapabilityAttribute.MAX,
            NumberEntityCapabilityAttribute.STEP,
            NumberEntityCapabilityAttribute.MODE,
        }
    )

    entity_description: NumberEntityDescription
    _attr_device_class: NumberDeviceClass | None
    _attr_mode: NumberMode
    _attr_state: None = None
    _attr_unit_of_measurement: None  # Subclasses of NumberEntity should not set this
    _attr_native_max_value: float
    _attr_native_min_value: float
    _attr_native_step: float
    _attr_native_unit_of_measurement: str | None
    _attr_native_value: float | None = None
    _invalid_unit_of_measurement_reported = False
    _number_option_unit_of_measurement: str | None = None

    @override
    async def async_internal_added_to_hass(self) -> None:
        """Call when the number entity is added to hass."""
        await super().async_internal_added_to_hass()
        if not self.registry_entry:
            return
        self.async_registry_entry_updated()

    @property
    @override
    def capability_attributes(self) -> dict[str, Any]:
        """Return capability attributes."""
        device_class = self.device_class
        min_value = self._convert_to_state_value(
            self.native_min_value, floor_decimal, device_class
        )
        max_value = self._convert_to_state_value(
            self.native_max_value, ceil_decimal, device_class
        )
        if self.native_step and (ratio := self._get_state_ratio(device_class)):
            # Sliders count their steps from the shown min, so it is not rounded.
            # The rounded one is still accepted.
            min_value = max(min_value, _drop_noise(self.native_min_value * ratio))
        return {
            NumberEntityCapabilityAttribute.MIN: min_value,
            NumberEntityCapabilityAttribute.MAX: max_value,
            NumberEntityCapabilityAttribute.STEP: self._calculate_step(
                min_value, max_value, device_class
            ),
            NumberEntityCapabilityAttribute.MODE: self.mode,
        }

    @override
    def _default_to_device_class_name(self) -> bool:
        """Return True if an unnamed entity should be named by its device class.

        For numbers this is True if the entity has a device class.
        """
        return self.device_class is not None

    @cached_property
    @override
    def device_class(self) -> NumberDeviceClass | None:
        """Return the class of this entity."""
        if hasattr(self, "_attr_device_class"):
            return self._attr_device_class
        if hasattr(self, "entity_description"):
            return self.entity_description.device_class
        return None

    @cached_property
    def native_min_value(self) -> float:
        """Return the minimum value."""
        if hasattr(self, "_attr_native_min_value"):
            return self._attr_native_min_value
        if (
            hasattr(self, "entity_description")
            and self.entity_description.native_min_value is not None
        ):
            return self.entity_description.native_min_value
        return DEFAULT_MIN_VALUE

    @property
    @final
    def min_value(self) -> float:
        """Return the minimum value."""
        return self._convert_to_state_value(
            self.native_min_value, floor_decimal, self.device_class
        )

    @cached_property
    def native_max_value(self) -> float:
        """Return the maximum value."""
        if hasattr(self, "_attr_native_max_value"):
            return self._attr_native_max_value
        if (
            hasattr(self, "entity_description")
            and self.entity_description.native_max_value is not None
        ):
            return self.entity_description.native_max_value
        return DEFAULT_MAX_VALUE

    @property
    @final
    def max_value(self) -> float:
        """Return the maximum value."""
        return self._convert_to_state_value(
            self.native_max_value, ceil_decimal, self.device_class
        )

    @cached_property
    def native_step(self) -> float | None:
        """Return the increment/decrement step."""
        if hasattr(self, "_attr_native_step"):
            return self._attr_native_step
        if (
            hasattr(self, "entity_description")
            and self.entity_description.native_step is not None
        ):
            return self.entity_description.native_step
        return None

    @property
    @final
    def step(self) -> float:
        """Return the increment/decrement step."""
        return self._calculate_step(self.min_value, self.max_value, self.device_class)

    def _calculate_step(
        self,
        min_value: float,
        max_value: float,
        device_class: NumberDeviceClass | None,
    ) -> float:
        """Return the increment/decrement step."""
        if (native_step := self.native_step) is not None:
            if (ratio := self._get_state_ratio(device_class)) is None:
                return native_step
            return _drop_noise(native_step * ratio)
        step = DEFAULT_STEP
        value_range = abs(max_value - min_value)
        if value_range != 0:
            while value_range <= step:
                step /= 10.0
        return step

    @cached_property
    def mode(self) -> NumberMode:
        """Return the mode of the entity."""
        if hasattr(self, "_attr_mode"):
            return self._attr_mode
        if (
            hasattr(self, "entity_description")
            and self.entity_description.mode is not None
        ):
            return self.entity_description.mode
        return NumberMode.AUTO

    @property
    @final
    @override
    def state(self) -> float | None:
        """Return the entity state."""
        if not self._invalid_unit_of_measurement_reported:
            self._validate_unit_of_measurement()
        return self.value

    def _validate_unit_of_measurement(self) -> None:
        """Warn once if the native unit is not valid for the device class."""
        if (
            (device_class := self.device_class) is None
            or (units := DEVICE_CLASS_UNITS.get(device_class)) is None
            or (native_unit_of_measurement := self.__native_unit_of_measurement_compat)
            in units
        ):
            return

        self._invalid_unit_of_measurement_reported = True
        # This should raise in Home Assistant Core 2027.5
        _LOGGER.warning(
            (
                "Entity %s (%s) is using native unit of measurement '%s' which "
                "is not a valid unit for the device class ('%s') it is using; "
                "expected one of %s. This will stop working in Home Assistant "
                "2027.5. Please update your configuration if your entity is "
                "manually configured, otherwise %s"
            ),
            self.entity_id,
            type(self),
            native_unit_of_measurement,
            device_class,
            sorted(str(unit) if unit else "no unit of measurement" for unit in units),
            self._suggest_report_issue(),
        )

    @cached_property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of measurement of the entity, if any."""
        if hasattr(self, "_attr_native_unit_of_measurement"):
            return self._attr_native_unit_of_measurement
        if hasattr(self, "entity_description"):
            return self.entity_description.native_unit_of_measurement
        return None

    @final
    @property
    def __native_unit_of_measurement_compat(self) -> str | None:
        """Handle wrong character coding in unit provided by integrations.

        NumberEntity should read the number's native unit through this property instead
        of through native_unit_of_measurement.
        """
        native_unit_of_measurement = self.native_unit_of_measurement
        return AMBIGUOUS_UNITS.get(
            native_unit_of_measurement, native_unit_of_measurement
        )

    @property
    @final
    @override
    def unit_of_measurement(self) -> str | None:
        """Return the unit of measurement of the entity, after unit conversion."""
        if self._number_option_unit_of_measurement:
            return self._number_option_unit_of_measurement

        native_unit_of_measurement = self.__native_unit_of_measurement_compat
        # device_class is checked after native_unit_of_measurement since most
        # of the time we can avoid the device_class check
        if (
            native_unit_of_measurement
            in (UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT)
            and self.device_class == NumberDeviceClass.TEMPERATURE
        ):
            return self.hass.config.units.temperature_unit

        if (translation_key := self._unit_of_measurement_translation_key) and (
            unit_of_measurement
            := self.platform_data.default_language_platform_translations.get(
                translation_key
            )
        ):
            if native_unit_of_measurement is not None:
                raise ValueError(
                    f"Number entity {type(self)} from integration"
                    f" '{self.platform.platform_name}' has a"
                    " translation key for unit_of_measurement"
                    f" '{unit_of_measurement}', but also has a"
                    " native_unit_of_measurement"
                    f" '{native_unit_of_measurement}'"
                )
            return unit_of_measurement

        return native_unit_of_measurement

    @property
    @final
    @override
    def internal_original_unit_of_measurement(self) -> str | None:
        """Return the unit of measurement before unit conversion."""
        if (
            native_unit_of_measurement := self.__native_unit_of_measurement_compat
        ) is not None:
            return native_unit_of_measurement

        if (translation_key := self._unit_of_measurement_translation_key) is not None:
            return self.platform_data.default_language_platform_translations.get(
                translation_key
            )

        return None

    @cached_property
    def native_value(self) -> float | None:
        """Return the value reported by the number."""
        return self._attr_native_value

    @property
    @final
    def value(self) -> float | None:
        """Return the entity value to represent the entity state."""
        if (native_value := self.native_value) is None:
            return native_value
        return self._convert_to_state_value(native_value, round, self.device_class)

    def set_native_value(self, value: float) -> None:
        """Set new value."""
        raise NotImplementedError

    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        await self.hass.async_add_executor_job(self.set_native_value, value)

    def _convert_to_state_value(
        self,
        value: float,
        method: Callable[[float, int], float],
        device_class: NumberDeviceClass | None,
    ) -> float:
        """Convert a value in the number's native unit to the configured unit."""
        # device_class is checked first since most of the time we can avoid
        # the unit conversion
        if device_class not in UNIT_CONVERTERS:
            return value

        native_unit_of_measurement = self.__native_unit_of_measurement_compat
        unit_of_measurement = self.unit_of_measurement
        if native_unit_of_measurement != unit_of_measurement:
            if TYPE_CHECKING:
                assert native_unit_of_measurement
                assert unit_of_measurement

            value_s = str(value)
            prec = len(value_s) - value_s.index(".") - 1 if "." in value_s else 0
            # Min and max stay coarse, so a max of 360 days can be set as 52 weeks
            if (
                method is round
                and (native_step := self.native_step or 0) > 0
                and (ratio := self._get_state_ratio(device_class))
            ):
                # Round to a quarter of a step or less, so no step is rounded away
                prec = max(prec, ceil(log10(4 / (native_step * ratio))))

            # Suppress ValueError (Could not convert value to float)
            with suppress(ValueError):
                value_new: float = UNIT_CONVERTERS[device_class].converter_factory(
                    native_unit_of_measurement,
                    unit_of_measurement,
                )(value)

                # Round to the wanted precision
                return method(value_new, prec)

        return value

    def _get_state_ratio(self, device_class: NumberDeviceClass | None) -> float | None:
        """Return the factor to convert from the native to the configured unit.

        Returns None if both units are the same or the conversion is not a plain
        multiplication, like between °C and °F.
        """
        # device_class is checked first since most of the time we can avoid
        # the unit conversion
        if device_class not in UNIT_CONVERTERS:
            return None

        native_unit_of_measurement = self.__native_unit_of_measurement_compat
        unit_of_measurement = self.unit_of_measurement
        converter = UNIT_CONVERTERS[device_class]
        if (
            native_unit_of_measurement == unit_of_measurement
            or not converter.is_proportional(
                native_unit_of_measurement, unit_of_measurement
            )
        ):
            return None

        return converter.get_unit_ratio(unit_of_measurement, native_unit_of_measurement)

    def convert_to_native_value(self, value: float) -> float:
        """Convert a value to the number's native unit."""
        # device_class is checked first since most of the time we can avoid
        # the unit conversion
        if value is None or (device_class := self.device_class) not in UNIT_CONVERTERS:
            return value

        native_unit_of_measurement = self.__native_unit_of_measurement_compat
        unit_of_measurement = self.unit_of_measurement
        if native_unit_of_measurement != unit_of_measurement:
            if TYPE_CHECKING:
                assert native_unit_of_measurement
                assert unit_of_measurement

            native_value: float = UNIT_CONVERTERS[device_class].converter_factory(
                unit_of_measurement,
                native_unit_of_measurement,
            )(value)
            # Other conversions, like between °C and °F, are left as they are
            if not self._get_state_ratio(device_class):
                return native_value

            native_value = _drop_noise(native_value)
            if (native_step := self.native_step or 0) > 0:
                # The state is rounded: 3660 s is shown as 1.017 h, which is 3661.2 s.
                # Browsers send up to 15 digits, like 1.14285714285714 weeks for 8 days.
                # Set the nearest multiple of the step in both cases.
                offset = remainder(native_value, native_step)
                nearest = _drop_noise(native_value - offset)
                if abs(offset) < native_step / 1e6 or (
                    value == self._convert_to_state_value(nearest, round, device_class)
                ):
                    return nearest
            return native_value

        return value

    @callback
    @override
    def async_registry_entry_updated(self) -> None:
        """Run when the entity registry entry has been updated."""
        if TYPE_CHECKING:
            assert self.registry_entry
        if (
            (number_options := self.registry_entry.options.get(DOMAIN))
            and (custom_unit := number_options.get(CONF_UNIT_OF_MEASUREMENT))
            and (device_class := self.device_class) in UNIT_CONVERTERS
            and self.__native_unit_of_measurement_compat
            in UNIT_CONVERTERS[device_class].VALID_UNITS
            and custom_unit in UNIT_CONVERTERS[device_class].VALID_UNITS
        ):
            self._number_option_unit_of_measurement = custom_unit
            return

        self._number_option_unit_of_measurement = None


@dataclasses.dataclass
class NumberExtraStoredData(ExtraStoredData):
    """Object to hold extra stored data."""

    native_max_value: float | None
    native_min_value: float | None
    native_step: float | None
    native_unit_of_measurement: str | None
    native_value: float | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the number data."""
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize a stored number state from a dict."""
        try:
            return cls(
                restored["native_max_value"],
                restored["native_min_value"],
                restored["native_step"],
                restored["native_unit_of_measurement"],
                restored["native_value"],
            )
        except KeyError:
            return None


class RestoreNumber(NumberEntity, RestoreEntity):
    """Mixin class for restoring previous number state."""

    @property
    @override
    def extra_restore_state_data(self) -> NumberExtraStoredData:
        """Return number specific state data to be restored."""
        return NumberExtraStoredData(
            self.native_max_value,
            self.native_min_value,
            self.native_step,
            self.native_unit_of_measurement,
            self.native_value,
        )

    async def async_get_last_number_data(self) -> NumberExtraStoredData | None:
        """Restore native_*."""
        if (restored_last_extra_data := await self.async_get_last_extra_data()) is None:
            return None
        return NumberExtraStoredData.from_dict(restored_last_extra_data.as_dict())
