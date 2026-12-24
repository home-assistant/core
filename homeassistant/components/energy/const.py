"""Constants for the Energy integration."""

from typing import Final, Literal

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

# The source types before storage version 2, as their resource and type
LEGACY_SOURCE_TYPES: Final[dict[str, tuple[str, str]]] = {
    "grid": ("electricity", "meter"),
    "solar": ("electricity", "production"),
    "battery": ("electricity", "storage"),
    "home": ("electricity", "home"),
    "gas": ("gas", "meter"),
    "water": ("water", "meter"),
    "heat": ("heat", "meter"),
}

# The preference keys of the devices of each resource, before storage version 2
LEGACY_DEVICE_CONSUMPTION_KEYS: Final = {
    "device_consumption": "electricity",
    "device_consumption_gas": "gas",
    "device_consumption_water": "water",
    "device_consumption_heat": "heat",
}
# The fixed cost types that are not a resource key, before storage version 2
LEGACY_FIXED_COST_TYPES: Final = {"grid": "electricity"}
