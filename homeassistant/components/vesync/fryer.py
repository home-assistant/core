"""Cook settings for VeSync air fryers.

The cooking mode, temperature and time selected in Home Assistant before they
are sent to the fryer. They are kept per basket on the coordinator.
"""

from dataclasses import dataclass, replace

from pyvesync.base_devices.fryer_base import VeSyncFryer
from pyvesync.const import AirFryerPresetRecipe, AirFryerTempLimits, TemperatureUnits

# Modes without time limits in pyvesync accept any time from its minimum.
DEFAULT_MIN_COOK_TIME = 60
DEFAULT_MAX_COOK_TIME = 24 * 60 * 60
DEFAULT_COOK_TIME_STEP = 60


@dataclass
class FryerCookSettings:
    """Cooking mode, temperature and time (in seconds) for one basket."""

    cook_mode: str
    temperature: int
    temp_unit: TemperatureUnits
    cook_time: int


def fryer_chambers(device: VeSyncFryer) -> tuple[int, ...]:
    """Return the baskets of a fryer."""
    return (1, 2) if device.is_dual_chamber else (1,)


def default_cook_mode(device: VeSyncFryer) -> str:
    """Return the key of the fryer's default cooking mode."""
    default = device.get_cook_mode()
    key = next(
        (key for key, mode in device.cook_modes.items() if mode is default),
        next(iter(device.cook_modes)),
    )
    return str(key)


def _mode_recipe(device: VeSyncFryer, cook_mode: str) -> AirFryerPresetRecipe:
    """Return a cooking mode's preset from pyvesync."""
    recipe = device.get_mode_recipe(cook_mode)
    if recipe is None:
        # The select only offers the fryer's own cooking modes
        raise ValueError(f"Unknown cooking mode {cook_mode}")
    return recipe


def mode_settings(device: VeSyncFryer, cook_mode: str) -> FryerCookSettings:
    """Return the default temperature and time of a cooking mode."""
    recipe = _mode_recipe(device, cook_mode)
    return FryerCookSettings(
        cook_mode=cook_mode,
        temperature=recipe.target_temp,
        temp_unit=device.temp_unit,
        cook_time=recipe.cook_time,
    )


def temp_limits(device: VeSyncFryer, settings: FryerCookSettings) -> AirFryerTempLimits:
    """Return the temperature limits of the selected cooking mode."""
    return device.temp_limits(settings.cook_mode)


def time_limits(
    device: VeSyncFryer, settings: FryerCookSettings
) -> tuple[int, int, int]:
    """Return the minimum, maximum and step of the cook time in seconds."""
    mode = device.get_cook_mode(settings.cook_mode)
    if mode is None or mode.time_limits is None:
        return DEFAULT_MIN_COOK_TIME, DEFAULT_MAX_COOK_TIME, DEFAULT_COOK_TIME_STEP
    limits = mode.time_limits
    return limits.min_seconds, limits.max_seconds, limits.step_seconds


def cook_recipe(
    device: VeSyncFryer, settings: FryerCookSettings
) -> AirFryerPresetRecipe:
    """Return the recipe that sends the settings to the fryer."""
    return replace(
        _mode_recipe(device, settings.cook_mode),
        target_temp=settings.temperature,
        temp_unit=settings.temp_unit.code,
        cook_time=settings.cook_time,
    )
