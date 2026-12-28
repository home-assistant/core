"""Temperature helpers for Home Assistant."""

from decimal import ROUND_HALF_UP, Decimal
from numbers import Number

from homeassistant.const import PRECISION_HALVES, PRECISION_TENTHS
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_conversion import TemperatureConverter


def display_temp(
    hass: HomeAssistant, temperature: float | None, unit: str, precision: float
) -> float | None:
    """Convert temperature into preferred units/precision for display."""
    temperature_unit = unit
    ha_unit = hass.config.units.temperature_unit

    if temperature is None:
        return temperature

    # If the temperature is not a number this can cause issues
    # with Polymer components, so bail early there.
    if not isinstance(temperature, Number):
        raise TypeError(f"Temperature is not a number: {temperature}")

    if temperature_unit != ha_unit:
        temperature = TemperatureConverter.converter_factory(temperature_unit, ha_unit)(
            temperature
        )

    # Round in the units appropriate
    if precision == PRECISION_HALVES:
        return round(temperature * 2) / 2.0
    if precision == PRECISION_TENTHS:
        return round(temperature, 1)
    # Integer as a fall back (PRECISION_WHOLE)
    return round(temperature)


def snap_temperature_to_step(temperature: float, step: float | None) -> float:
    """Snap a temperature to the nearest multiple of the step.

    The grid is anchored at zero, not at the minimum temperature: fallback
    minima are converted defaults (for example 7 °C becomes 44.6 °F) and do
    not define the device setpoint grid. Uses Decimal arithmetic so steps
    like 0.1 do not introduce float noise (for example 20.100000000000001).
    """
    if not step or step <= 0:
        return temperature
    step_decimal = Decimal(str(step))
    steps = (Decimal(str(temperature)) / step_decimal).to_integral_value(
        rounding=ROUND_HALF_UP
    )
    return float(steps * step_decimal)
