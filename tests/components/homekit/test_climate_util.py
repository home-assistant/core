"""Test the HomeKit climate helper functions."""

import pytest

from homeassistant.components.climate import ClimateEntityCapabilityAttribute
from homeassistant.components.homekit.climate_util import (
    HEAT_COOL_DEADBAND,
    clamp_temperature_to_state,
    get_fan_modes_and_speeds,
    get_swing_on_mode,
    get_temperature_range_from_state,
    resolve_target_temp_range,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import State


@pytest.mark.parametrize(
    ("current_high", "current_low", "new_high", "new_low", "expected"),
    [
        # Ordered pair within bounds is returned unchanged.
        (24.0, 20.0, 25.0, None, (25.0, 20.0)),
        (24.0, 20.0, None, 21.0, (24.0, 21.0)),
        # A narrow but ordered band is preserved; the deadband is not forced.
        (24.0, 20.0, None, 23.0, (24.0, 23.0)),
        # New high crossing below the low enforces the deadband.
        (24.0, 20.0, 18.0, None, (18.0, 18.0 - HEAT_COOL_DEADBAND)),
        # New low crossing above the high enforces the deadband.
        (20.0, 16.0, None, 22.0, (22.0 + HEAT_COOL_DEADBAND, 22.0)),
        # Low dragged to the max: the deadband survives the clamp by moving high.
        (20.0, 18.0, None, 30.0, (30.0, 30.0 - HEAT_COOL_DEADBAND)),
        # High dragged to the min: the deadband survives by moving high up.
        (24.0, 20.0, 7.0, None, (7.0 + HEAT_COOL_DEADBAND, 7.0)),
    ],
)
def test_resolve_target_temp_range(
    current_high: float,
    current_low: float,
    new_high: float | None,
    new_low: float | None,
    expected: tuple[float, float],
) -> None:
    """Test the range resolver keeps an ordered, in-bounds pair with a deadband."""
    assert (
        resolve_target_temp_range(
            current_high, current_low, new_high, new_low, 7.0, 30.0
        )
        == expected
    )


@pytest.mark.parametrize(
    ("current_high", "current_low", "new_high", "new_low", "expected"),
    [
        # Low dragged to the max: the deadband is kept below max - margin.
        (20.0, 18.0, None, 30.0, (30.0, 29.5 - HEAT_COOL_DEADBAND)),
        # Low raised just past the high, close to the max: the high stays and
        # the low moves down so the gap holds even if the max is margin lower.
        (20.0, 18.0, None, 24.8, (29.8, 29.5 - HEAT_COOL_DEADBAND)),
        # High dragged to the min: the deadband is kept above min + margin.
        (24.0, 20.0, 7.0, None, (7.5 + HEAT_COOL_DEADBAND, 7.0)),
        # A crossed range away from the bounds is not affected by the margin.
        (24.0, 20.0, 18.0, None, (18.0, 18.0 - HEAT_COOL_DEADBAND)),
        # An ordered pair at the bounds is left alone.
        (24.0, 20.0, 30.0, 7.0, (30.0, 7.0)),
    ],
)
def test_resolve_target_temp_range_margin(
    current_high: float,
    current_low: float,
    new_high: float | None,
    new_low: float | None,
    expected: tuple[float, float],
) -> None:
    """Test an enforced deadband holds against bounds narrowed by the margin."""
    assert resolve_target_temp_range(
        current_high, current_low, new_high, new_low, 7.0, 30.0, 0.5
    ) == pytest.approx(expected)


@pytest.mark.parametrize(
    (
        "current_high",
        "current_low",
        "new_high",
        "new_low",
        "min_temp",
        "max_temp",
        "expected",
    ),
    [
        # High lowered past the low with little room: the high moves back up,
        # as far as the maximum allows.
        (25.2, 25.0, 24.8, None, 20.0, 25.2, (25.2, 20.0)),
        # Low raised past the high: the low stays on the minimum and the high
        # stays on the maximum, so the gap holds when the maximum is clamped.
        (24.0, 22.0, None, 26.0, 20.0, 25.0 + 1 / 18, (25.0 + 1 / 18, 20.0)),
        # 67.0-76.2 °F, cooling lowered past heating: the high keeps the
        # headroom above the deadband, so the gap holds when the low is clamped.
        (24.6, 24.5, 24.4, None, 175 / 9, 24.5 + 1 / 18, (24.5 + 1 / 18, 175 / 9)),
    ],
)
def test_resolve_target_temp_range_margin_narrow_bounds(
    current_high: float,
    current_low: float,
    new_high: float | None,
    new_low: float | None,
    min_temp: float,
    max_temp: float,
    expected: tuple[float, float],
) -> None:
    """Test the deadband holds when the margin leaves little room."""
    assert resolve_target_temp_range(
        current_high, current_low, new_high, new_low, min_temp, max_temp, 0.5
    ) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("attrs", "expected"),
    [
        # A reported bound of exactly 0 is honored, not treated as missing.
        (
            {
                ClimateEntityCapabilityAttribute.MIN_TEMP: 0,
                ClimateEntityCapabilityAttribute.MAX_TEMP: 25,
            },
            (0.0, 25.0),
        ),
        # A missing minimum falls back to the default.
        ({ClimateEntityCapabilityAttribute.MAX_TEMP: 25}, (7.0, 25.0)),
        # A missing maximum falls back to the default.
        ({ClimateEntityCapabilityAttribute.MIN_TEMP: 10}, (10.0, 35.0)),
        # Both missing use both defaults.
        ({}, (7.0, 35.0)),
    ],
)
def test_get_temperature_range_from_state(
    attrs: dict[str, float], expected: tuple[float, float]
) -> None:
    """Test reported bounds are honored, including an explicit 0, else defaults."""
    state = State("climate.test", "cool", attrs)
    assert (
        get_temperature_range_from_state(state, UnitOfTemperature.CELSIUS, 7.0, 35.0)
        == expected
    )


@pytest.mark.parametrize(
    ("min_temp", "max_temp", "expected"),
    [
        # 78 °F is 25.56 °C, which the Home app sends as 25.6 °C.
        (66, 78, (18.9, 25.6)),
        # 67 °F is 19.44 °C, which the Home app sends as 19.4 °C.
        (67, 80, (19.4, 26.7)),
    ],
)
def test_get_temperature_range_from_state_rounds_to_nearest_step(
    min_temp: float, max_temp: float, expected: tuple[float, float]
) -> None:
    """Test a converted range is rounded to the nearest 0.1 step, as Home does."""
    state = State(
        "climate.test",
        "cool",
        {
            ClimateEntityCapabilityAttribute.MIN_TEMP: min_temp,
            ClimateEntityCapabilityAttribute.MAX_TEMP: max_temp,
        },
    )
    assert (
        get_temperature_range_from_state(state, UnitOfTemperature.FAHRENHEIT, 7.0, 35.0)
        == expected
    )


@pytest.mark.parametrize(
    ("min_temp", "max_temp"),
    [
        # Neither 20.1 nor 20.2 lies in the range, so rounding would widen it.
        (20.14, 20.17),
        (20.11, 20.14),
    ],
)
def test_get_temperature_range_from_state_keeps_range_without_step(
    min_temp: float, max_temp: float
) -> None:
    """Test a range that holds no 0.1 step keeps its exact limits."""
    state = State(
        "climate.test",
        "cool",
        {
            ClimateEntityCapabilityAttribute.MIN_TEMP: min_temp,
            ClimateEntityCapabilityAttribute.MAX_TEMP: max_temp,
        },
    )
    assert get_temperature_range_from_state(
        state, UnitOfTemperature.CELSIUS, 7.0, 35.0
    ) == (min_temp, max_temp)


def test_get_temperature_range_from_state_without_rounding() -> None:
    """Test round_to_step=False returns the exact converted limits."""
    state = State(
        "climate.test",
        "cool",
        {
            ClimateEntityCapabilityAttribute.MIN_TEMP: 66,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 78,
        },
    )
    min_temp, max_temp = get_temperature_range_from_state(
        state, UnitOfTemperature.FAHRENHEIT, 7.0, 35.0, round_to_step=False
    )
    assert min_temp == pytest.approx(18.889, abs=0.001)
    assert max_temp == pytest.approx(25.556, abs=0.001)


def test_clamp_temperature_to_state() -> None:
    """Test a temperature is clamped to the entity's own min and max."""
    state = State(
        "climate.test",
        "cool",
        {
            ClimateEntityCapabilityAttribute.MIN_TEMP: 66,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 78,
        },
    )
    assert clamp_temperature_to_state(state, 78.08) == 78
    assert clamp_temperature_to_state(state, 65.98) == 66
    assert clamp_temperature_to_state(state, 72.5) == 72.5
    assert clamp_temperature_to_state(State("climate.test", "cool"), 90) == 90
    assert clamp_temperature_to_state(None, 90) == 90


def test_clamp_temperature_to_state_reversed_range() -> None:
    """Test a reversed min and max are ordered before clamping."""
    state = State(
        "water_heater.test",
        "eco",
        {
            ClimateEntityCapabilityAttribute.MIN_TEMP: 65,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 50,
        },
    )
    assert clamp_temperature_to_state(state, 55) == 55
    assert clamp_temperature_to_state(state, 70) == 65
    assert clamp_temperature_to_state(state, 40) == 50


def test_get_fan_modes_and_speeds_ignores_non_string() -> None:
    """Test non-string fan modes are ignored rather than raising."""
    fan_modes, speeds = get_fan_modes_and_speeds(
        {ClimateEntityCapabilityAttribute.FAN_MODES: ["low", None, "high", 3]}
    )
    assert fan_modes == {"low": "low", "high": "high"}
    assert speeds == ["low", "high"]


def test_get_swing_on_mode_none_when_no_swing_modes() -> None:
    """Test the swing helper returns None when the entity has no swing modes."""
    assert get_swing_on_mode({}) is None
    assert get_swing_on_mode({ClimateEntityCapabilityAttribute.SWING_MODES: []}) is None
    assert (
        get_swing_on_mode({ClimateEntityCapabilityAttribute.SWING_MODES: ["custom"]})
        is None
    )
    assert (
        get_swing_on_mode(
            {ClimateEntityCapabilityAttribute.SWING_MODES: ["off", "vertical"]}
        )
        == "vertical"
    )
