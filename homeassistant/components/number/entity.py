"""Base entity for the Number platform."""

from collections.abc import Callable
from contextlib import suppress
import dataclasses
from decimal import Decimal
import logging
from math import ceil, floor, log10
from typing import TYPE_CHECKING, Any, Self, final, override

from propcache.api import cached_property

from homeassistant.const import CONF_UNIT_OF_MEASUREMENT, UnitOfSpeed, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util.unit_conversion import TemperatureDeltaConverter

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


def _decimals(value: float) -> int:
    """Return the number of decimals of a value."""
    return max(0, -int(Decimal(str(value)).normalize().as_tuple().exponent))


def _round_step(native_step: float, step: float) -> float:
    """Round a converted step.

    Round to the decimals of the native step, so 5 °F becomes 3 °C and not
    2.7777777777777777, but keep one significant digit, so 1 Wh becomes
    0.001 kWh and not 0.
    """
    return round(step, max(_decimals(native_step), -floor(log10(abs(step)))))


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
        precision = self._state_precision()
        min_value = self._convert_to_state_value(
            self.native_min_value, floor_decimal, device_class, precision
        )
        max_value = self._convert_to_state_value(
            self.native_max_value, ceil_decimal, device_class, precision
        )
        return {
            NumberEntityCapabilityAttribute.MIN: min_value,
            NumberEntityCapabilityAttribute.MAX: max_value,
            NumberEntityCapabilityAttribute.STEP: self._calculate_step(
                min_value, max_value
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
            self.native_min_value,
            floor_decimal,
            self.device_class,
            self._state_precision(),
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
            self.native_max_value,
            ceil_decimal,
            self.device_class,
            self._state_precision(),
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
        return self._calculate_step(self.min_value, self.max_value)

    def _calculate_step(self, min_value: float, max_value: float) -> float:
        """Return the increment/decrement step."""
        if (native_step := self.native_step) is not None and (
            step := self._convert_step(native_step)
        ) is not None:
            return step
        step = DEFAULT_STEP
        value_range = abs(max_value - min_value)
        if value_range != 0:
            while value_range <= step:
                step /= 10.0
        return step

    def _convert_step(self, native_step: float) -> float | None:
        """Convert the step in the number's native unit to the configured unit.

        Returns None when the step cannot be converted, because one unit is the
        inverse of the other or is Beaufort.
        """
        if not (step := self._convert_exact_step(native_step)):
            return step
        return _round_step(native_step, step)

    def _convert_exact_step(self, native_step: float) -> float | None:
        """Convert the step to the configured unit without rounding."""
        if (device_class := self.device_class) not in UNIT_CONVERTERS:
            return native_step

        native_unit_of_measurement = self.__native_unit_of_measurement_compat
        unit_of_measurement = self.unit_of_measurement
        if native_unit_of_measurement == unit_of_measurement:
            return native_step

        # A step is an interval, which has no offset between temperature scales
        converter = (
            TemperatureDeltaConverter
            if device_class is NumberDeviceClass.TEMPERATURE
            else UNIT_CONVERTERS[device_class]
        )
        # Beaufort is not linear, so it has no constant interval
        if UnitOfSpeed.BEAUFORT in (
            native_unit_of_measurement,
            unit_of_measurement,
        ) or converter._are_unit_inverses(  # noqa: SLF001
            native_unit_of_measurement, unit_of_measurement
        ):
            return None
        return converter.convert(
            native_step, native_unit_of_measurement, unit_of_measurement
        )

    def _state_precision(self) -> int:
        """Return the decimals that converted values need for the step.

        One step from a shown value must reach the next native step, so 20 Wh
        shows as 0.020 kWh with a step of 0.001 kWh and not as 0 kWh.
        """
        if not (native_step := self.native_step) or not (
            exact_step := self._convert_exact_step(native_step)
        ):
            return 0
        step = _round_step(native_step, exact_step)
        precision = _decimals(step)
        # A shown value is off by up to half its last decimal. Show one more
        # decimal when that and the rounded step can fall short of half a
        # native step, which snaps back to the same value
        if step - 10**-precision / 2 < abs(exact_step) / 2:
            precision += 1
        return precision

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
        return self._convert_to_state_value(
            native_value, round, self.device_class, self._state_precision()
        )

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
        min_precision: int = 0,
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
            prec = max(prec, min_precision)

            # Suppress ValueError (Could not convert value to float)
            with suppress(ValueError):
                value_new: float = UNIT_CONVERTERS[device_class].converter_factory(
                    native_unit_of_measurement,
                    unit_of_measurement,
                )(value)

                # Round to the wanted precision
                return method(value_new, prec)

        return value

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

            native_value = UNIT_CONVERTERS[device_class].converter_factory(
                unit_of_measurement,
                native_unit_of_measurement,
            )(value)
            if not (native_step := self.native_step):
                return native_value
            # The converted step is rounded, so snap the value back to the
            # native step grid that the device accepts
            native_min_value = self.native_min_value
            steps = round((native_value - native_min_value) / native_step)
            snapped_value = round(
                native_min_value + steps * native_step,
                max(_decimals(native_step), _decimals(native_min_value)),
            )
            # The native maximum can be off the grid, but is a valid value too
            native_max_value = self.native_max_value
            if abs(native_value - native_max_value) < abs(native_value - snapped_value):
                return native_max_value
            return snapped_value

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
