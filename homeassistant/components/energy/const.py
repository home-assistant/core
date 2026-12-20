"""Constants for the Energy integration."""

from collections import Counter
from collections.abc import Callable
from typing import Literal

import probatio

DOMAIN = "energy"

type BatteryDirection = tuple[
    Literal[
        "stat_energy_from_grid",
        "stat_energy_from_solar",
        "stat_energy_to_home",
        "stat_energy_to_grid",
    ],
    Literal[
        "stat_rate_from_grid",
        "stat_rate_from_solar",
        "stat_rate_to_home",
        "stat_rate_to_grid",
    ],
]

# Energy and power keys of a battery measured per direction
BATTERY_CHARGE_DIRECTIONS: tuple[BatteryDirection, ...] = (
    ("stat_energy_from_grid", "stat_rate_from_grid"),
    ("stat_energy_from_solar", "stat_rate_from_solar"),
)
BATTERY_DISCHARGE_DIRECTIONS: tuple[BatteryDirection, ...] = (
    ("stat_energy_to_home", "stat_rate_to_home"),
    ("stat_energy_to_grid", "stat_rate_to_grid"),
)
BATTERY_DIRECTIONS = BATTERY_CHARGE_DIRECTIONS + BATTERY_DISCHARGE_DIRECTIONS


def generate_unique_value_validator(key: str) -> Callable[[list[dict]], list[dict]]:
    """Generate a validator that ensures a value is only used once."""

    def validate_uniqueness(
        val: list[dict],
    ) -> list[dict]:
        """Ensure that the user doesn't add duplicate values."""
        counts = Counter(item.get(key) for item in val if item.get(key) is not None)

        for value, count in counts.items():
            if count > 1:
                raise probatio.Invalid(f"Cannot specify {value} more than once")

        return val

    return validate_uniqueness


_DEVICE_CONSUMPTION_FIELDS = {
    probatio.Required("stat_consumption"): str,
    probatio.Optional("stat_rate"): str,
    probatio.Optional("name"): str,
}

DEVICE_CONSUMPTION_SCHEMA = probatio.Schema(
    {**_DEVICE_CONSUMPTION_FIELDS, probatio.Optional("included_in_stat"): str}
)

ELECTRICITY_DEVICE_SCHEMA = probatio.Schema(
    {
        **_DEVICE_CONSUMPTION_FIELDS,
        probatio.Exclusive("included_in_stat", "meter_parent"): str,
        probatio.Exclusive("floor_id", "meter_parent"): probatio.All(
            str, probatio.Length(min=1)
        ),
    }
)

ELECTRICITY_DEVICES_SCHEMA = probatio.All(
    [ELECTRICITY_DEVICE_SCHEMA], generate_unique_value_validator("floor_id")
)
