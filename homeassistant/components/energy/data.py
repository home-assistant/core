"""Energy data."""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from functools import partial
from itertools import chain
import logging
import math
import os
from pathlib import Path
import stat as stat_util
from typing import Any, Literal, NoReturn, NotRequired, TypedDict, TypeGuard, override
from uuid import uuid4

import probatio

from homeassistant.components import recorder, sensor
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    UnitOfEnergy,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Event,
    HomeAssistant,
    callback,
    valid_entity_id,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    issue_registry as ir,
    singleton,
    storage,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.file import (
    WriteError,
    move_file_if_unchanged,
    write_utf8_file_atomic,
)
from homeassistant.util.json import (
    JSON_DECODE_EXCEPTIONS,
    JsonValueType,
    SerializationError,
    json_loads,
)

from .const import (
    BATTERY_CHARGE_DIRECTIONS,
    BATTERY_DIRECTIONS,
    BATTERY_DISCHARGE_DIRECTIONS,
    DOMAIN,
    THERMAL_STORAGE_CORRUPT,
)
from .helpers import power_transform_sensors

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
STORAGE_MINOR_VERSION = 8
STORAGE_KEY = DOMAIN
# Keep attachments out of preferences that older Core reads and writes.
THERMAL_STORAGE_KEY = f"{DOMAIN}.thermal_systems"
THERMAL_STORAGE_VERSION = 1
THERMAL_STORAGE_RESTART_REQUIRED = "thermal_storage_restart_required"
THERMAL_STORAGE_UNAVAILABLE = "thermal_storage_unavailable"


@singleton.singleton(f"{DOMAIN}_manager")
async def async_get_manager(hass: HomeAssistant) -> EnergyManager:
    """Return an initialized data manager."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    return manager


class FlowFromGridSourceType(TypedDict):
    """Dictionary describing the 'from' stat for the grid source."""

    # statistic_id of an energy meter (kWh)
    stat_energy_from: str

    # statistic_id of costs ($) incurred from the energy meter
    # If set to None and entity_energy_price or number_energy_price are configured,
    # an EnergyCostSensor will be automatically created
    stat_cost: str | None

    # Used to generate costs if stat_cost is set to None
    entity_energy_price: str | None  # entity_id of an entity providing price ($/kWh)
    number_energy_price: float | None  # Price for energy ($/kWh)


class FlowToGridSourceType(TypedDict):
    """Dictionary describing the 'to' stat for the grid source."""

    # kWh meter
    stat_energy_to: str

    # statistic_id of compensation ($) received for contributing back
    # If set to None and entity_energy_price or number_energy_price are configured,
    # an EnergyCostSensor will be automatically created
    stat_compensation: str | None

    # Used to generate costs if stat_compensation is set to None
    entity_energy_price: str | None  # entity_id of an entity providing price ($/kWh)
    number_energy_price: float | None  # Price for energy ($/kWh)


class PowerConfig(TypedDict, total=False):
    """Dictionary holding power sensor configuration options.

    Users can configure power sensors in four ways:
    1. Standard: single sensor (positive=discharge/from_grid, negative=charge/to_grid)
    2. Inverted: single sensor with opposite polarity (needs to be multiplied by -1)
    3. Two sensors: separate positive sensors for each direction
    4. Battery directions: a positive sensor for any of the four battery flows
    """

    # Standard: single sensor (positive=discharge/from_grid, negative=charge/to_grid)
    stat_rate: str

    # Inverted: single sensor with opposite polarity (needs to be multiplied by -1)
    stat_rate_inverted: str

    # Two sensors: separate positive sensors for each direction
    # Result = stat_rate_from - stat_rate_to (positive when net outflow)
    stat_rate_from: str  # Battery: discharge, Grid: consumption
    stat_rate_to: str  # Battery: charge, Grid: return

    # Battery directions, from the battery's point of view; a missing one is 0
    stat_rate_from_grid: str
    stat_rate_from_solar: str
    stat_rate_to_home: str
    stat_rate_to_grid: str


class GridPowerSourceType(TypedDict, total=False):
    """Dictionary holding the source of grid power consumption."""

    # statistic_id of a power meter (kW)
    # negative values indicate grid return
    # This is either the original sensor or a generated template sensor
    stat_rate: str

    # User's original power sensor configuration
    power_config: PowerConfig


class LegacyGridSourceType(TypedDict):
    """Legacy dictionary holding the source of grid energy consumption.

    This format is deprecated and will be migrated to GridSourceType.
    """

    type: Literal["grid"]

    flow_from: list[FlowFromGridSourceType]
    flow_to: list[FlowToGridSourceType]
    power: NotRequired[list[GridPowerSourceType]]


class GridSourceType(TypedDict):
    """Dictionary holding a unified grid connection (like batteries).

    Each grid connection represents a single import/export pair with
    optional power tracking. Multiple grid sources are allowed.
    """

    type: Literal["grid"]

    # Import meter - kWh consumed from grid
    # Can be None for export-only or power-only grids migrated from legacy format
    stat_energy_from: str | None

    # Export meter (optional) - kWh returned to grid (solar/battery export)
    stat_energy_to: str | None

    # Cost tracking for import
    stat_cost: str | None  # statistic_id of costs ($) incurred
    entity_energy_price: str | None  # entity_id providing price ($/kWh)
    number_energy_price: float | None  # Fixed price ($/kWh)

    # Compensation tracking for export
    stat_compensation: str | None  # statistic_id of compensation ($) received
    entity_energy_price_export: str | None  # entity_id providing export price ($/kWh)
    number_energy_price_export: float | None  # Fixed export price ($/kWh)

    # Power measurement (optional)
    # positive when consuming from grid, negative when exporting
    stat_rate: NotRequired[str]
    power_config: NotRequired[PowerConfig]

    # An optional custom name for display in energy graphs
    name: NotRequired[str]


class SolarSourceType(TypedDict):
    """Dictionary holding the source of energy production."""

    type: Literal["solar"]

    stat_energy_from: str
    stat_rate: NotRequired[str]
    config_entry_solar_forecast: list[str] | None

    # An optional custom name for display in energy graphs
    name: NotRequired[str]


class HomeSourceType(TypedDict):
    """Dictionary holding the whole-home consumption meter.

    It does not touch any other calculation,
    and is intended to be used with a main panel sensor.
    """

    type: Literal["home"]
    stat_energy_to: str
    stat_rate: NotRequired[str]
    name: NotRequired[str]


class BatterySourceType(TypedDict):
    """Dictionary holding the source of battery storage.

    A battery is measured either in total (stat_energy_from and stat_energy_to)
    or per direction (at least one charge and one discharge direction).
    """

    type: Literal["battery"]

    # Total energy out of and into the battery
    stat_energy_from: NotRequired[str]
    stat_energy_to: NotRequired[str]

    # Energy per direction, from the battery's point of view; a missing one is 0
    stat_energy_from_grid: NotRequired[str]
    stat_energy_from_solar: NotRequired[str]
    stat_energy_to_home: NotRequired[str]
    stat_energy_to_grid: NotRequired[str]

    # positive when discharging, negative when charging
    # This is either the original sensor or a generated template sensor
    stat_rate: NotRequired[str]

    # User's original power sensor configuration
    power_config: NotRequired[PowerConfig]

    # statistic_id of a sensor (unit %) reporting the battery state of charge
    stat_soc: NotRequired[str]

    # usable capacity in kWh, used to weight the combined state of charge
    capacity: NotRequired[float]

    # entity_id of a sensor reporting usable capacity in an energy unit
    entity_capacity: NotRequired[str]

    # An optional custom name for display in energy graphs
    name: NotRequired[str]


class GasSourceType(TypedDict):
    """Dictionary holding the source of gas consumption."""

    type: Literal["gas"]

    stat_energy_from: str

    # Instantaneous flow rate: m³/h, L/min, etc.
    stat_rate: NotRequired[str]

    # statistic_id of costs ($) incurred from the gas meter
    # If set to None and entity_energy_price or number_energy_price are configured,
    # an EnergyCostSensor will be automatically created
    stat_cost: str | None

    # Used to generate costs if stat_cost is set to None
    entity_energy_price: str | None  # entity_id of an entity providing price ($/m³)
    number_energy_price: float | None  # Price for energy ($/m³)

    # An optional custom name for display in energy graphs
    name: NotRequired[str]


class HeatSourceType(TypedDict):
    """Dictionary holding the source of heat consumption."""

    type: Literal["heat"]

    stat_energy_from: str

    # Instantaneous heat power
    stat_rate: NotRequired[str]

    # statistic_id of costs ($) incurred from the heat meter
    # If set to None and entity_energy_price or number_energy_price are configured,
    # an EnergyCostSensor will be automatically created
    stat_cost: str | None

    # Used to generate costs if stat_cost is set to None
    entity_energy_price: str | None  # entity_id of an entity providing price ($/kWh)
    number_energy_price: float | None  # Price for energy ($/kWh)

    # An optional custom name for display in energy graphs
    name: NotRequired[str]


class WaterSourceType(TypedDict):
    """Dictionary holding the source of water consumption."""

    type: Literal["water"]

    stat_energy_from: str

    # Instantaneous flow rate: L/min, gal/min, m³/h, etc.
    stat_rate: NotRequired[str]

    # statistic_id of costs ($) incurred from the water meter
    # If set to None and entity_energy_price or number_energy_price are configured,
    # an EnergyCostSensor will be automatically created
    stat_cost: str | None

    # Used to generate costs if stat_cost is set to None
    entity_energy_price: str | None  # entity_id of an entity providing price ($/m³)
    number_energy_price: float | None  # Price for energy ($/m³)

    # An optional custom name for display in energy graphs
    name: NotRequired[str]


type SourceType = (
    GridSourceType
    | SolarSourceType
    | HomeSourceType
    | BatterySourceType
    | GasSourceType
    | WaterSourceType
    | HeatSourceType
)


class DeviceConsumption(TypedDict):
    """Dictionary holding the source of individual device consumption."""

    # This is an ever increasing value
    stat_consumption: str

    # Instantaneous power or rate of flow: W, L/min or m³/h
    stat_rate: NotRequired[str]

    # An optional custom name for display in energy graphs
    name: NotRequired[str]

    # An optional statistic_id identifying a device
    # that includes this device's consumption in its total
    included_in_stat: NotRequired[str]


class FixedCostType(TypedDict):
    """Dictionary holding a fixed cost, like a standing charge."""

    id: str
    type: Literal["grid", "gas", "water", "heat"]
    name: str

    # Charged at the start of each period, exactly one of these is set
    number_amount: float | None  # Fixed amount ($)
    entity_amount: str | None  # entity_id providing the amount ($)

    period: Literal["day", "month", "year"]


class EnergyPreferences(TypedDict):
    """Dictionary holding the energy data."""

    energy_sources: list[SourceType]
    device_consumption: list[DeviceConsumption]
    device_consumption_water: NotRequired[list[DeviceConsumption]]
    device_consumption_gas: NotRequired[list[DeviceConsumption]]
    device_consumption_heat: NotRequired[list[DeviceConsumption]]
    fixed_costs: NotRequired[list[FixedCostType]]


class ThermalInput(TypedDict):
    """Dedicated electrical input for a thermal service."""

    type: Literal["electricity"]
    stat_consumption: str


class ThermalHeating(TypedDict):
    """Heating input and the start of the active meter pairing."""

    input: ThermalInput
    effective_from: str


class ThermalSystem(TypedDict):
    """Thermal attachments and revision for a present or retired output."""

    revision: str
    heating: NotRequired[ThermalHeating]
    retired: NotRequired[Literal[True]]


type ThermalInputStatus = Literal[
    "available", "not_configured", "ambiguous", "invalid", "unavailable"
]

_THERMAL_INPUT_ERROR_MESSAGES = {
    "not_configured": (
        "Add this meter as an individual electricity device in Energy settings first"
    ),
    "ambiguous": (
        "Choose a dedicated electricity meter that is not already used by another "
        "source, device total, or Heat source link"
    ),
    "invalid": "Choose a heating input with valid cumulative electricity readings",
    "unavailable": "No recorded statistics are available for this heating input yet",
}


class ThermalHeatingStatus(ThermalHeating):
    """Heating attachment with live input diagnostics."""

    status: ThermalInputStatus


class ThermalSystemStatus(TypedDict):
    """WebSocket representation of a thermal attachment."""

    revision: str
    heating: NotRequired[ThermalHeatingStatus]


class ThermalSystemError(Exception):
    """A thermal operation could not be completed."""

    def __init__(self, code: str, message: str) -> None:
        """Store the error code for the client."""
        super().__init__(message)
        self.code = code


class EnergyPreferencesUpdate(EnergyPreferences, total=False):
    """all types optional."""


def _reject_price_for_external_stat(
    *,
    stat_key: str,
    entity_price_key: str = "entity_energy_price",
    number_price_key: str = "number_energy_price",
    cost_stat_key: str = "stat_cost",
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Return a validator that rejects entity/number price for external statistics.

    Only rejects when the cost/compensation stat is not already set, since
    price fields are ignored when a cost stat is provided.
    """

    def validate(val: dict[str, Any]) -> dict[str, Any]:
        stat_id = val.get(stat_key)
        if stat_id is not None and not valid_entity_id(stat_id):
            if val.get(cost_stat_key) is not None:
                # Cost stat is already set; price fields are ignored, so allow.
                return val
            if (
                val.get(entity_price_key) is not None
                or val.get(number_price_key) is not None
            ):
                raise probatio.Invalid(
                    "Entity or number price is not supported for external"
                    f" statistics. Use {cost_stat_key} instead"
                )
        return val

    return validate


def _flow_from_ensure_single_price(
    val: FlowFromGridSourceType,
) -> FlowFromGridSourceType:
    """Ensure we use a single price source."""
    if (
        val["entity_energy_price"] is not None
        and val["number_energy_price"] is not None
    ):
        raise probatio.Invalid(
            "Define either an entity or a fixed number for the price"
        )

    return val


FLOW_FROM_GRID_SOURCE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Required("stat_energy_from"): str,
            probatio.Optional("stat_cost"): probatio.Any(str, None),
            # entity_energy_from was removed in HA Core 2022.10
            probatio.Remove("entity_energy_from"): probatio.Any(str, None),
            probatio.Optional("entity_energy_price"): probatio.Any(str, None),
            probatio.Optional("number_energy_price"): probatio.Any(
                probatio.Coerce(float), None
            ),
        }
    ),
    _reject_price_for_external_stat(stat_key="stat_energy_from"),
    _flow_from_ensure_single_price,
)


FLOW_TO_GRID_SOURCE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Required("stat_energy_to"): str,
            probatio.Optional("stat_compensation"): probatio.Any(str, None),
            # entity_energy_to was removed in HA Core 2022.10
            probatio.Remove("entity_energy_to"): probatio.Any(str, None),
            probatio.Optional("entity_energy_price"): probatio.Any(str, None),
            probatio.Optional("number_energy_price"): probatio.Any(
                probatio.Coerce(float), None
            ),
        }
    ),
    _reject_price_for_external_stat(
        stat_key="stat_energy_to", cost_stat_key="stat_compensation"
    ),
)


def _validate_power_config(val: dict[str, Any]) -> dict[str, Any]:
    """Validate power_config has exactly one configuration method."""
    if not val:
        raise probatio.Invalid("power_config must have at least one option")

    # Ensure only one configuration method is used
    has_single = "stat_rate" in val
    has_inverted = "stat_rate_inverted" in val
    has_combined = "stat_rate_from" in val
    has_directions = any(power_key in val for _, power_key in BATTERY_DIRECTIONS)

    methods_count = sum([has_single, has_inverted, has_combined, has_directions])
    if methods_count > 1:
        raise probatio.Invalid(
            "power_config must use only one configuration method: "
            "stat_rate, stat_rate_inverted, stat_rate_from/stat_rate_to, "
            "or battery direction sensors"
        )

    return val


def _power_entity_id(value: str) -> str:
    """Validate a power sensor is an entity, since its state is transformed."""
    if not valid_entity_id(value):
        raise probatio.Invalid("Power sensor must be an entity")
    return value


def _power_entity_id_any_case(value: str) -> str:
    """Validate a power sensor is an entity, keeping a mixed case entity ID."""
    _power_entity_id(value.lower())
    return value


_POWER_ENTITY_ID = probatio.All(str, _power_entity_id_any_case)

_POWER_CONFIG_METHODS: dict[probatio.Marker, Any] = {
    probatio.Exclusive("stat_rate", "power_source"): str,
    probatio.Exclusive("stat_rate_inverted", "power_source"): _POWER_ENTITY_ID,
    # stat_rate_from/stat_rate_to: two sensors for bidirectional power
    # Battery: from=discharge (out), to=charge (in)
    # Grid: from=consumption, to=return
    probatio.Inclusive("stat_rate_from", "two_sensors"): _POWER_ENTITY_ID,
    probatio.Inclusive("stat_rate_to", "two_sensors"): _POWER_ENTITY_ID,
}

POWER_CONFIG_SCHEMA = probatio.All(
    probatio.Schema(_POWER_CONFIG_METHODS),
    _validate_power_config,
)


BATTERY_POWER_CONFIG_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **_POWER_CONFIG_METHODS,
            **{
                probatio.Optional(power_key): probatio.All(str, _power_entity_id)
                for _, power_key in BATTERY_DIRECTIONS
            },
        }
    ),
    _validate_power_config,
)


GRID_POWER_SOURCE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            # stat_rate and power_config are both optional
            # schema keys, but the validator requires that at
            # least one is provided; power_config takes precedence
            probatio.Optional("stat_rate"): str,
            probatio.Optional("power_config"): POWER_CONFIG_SCHEMA,
        }
    ),
    probatio.AtLeastOne("stat_rate", "power_config"),
)


def _generate_unique_value_validator(key: str) -> Callable[[list[dict]], list[dict]]:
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


def _grid_ensure_single_price_import(
    val: dict[str, Any],
) -> dict[str, Any]:
    """Ensure we use a single price source for import."""
    if (
        val.get("entity_energy_price") is not None
        and val.get("number_energy_price") is not None
    ):
        raise probatio.Invalid(
            "Define either an entity or a fixed number for import price"
        )
    return val


def _grid_ensure_single_price_export(
    val: dict[str, Any],
) -> dict[str, Any]:
    """Ensure we use a single price source for export."""
    if (
        val.get("entity_energy_price_export") is not None
        and val.get("number_energy_price_export") is not None
    ):
        raise probatio.Invalid(
            "Define either an entity or a fixed number for export price"
        )
    return val


def _grid_ensure_at_least_one_stat(
    val: dict[str, Any],
) -> dict[str, Any]:
    """Ensure at least one of import, export, or power is configured."""
    if (
        val.get("stat_energy_from") is None
        and val.get("stat_energy_to") is None
        and val.get("stat_rate") is None
        and val.get("power_config") is None
    ):
        raise probatio.Invalid(
            "Grid must have at least one of: import meter,"
            " export meter, or power sensor"
        )
    return val


GRID_SOURCE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Required("type"): "grid",
            # Import meter (can be None for export-only grids from legacy migration)
            probatio.Optional("stat_energy_from", default=None): probatio.Any(
                str, None
            ),
            # Export meter (optional)
            probatio.Optional("stat_energy_to", default=None): probatio.Any(str, None),
            # Import cost tracking
            probatio.Optional("stat_cost", default=None): probatio.Any(str, None),
            probatio.Optional("entity_energy_price", default=None): probatio.Any(
                str, None
            ),
            probatio.Optional("number_energy_price", default=None): probatio.Any(
                probatio.Coerce(float), None
            ),
            # Export compensation tracking
            probatio.Optional("stat_compensation", default=None): probatio.Any(
                str, None
            ),
            probatio.Optional("entity_energy_price_export", default=None): probatio.Any(
                str, None
            ),
            probatio.Optional("number_energy_price_export", default=None): probatio.Any(
                probatio.Coerce(float), None
            ),
            # Power measurement (optional)
            probatio.Optional("stat_rate"): str,
            probatio.Optional("power_config"): POWER_CONFIG_SCHEMA,
            # cost_adjustment_day was removed in HA Core 2026.12
            probatio.Remove("cost_adjustment_day"): probatio.Coerce(float),
            probatio.Optional("name"): str,
        }
    ),
    _reject_price_for_external_stat(stat_key="stat_energy_from"),
    _reject_price_for_external_stat(
        stat_key="stat_energy_to",
        entity_price_key="entity_energy_price_export",
        number_price_key="number_energy_price_export",
        cost_stat_key="stat_compensation",
    ),
    _grid_ensure_single_price_import,
    _grid_ensure_single_price_export,
    _grid_ensure_at_least_one_stat,
)
SOLAR_SOURCE_SCHEMA = probatio.Schema(
    {
        probatio.Required("type"): "solar",
        probatio.Required("stat_energy_from"): str,
        probatio.Optional("stat_rate"): str,
        probatio.Optional("config_entry_solar_forecast"): probatio.Any([str], None),
        probatio.Optional("name"): str,
    }
)
HOME_SOURCE_SCHEMA = probatio.Schema(
    {
        probatio.Required("type"): "home",
        probatio.Required("stat_energy_to"): str,
        probatio.Optional("stat_rate"): str,
        probatio.Optional("name"): str,
    }
)


def _validate_battery_measurement(val: dict[str, Any]) -> dict[str, Any]:
    """Validate a battery is measured either in total or per direction."""
    power_config: dict[str, str] = val.get("power_config", {})
    power_directions = [
        power_key for _, power_key in BATTERY_DIRECTIONS if power_key in power_config
    ]

    if "stat_energy_from" in val:
        if any(energy_key in val for energy_key, _ in BATTERY_DIRECTIONS):
            raise probatio.Invalid(
                "Battery must be measured either in total or per direction"
            )
        if power_directions:
            raise probatio.Invalid(
                "Battery direction power sensors need energy per direction"
            )
        return val

    if not any(energy_key in val for energy_key, _ in BATTERY_CHARGE_DIRECTIONS) or (
        not any(energy_key in val for energy_key, _ in BATTERY_DISCHARGE_DIRECTIONS)
    ):
        raise probatio.Invalid(
            "Battery needs stat_energy_from and stat_energy_to, or at least one"
            " charge and one discharge direction"
        )
    if power_config and not power_directions:
        raise probatio.Invalid("Battery measured per direction needs direction power")
    # stat_rate is generated from the direction power sensors
    if "stat_rate" in val and not power_config:
        raise probatio.Invalid(
            "Battery measured per direction needs its power sensors in power_config"
        )
    for energy_key, power_key in BATTERY_DIRECTIONS:
        if power_key in power_config and energy_key not in val:
            raise probatio.Invalid(f"{power_key} needs {energy_key}")

    stats = [
        *(val[energy_key] for energy_key, _ in BATTERY_DIRECTIONS if energy_key in val),
        *(power_config[power_key] for power_key in power_directions),
    ]
    if len(stats) != len(set(stats)):
        raise probatio.Invalid("A statistic can only be used once in a battery")
    return val


BATTERY_SOURCE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Required("type"): "battery",
            probatio.Inclusive("stat_energy_from", "total_energy"): str,
            probatio.Inclusive("stat_energy_to", "total_energy"): str,
            **{
                probatio.Optional(energy_key): str
                for energy_key, _ in BATTERY_DIRECTIONS
            },
            # Both stat_rate and power_config are optional
            # If power_config is provided, it takes precedence and stat_rate is
            # overwritten
            probatio.Optional("stat_rate"): str,
            probatio.Optional("power_config"): BATTERY_POWER_CONFIG_SCHEMA,
            probatio.Optional("stat_soc"): str,
            probatio.Exclusive("capacity", "battery_capacity"): probatio.All(
                probatio.Coerce(float), probatio.Range(min=0, min_included=False)
            ),
            probatio.Exclusive("entity_capacity", "battery_capacity"): cv.entity_domain(
                "sensor"
            ),
            probatio.Optional("name"): str,
        }
    ),
    _validate_battery_measurement,
)


GAS_SOURCE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Required("type"): "gas",
            probatio.Required("stat_energy_from"): str,
            probatio.Optional("stat_rate"): str,
            probatio.Optional("stat_cost", default=None): probatio.Any(str, None),
            # entity_energy_from was removed in HA Core 2022.10
            probatio.Remove("entity_energy_from"): probatio.Any(str, None),
            probatio.Optional("entity_energy_price", default=None): probatio.Any(
                str, None
            ),
            probatio.Optional("number_energy_price", default=None): probatio.Any(
                probatio.Coerce(float), None
            ),
            probatio.Optional("name"): str,
        }
    ),
    _reject_price_for_external_stat(stat_key="stat_energy_from"),
)
WATER_SOURCE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Required("type"): "water",
            probatio.Required("stat_energy_from"): str,
            probatio.Optional("stat_rate"): str,
            probatio.Optional("stat_cost", default=None): probatio.Any(str, None),
            probatio.Optional("entity_energy_price", default=None): probatio.Any(
                str, None
            ),
            probatio.Optional("number_energy_price", default=None): probatio.Any(
                probatio.Coerce(float), None
            ),
            probatio.Optional("name"): str,
        }
    ),
    _reject_price_for_external_stat(stat_key="stat_energy_from"),
)
HEAT_SOURCE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Required("type"): "heat",
            probatio.Required("stat_energy_from"): str,
            probatio.Optional("stat_rate"): str,
            probatio.Optional("stat_cost", default=None): probatio.Any(str, None),
            probatio.Optional("entity_energy_price", default=None): probatio.Any(
                str, None
            ),
            probatio.Optional("number_energy_price", default=None): probatio.Any(
                probatio.Coerce(float), None
            ),
            probatio.Optional("name"): str,
        }
    ),
    _reject_price_for_external_stat(stat_key="stat_energy_from"),
)


def check_type_limits(value: list[SourceType]) -> list[SourceType]:
    """Validate that we don't have too many of certain types."""
    if sum(1 for source in value if source["type"] == "home") > 1:
        raise probatio.Invalid("Only one home source is allowed")
    return value


def _validate_grid_stat_uniqueness(value: list[SourceType]) -> list[SourceType]:
    """Validate that grid statistics are unique across all sources."""
    seen_import: set[str] = set()
    seen_export: set[str] = set()
    seen_rate: set[str] = set()

    for source in value:
        if source.get("type") != "grid":
            continue

        # Cast to GridSourceType since we've filtered for grid type
        grid_source: GridSourceType = source  # type: ignore[assignment]

        # Check import meter uniqueness
        if (stat_from := grid_source.get("stat_energy_from")) is not None:
            if stat_from in seen_import:
                raise probatio.Invalid(
                    f"Import meter {stat_from} is used in multiple grid connections"
                )
            seen_import.add(stat_from)

        # Check export meter uniqueness
        if (stat_to := grid_source.get("stat_energy_to")) is not None:
            if stat_to in seen_export:
                raise probatio.Invalid(
                    f"Export meter {stat_to} is used in multiple grid connections"
                )
            seen_export.add(stat_to)

        # Check power stat uniqueness
        if (stat_rate := grid_source.get("stat_rate")) is not None:
            if stat_rate in seen_rate:
                raise probatio.Invalid(
                    f"Power stat {stat_rate} is used in multiple grid connections"
                )
            seen_rate.add(stat_rate)

    return value


def _battery_direction_stats(source: BatterySourceType) -> set[str]:
    """Return the statistics a battery measured per direction uses."""
    power_config: PowerConfig = source.get("power_config") or {}
    return {
        stat
        for energy_key, power_key in BATTERY_DIRECTIONS
        for stat in (source.get(energy_key), power_config.get(power_key))
        if stat is not None
    }


def _battery_stats(source: BatterySourceType) -> set[str]:
    """Return all statistics a battery uses."""
    power_config: PowerConfig = source.get("power_config") or {}
    stats = {
        stat
        for stat in (
            source.get("stat_energy_from"),
            source.get("stat_energy_to"),
            source.get("stat_rate"),
            power_config.get("stat_rate"),
            power_config.get("stat_rate_inverted"),
            power_config.get("stat_rate_from"),
            power_config.get("stat_rate_to"),
        )
        if stat is not None
    }
    return stats | _battery_direction_stats(source)


def _validate_battery_stat_uniqueness(value: list[SourceType]) -> list[SourceType]:
    """Validate that battery direction statistics are not used by other batteries.

    Only direction statistics are checked, so existing configurations still save.
    """
    batteries = [source for source in value if source["type"] == "battery"]
    for index, battery in enumerate(batteries):
        if not (direction_stats := _battery_direction_stats(battery)):
            continue
        for other in batteries[:index] + batteries[index + 1 :]:
            if duplicates := direction_stats & _battery_stats(other):
                raise probatio.Invalid(
                    f"Battery statistic {min(duplicates)} is used in multiple batteries"
                )
    return value


ENERGY_SOURCE_SCHEMA = probatio.All(
    probatio.Schema(
        [
            probatio.TaggedUnion(
                "type",
                {
                    "grid": GRID_SOURCE_SCHEMA,
                    "solar": SOLAR_SOURCE_SCHEMA,
                    "home": HOME_SOURCE_SCHEMA,
                    "battery": BATTERY_SOURCE_SCHEMA,
                    "gas": GAS_SOURCE_SCHEMA,
                    "water": WATER_SOURCE_SCHEMA,
                    "heat": HEAT_SOURCE_SCHEMA,
                },
            )
        ]
    ),
    check_type_limits,
    _validate_grid_stat_uniqueness,
    _validate_battery_stat_uniqueness,
)

DEVICE_CONSUMPTION_SCHEMA = probatio.Schema(
    {
        probatio.Required("stat_consumption"): str,
        probatio.Optional("stat_rate"): str,
        probatio.Optional("name"): str,
        probatio.Optional("included_in_stat"): str,
    }
)


def _fixed_cost_entity_id(value: str) -> str:
    """Validate the amount of a fixed cost comes from an entity."""
    if not valid_entity_id(value):
        raise probatio.Invalid("Fixed cost amount must be an entity")
    return value


def _fixed_cost_finite_amount(value: float) -> float:
    """Validate the fixed amount of a fixed cost is a finite number."""
    if not math.isfinite(value):
        raise probatio.Invalid("Fixed cost amount must be a finite number")
    return value


def _fixed_cost_ensure_single_amount(val: dict[str, Any]) -> dict[str, Any]:
    """Ensure a fixed cost has exactly one amount."""
    if (val["number_amount"] is None) == (val["entity_amount"] is None):
        raise probatio.Invalid(
            "Define either an entity or a fixed number for the amount"
        )
    return val


FIXED_COST_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Required("id"): probatio.All(str, probatio.Length(min=1)),
            probatio.Required("type"): probatio.In(("grid", "gas", "water", "heat")),
            probatio.Required("name"): probatio.All(str, probatio.Length(min=1)),
            probatio.Optional("number_amount", default=None): probatio.Any(
                None, probatio.All(probatio.Coerce(float), _fixed_cost_finite_amount)
            ),
            probatio.Optional("entity_amount", default=None): probatio.Any(
                None, probatio.All(str, _fixed_cost_entity_id)
            ),
            probatio.Required("period"): probatio.In(("day", "month", "year")),
        }
    ),
    _fixed_cost_ensure_single_amount,
)

FIXED_COSTS_SCHEMA = probatio.All(
    [FIXED_COST_SCHEMA], _generate_unique_value_validator("id")
)


def _migrate_legacy_grid_to_unified(
    old_grid: dict[str, Any],
) -> list[dict[str, Any]]:
    """Migrate legacy grid format (flow_from/flow_to/power arrays) to unified format.

    Each grid connection can have any combination of import, export, and power -
    all are optional as long as at least one is configured.

    Migration pairs arrays by index position:
    - flow_from[i], flow_to[i], and power[i] combine into grid connection i
    - If arrays have different lengths, missing entries get None for that field
    - The number of grid connections equals
      max(len(flow_from), len(flow_to), len(power))
    """
    flow_from = old_grid.get("flow_from", [])
    flow_to = old_grid.get("flow_to", [])
    power_list = old_grid.get("power", [])

    new_sources: list[dict[str, Any]] = []
    # Number of grid connections = max length across all three arrays
    # If all arrays are empty, don't create any grid sources
    max_len = max(len(flow_from), len(flow_to), len(power_list))
    if max_len == 0:
        return []

    for i in range(max_len):
        source: dict[str, Any] = {"type": "grid"}

        # Import fields from flow_from
        if i < len(flow_from):
            ff = flow_from[i]
            source["stat_energy_from"] = ff.get("stat_energy_from") or None
            source["stat_cost"] = ff.get("stat_cost")
            source["entity_energy_price"] = ff.get("entity_energy_price")
            source["number_energy_price"] = ff.get("number_energy_price")
        else:
            # Export-only entry - set import to None (validation will flag this)
            source["stat_energy_from"] = None
            source["stat_cost"] = None
            source["entity_energy_price"] = None
            source["number_energy_price"] = None

        # Export fields from flow_to
        if i < len(flow_to):
            ft = flow_to[i]
            source["stat_energy_to"] = ft.get("stat_energy_to")
            source["stat_compensation"] = ft.get("stat_compensation")
            source["entity_energy_price_export"] = ft.get("entity_energy_price")
            source["number_energy_price_export"] = ft.get("number_energy_price")
        else:
            source["stat_energy_to"] = None
            source["stat_compensation"] = None
            source["entity_energy_price_export"] = None
            source["number_energy_price_export"] = None

        # Power config at index i goes to grid connection at index i
        if i < len(power_list):
            power = power_list[i]
            if "power_config" in power:
                source["power_config"] = power["power_config"]
            if "stat_rate" in power:
                source["stat_rate"] = power["stat_rate"]

        new_sources.append(source)

    return new_sources


def _is_legacy_grid_format(source: dict[str, Any]) -> bool:
    """Check if a grid source is in the legacy format."""
    return source.get("type") == "grid" and "flow_from" in source


class _NativeRemovalLandedError(Exception):
    """A native removal replaced the file before its writer reported an error."""


class _EnergyPreferencesStore(storage.Store[EnergyPreferences]):
    """Energy preferences store with migration support."""

    persisted: EnergyPreferences | None = None
    restart_required = False
    _removal: EnergyPreferences | None = None

    @override
    async def async_load(self) -> EnergyPreferences | None:
        """Remember the native snapshot loaded from disk."""
        self.persisted = await super().async_load()
        return self.persisted

    async def async_save_removal(self, data: EnergyPreferences) -> None:
        """Write a native removal and reconcile a failed write under the lock."""
        self._removal = data
        try:
            await self.async_save_immediately(data)
        finally:
            self._removal = None

    @override
    async def _async_write_data(self, data: dict) -> None:
        """Record the snapshot only after the writer succeeds."""
        # A writer can replace the file before reporting a sync failure.
        self.persisted = None
        candidate = self._removal if data.get("data") is self._removal else None
        preimage: bytes | None = None
        preimage_known = False
        if candidate is not None:
            try:
                preimage = await self.hass.async_add_executor_job(self.read_native)
            except OSError:
                _LOGGER.debug("Unable to read %s before saving", self.path)
            else:
                preimage_known = True
        try:
            await super()._async_write_data(data)
        except (OSError, WriteError) as err:
            if candidate is not None:
                await self._async_reconcile_removal(
                    candidate, preimage, preimage_known, err
                )
            raise
        self.persisted = data["data"]

    @callback
    def async_schedule_save(self, preferences: EnergyPreferences) -> None:
        """Queue native preferences for a delayed write."""
        self.async_delay_save(lambda: preferences, 60)

    async def _async_reconcile_removal(
        self,
        candidate: EnergyPreferences,
        preimage: bytes | None,
        preimage_known: bool,
        err: Exception,
    ) -> None:
        """Check the failed removal before a queued writer can replace it."""
        try:
            landed, unchanged = await self.hass.async_add_executor_job(
                self._removal_readback, candidate, preimage
            )
        except (OSError, SerializationError, RuntimeError) as read_err:
            self._fence(err, read_err)
        if landed:
            # Replace any queued snapshot before releasing the write lock.
            self.async_schedule_save(candidate)
            raise _NativeRemovalLandedError from err
        if not preimage_known or not unchanged:
            self._fence(err)

    def _removal_readback(
        self, candidate: EnergyPreferences, preimage: bytes | None
    ) -> tuple[bool, bool]:
        """Check whether disk matches the removal or the previous bytes."""
        on_disk = self.read_native()
        return on_disk == self.encode(candidate), on_disk == preimage

    def _fence(self, err: Exception, read_err: Exception | None = None) -> NoReturn:
        """Stop every queued write from replacing bytes we cannot account for."""
        self.make_read_only()
        self.restart_required = True
        _LOGGER.warning(
            "Unable to confirm what was saved to %s; restart Home Assistant "
            "before editing Energy preferences",
            self.path,
            exc_info=read_err or err,
        )
        raise ThermalSystemError(
            "storage_unavailable",
            "Energy preferences may have changed on disk. "
            "Restart Home Assistant before editing Energy preferences.",
        ) from err

    def read_native(self) -> bytes | None:
        """Read the raw file, or None if it is absent."""
        try:
            return Path(self.path).read_bytes()
        except FileNotFoundError:
            return None

    def encode(self, data: EnergyPreferences) -> bytes:
        """Encode data exactly as saving it writes it."""
        _mode, encoded = self._prepare_data(
            {
                "version": self.version,
                "minor_version": self.minor_version,
                "key": self.key,
                "data": data,
            }
        )
        return encoded.encode() if isinstance(encoded, str) else encoded

    def holds(self, data: EnergyPreferences) -> bool | None:
        """Check the file holds exactly what saving data writes; None if absent."""
        if (on_disk := self.read_native()) is None:
            return None
        return on_disk == self.encode(data)

    @override
    async def _async_migrate_func(
        self,
        old_major_version: int,
        old_minor_version: int,
        old_data: dict[str, Any],
    ) -> dict[str, Any]:
        """Migrate to the new version."""
        data = old_data
        if old_major_version == 1 and old_minor_version < 2:
            # Add device_consumption_water field if it doesn't exist
            data.setdefault("device_consumption_water", [])

        if old_major_version == 1 and old_minor_version < 3:
            # Migrate legacy grid format to unified format
            new_sources: list[dict[str, Any]] = []
            for source in data.get("energy_sources", []):
                if _is_legacy_grid_format(source):
                    # Convert legacy grid to multiple unified grid sources
                    new_sources.extend(_migrate_legacy_grid_to_unified(source))
                else:
                    new_sources.append(source)
            data["energy_sources"] = new_sources

        if old_major_version == 1 and old_minor_version < 4:
            # Add device_consumption_gas field if it doesn't exist
            data.setdefault("device_consumption_gas", [])

        if old_major_version == 1 and old_minor_version < 5:
            for source in data.get("energy_sources", []):
                source.pop("cost_adjustment_day", None)

        if old_major_version == 1 and old_minor_version < 6:
            data.setdefault("fixed_costs", [])

        if old_major_version == 1 and old_minor_version < 7:
            sources = []
            for source in data.get("energy_sources", []):
                power_config = source.get("power_config")
                if power_config and not all(
                    valid_entity_id(sensor.lower())
                    for sensor in power_transform_sensors(power_config)
                ):
                    del source["power_config"]
                    source.pop("stat_rate", None)
                    if source["type"] == "grid" and not (
                        source.get("stat_energy_from") or source.get("stat_energy_to")
                    ):
                        continue
                sources.append(source)
            data["energy_sources"] = sources

        if old_major_version == 1 and old_minor_version < 8:
            data.setdefault("device_consumption_heat", [])

        return data


def _valid_thermal_systems(value: object) -> TypeGuard[dict[str, ThermalSystem]]:
    """Validate persisted attachments without changing revisions or links."""
    if not isinstance(value, dict):
        return False

    for output, system in value.items():
        if (
            not isinstance(output, str)
            or not isinstance(system, dict)
            or system.keys() - {"revision", "retired", "heating"}
            or not isinstance(revision := system.get("revision"), str)
            or not revision
        ):
            return False
        if "retired" in system:
            if system["retired"] is not True or "heating" in system:
                return False
        if "heating" not in system:
            continue
        heating = system["heating"]
        if (
            not isinstance(heating, dict)
            or heating.keys() != {"input", "effective_from"}
            or not isinstance(start := heating["effective_from"], str)
        ):
            return False
        try:
            effective_from = dt_util.parse_datetime(start)
        except ValueError:
            return False
        if effective_from is None or effective_from.tzinfo is None:
            return False
        thermal_input = heating["input"]
        if (
            not isinstance(thermal_input, dict)
            or thermal_input.keys() != {"type", "stat_consumption"}
            or thermal_input["type"] != "electricity"
            or not isinstance(stat := thermal_input["stat_consumption"], str)
            or not (
                valid_entity_id(stat) or recorder.statistics.valid_statistic_id(stat)
            )
        ):
            return False
    return True


class _ThermalSystemsStore(storage.Store[dict[str, ThermalSystem]]):
    """Store versioned thermal attachments separately from native preferences."""

    @override
    def _valid_envelope(
        self, data: JsonValueType
    ) -> TypeGuard[dict[str, JsonValueType]]:
        """Require positive integer versions before Store compares them."""
        return (
            isinstance(data, dict)
            and type(major := data.get("version")) is int
            and major > 0
            and type(minor := data.get("minor_version", 1)) is int
            and minor > 0
        )

    @override
    async def async_save(self, data: dict[str, ThermalSystem]) -> None:
        """Finish a commit admitted before STOP without deferring its write."""
        await self.async_save_immediately(data)

    def file_stamp(self) -> tuple[int, int, int, int, int] | None:
        """Identify the active file without parsing it or using Store's cache."""
        try:
            stat = os.stat(self.path, follow_symlinks=False)
        except FileNotFoundError:
            return None
        return (
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
        )

    @override
    async def _async_migrate_func(
        self, old_major_version: int, old_minor_version: int, old_data: Any
    ) -> dict[str, ThermalSystem]:
        # Store would otherwise rewrite a newer minor version on load.
        raise HomeAssistantError("Unsupported thermal storage version")

    @override
    async def _async_move_corrupt(self, postfix: str) -> str:
        """Recheck the file before Store reports JSON corruption."""
        has_store, backups = await self.hass.async_add_executor_job(
            self.inspect_storage, postfix
        )
        expected = f"{self.path}{postfix}"
        if has_store or expected not in backups:
            raise HomeAssistantError("Thermal system storage changed during quarantine")
        return expected

    def storage_files(self) -> tuple[bool, tuple[str, ...]]:
        """Check for active or unclassified storage and confirmed backups."""
        directory, filename = os.path.split(self.path)
        prefix = f"{filename}.corrupt."
        recovery_prefix = f"{filename}.recovery."
        try:
            with os.scandir(directory) as entries:
                has_store = False
                backups = []
                for entry in entries:
                    if entry.name == filename or entry.name.startswith(recovery_prefix):
                        has_store = True
                    elif entry.name.startswith(prefix) and entry.is_file(
                        follow_symlinks=False
                    ):
                        backups.append(entry.path)
        except FileNotFoundError:
            return False, ()
        # A writer holding the old inode can make a backup usable again.
        has_store = has_store or any(map(self._is_recoverable, backups))
        return has_store, tuple(sorted(backups))

    def recovery_files(self) -> tuple[str, ...]:
        """List the files kept next to the active path for manual recovery."""
        directory, filename = os.path.split(self.path)
        with os.scandir(directory) as entries:
            return tuple(
                sorted(
                    entry.path
                    for entry in entries
                    if entry.name.startswith(f"{filename}.")
                )
            )

    def preserve_before_setup(self) -> str:
        """Keep the old snapshot before the atomic thermal write replaces it."""
        preserved = f"{self.path}.preserved.{uuid4().hex}"
        os.link(self.path, preserved, follow_symlinks=False)
        return preserved

    def restore_after_setup_failure(self, preserved: str) -> None:
        """Put the old snapshot back after native preferences failed to land."""
        os.replace(preserved, self.path)

    def _is_recoverable(self, path: str, *, decode_error_only: bool = False) -> bool:
        """Treat bytes that cannot be read as possibly recoverable."""
        try:
            return not self._is_corrupt(path, decode_error_only=decode_error_only)
        except OSError:
            return True

    def _restore_unless_corrupt(
        self, src: str, preserved: str, *, decode_error_only: bool
    ) -> bool:
        """Link usable bytes back to a free active path and keep a copy."""
        if not self._is_recoverable(src, decode_error_only=decode_error_only):
            return False
        with suppress(FileExistsError):
            os.link(src, self.path, follow_symlinks=False)
        os.rename(src, preserved)
        return True

    def _is_corrupt(self, path: str, *, decode_error_only: bool) -> bool:
        """Check the current bytes without treating read errors as corruption."""
        try:
            envelope = json_loads(Path(path).read_bytes())
        except JSON_DECODE_EXCEPTIONS:
            return True
        return not decode_error_only and not (
            self._valid_envelope(envelope)
            and (
                envelope["version"] != self.version
                or envelope.get("minor_version", 1) != self.minor_version
                or _valid_thermal_systems(envelope.get("data"))
            )
        )

    def inspect_storage(
        self, postfix: str | None = None
    ) -> tuple[bool, tuple[str, ...]]:
        """Quarantine an invalid on-disk snapshot and preserve its raw bytes."""
        has_store, backups = self.storage_files()
        if not has_store:
            return False, backups

        path = self.path
        try:
            before = os.stat(path, follow_symlinks=False)
        except FileNotFoundError:
            # A previous attempt may have left unclassified bytes to recover.
            return True, backups
        if not stat_util.S_ISREG(before.st_mode):
            return True, backups
        decode_error_only = postfix is not None
        if not self._is_corrupt(path, decode_error_only=decode_error_only):
            return True, backups
        token = uuid4().hex
        recovery = f"{path}.recovery.{token}"
        preserved = f"{path}.preserved.{token}"
        if not move_file_if_unchanged(path, recovery, before):
            if os.path.lexists(path):
                with suppress(FileNotFoundError):
                    os.rename(recovery, preserved)
            return True, backups
        if self._restore_unless_corrupt(
            recovery, preserved, decode_error_only=decode_error_only
        ):
            return True, backups
        backup = path + (postfix or f".corrupt.{uuid4().hex}")
        os.rename(recovery, backup)
        # A writer that opened the file before it moved can still change it.
        if self._restore_unless_corrupt(
            backup, preserved, decode_error_only=decode_error_only
        ):
            return True, backups
        _LOGGER.warning("Invalid thermal system storage saved as %s", backup)
        has_store, _ = self.storage_files()
        return has_store, (backup,)

    async def async_save_recovery(self, systems: dict[str, ThermalSystem]) -> None:
        """Create a replacement only if the active path is still absent."""
        mode, encoded = self._prepare_data(
            {
                "version": self.version,
                "minor_version": self.minor_version,
                "key": self.key,
                "data": systems,
            }
        )
        await self.hass.async_add_executor_job(
            partial(write_utf8_file_atomic, mode=mode, overwrite=False),
            self.path,
            encoded,
        )
        self._io.async_invalidate_cache()


class EnergyManager:
    """Manage the instance energy prefs."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize energy manager."""
        self._hass = hass
        self._store = _EnergyPreferencesStore(
            hass,
            STORAGE_VERSION,
            STORAGE_KEY,
            minor_version=STORAGE_MINOR_VERSION,
            atomic_writes=True,
        )
        self._thermal_store = _ThermalSystemsStore(
            hass, THERMAL_STORAGE_VERSION, THERMAL_STORAGE_KEY, atomic_writes=True
        )
        self._update_lock = asyncio.Lock()
        # Separate from the update lock so a commit can proceed while listeners run.
        self._notify_lock = asyncio.Lock()
        self.data: EnergyPreferences | None = None
        self._thermal_systems: dict[str, ThermalSystem] = {}
        self._thermal_storage_available = False
        self._thermal_quarantined = False
        self._thermal_prune_pending = False
        self._update_listeners: list[Callable[[], Awaitable]] = []

    async def async_initialize(self) -> None:
        """Initialize the energy integration."""
        self.data = await self._store.async_load()
        backups: tuple[str, ...] = ()
        load_error: Exception | None = None
        try:
            try:
                systems = await self._thermal_store.async_load()
            except KeyError, TypeError:
                # A malformed Store envelope can fail before returning its payload.
                systems = None
            if _valid_thermal_systems(systems):
                self._thermal_systems = systems
                self._thermal_storage_available = True
                self._async_clear_core_thermal_corruption_issues()
            else:
                has_store, backups = await self._hass.async_add_executor_job(
                    self._thermal_store.inspect_storage
                )
                self._thermal_quarantined = bool(backups) and not has_store
                self._thermal_storage_available = systems is None and not (
                    has_store or backups
                )
        except (HomeAssistantError, OSError) as err:
            load_error = err
        if self._thermal_quarantined:
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                THERMAL_STORAGE_CORRUPT,
                is_fixable=True,
                severity=ir.IssueSeverity.ERROR,
                translation_key=THERMAL_STORAGE_CORRUPT,
                translation_placeholders={
                    "backup_path": ", ".join(backups),
                    "original_path": self._thermal_store.path,
                },
            )
        else:
            ir.async_delete_issue(self._hass, DOMAIN, THERMAL_STORAGE_CORRUPT)
        ir.async_delete_issue(self._hass, DOMAIN, THERMAL_STORAGE_RESTART_REQUIRED)
        if not self._thermal_storage_available and not self._thermal_quarantined:
            path = self._thermal_store.path
            try:
                files = ", ".join(
                    await self._hass.async_add_executor_job(
                        self._thermal_store.recovery_files
                    )
                )
            except OSError:
                files = f"{path}.*"
            _LOGGER.warning(
                "Thermal system storage %s is unavailable; stop Home Assistant "
                "before repairing it and inspect these recovery files: %s",
                path,
                files or "none",
                exc_info=load_error,
            )
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                THERMAL_STORAGE_UNAVAILABLE,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=THERMAL_STORAGE_UNAVAILABLE,
                translation_placeholders={"original_path": path},
            )
        else:
            ir.async_delete_issue(self._hass, DOMAIN, THERMAL_STORAGE_UNAVAILABLE)
        # A missing native store does not establish that its outputs were removed.
        # We can only detect removals on older Core if the output is still absent.
        if (
            self._thermal_storage_available
            and self.data is not None
            and (
                pruned := self._thermal_presence_changes(
                    outputs := self._heat_outputs(self.data)
                )
            )
        ):
            # A native-first retarget can leave its new output without a revision.
            pruned.update(
                {
                    output: {"revision": uuid4().hex}
                    for output in outputs - self._thermal_systems.keys()
                }
            )
            try:
                await self._async_save_thermal_systems(pruned)
            except ThermalSystemError:
                self._thermal_prune_pending = True
            except OSError, WriteError, SerializationError, RuntimeError:
                _LOGGER.warning(
                    "Unable to persist orphaned thermal link cleanup", exc_info=True
                )
                self._thermal_systems.update(pruned)
                # Retry before saving native preferences.
                self._thermal_prune_pending = True
        # The power sensors may have been renamed while energy was not loaded
        self._async_refresh_power_stat_rates()
        self._hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            self._async_entity_registry_updated,
            event_filter=self._async_filter_power_sensor_registry_updated,
        )

    async def async_recover_thermal_storage(
        self,
    ) -> Literal["already_reset", "no_longer_quarantined"] | None:
        """Reset quarantined attachments after explicit confirmation."""
        async with self._update_lock:
            if not self._thermal_quarantined:
                return (
                    "already_reset"
                    if self._thermal_storage_available
                    else "no_longer_quarantined"
                )
            has_store, backups = await self._hass.async_add_executor_job(
                self._thermal_store.storage_files
            )
            if not has_store and backups:
                outputs = (
                    self._heat_outputs(self.data) if self.data is not None else set()
                )
                try:
                    await self._async_commit_thermal_systems(
                        {output: {"revision": uuid4().hex} for output in outputs},
                        recovering=True,
                    )
                except FileExistsError:
                    pass
                else:
                    return None

            self._thermal_quarantined = False
            ir.async_delete_issue(self._hass, DOMAIN, THERMAL_STORAGE_CORRUPT)
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                THERMAL_STORAGE_RESTART_REQUIRED,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=THERMAL_STORAGE_RESTART_REQUIRED,
            )
            return "no_longer_quarantined"

    @callback
    def _async_filter_power_sensor_registry_updated(
        self, event_data: er.EventEntityRegistryUpdatedData
    ) -> bool:
        """Filter for power sensors being created or getting a new entity_id."""
        if event_data["action"] == "update":
            if "entity_id" not in event_data["changes"]:
                return False
        elif event_data["action"] != "create":
            return False
        entry = er.async_get(self._hass).async_get(event_data["entity_id"])
        return entry is not None and entry.platform == DOMAIN

    async def _async_entity_registry_updated(
        self, event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        """Handle a power sensor being created or getting a new entity_id."""
        async with self._update_lock:
            self._async_refresh_power_stat_rates()

    @callback
    def _async_refresh_power_stat_rates(self) -> None:
        """Point stat_rate of power transform configs at the actual entity_id."""
        if self.data is None or self._store.restart_required:
            return
        energy_sources = self._process_energy_sources(self.data["energy_sources"])
        if energy_sources == self.data["energy_sources"]:
            return
        data = self.data.copy()
        data["energy_sources"] = energy_sources
        self._async_save(data)

    @staticmethod
    def default_preferences() -> EnergyPreferences:
        """Return default preferences."""
        return {
            "energy_sources": [],
            "device_consumption": [],
            "device_consumption_water": [],
            "device_consumption_gas": [],
            "device_consumption_heat": [],
            "fixed_costs": [],
        }

    async def async_update(
        self,
        update: EnergyPreferencesUpdate
        | Callable[[EnergyPreferences], EnergyPreferencesUpdate],
        *,
        source_type_replacements: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        """Apply preferences under lock, optionally replacing individual source types.

        A partial_save error means the native preferences changed on disk.
        Reload the current preferences before retrying.
        """
        async with self._update_lock:
            self._require_native_storage()
            if self.data is None:
                # Any first native save would skip retiring unreadable orphan links.
                self._require_thermal_storage()
                data = EnergyManager.default_preferences()
            else:
                data = self.data.copy()

            if callable(update):
                update = update(data)

            for key in (
                "device_consumption",
                "device_consumption_water",
                "device_consumption_gas",
                "device_consumption_heat",
                "fixed_costs",
            ):
                if key in update:
                    data[key] = update[key]

            if source_type_replacements:
                untouched = [
                    source
                    for source in data["energy_sources"]
                    if source["type"] not in source_type_replacements
                ]
                replacements = [
                    {**source, "type": source_type}
                    for source_type, sources in source_type_replacements.items()
                    for source in sources
                ]
                validated = ENERGY_SOURCE_SCHEMA([*untouched, *replacements])
                data["energy_sources"] = [
                    *untouched,
                    *self._process_energy_sources(validated[len(untouched) :]),
                ]
            elif "energy_sources" in update:
                data["energy_sources"] = self._process_energy_sources(
                    update["energy_sources"]
                )

            thermal_changes = None
            removed = set()
            reset_orphans = False
            if (
                self.data is None
                or source_type_replacements
                or "energy_sources" in update
            ):
                outputs = self._heat_outputs(data)
                previous_outputs = (
                    self._heat_outputs(self.data) if self.data is not None else set()
                )
                if self._thermal_storage_available:
                    removed = previous_outputs - outputs
                    reset_orphans = self.data is None and bool(self._thermal_systems)
                    changes: dict[str, ThermalSystem]
                    if reset_orphans:
                        # Without native preferences, no surviving revision has an
                        # authoritative output, even if this save adds it again.
                        changes = {
                            output: (
                                {"revision": uuid4().hex}
                                if output in outputs
                                else {"revision": uuid4().hex, "retired": True}
                            )
                            for output in self._thermal_systems.keys() | outputs
                        }
                    else:
                        changes = self._thermal_presence_changes(
                            outputs, removed, outputs - previous_outputs
                        )
                    # Unrelated edits can go through while a retirement is pending;
                    # an exact resubmit retries it.
                    if changes or (
                        self._thermal_prune_pending
                        and (outputs != previous_outputs or data == self.data)
                    ):
                        thermal_changes = changes
                elif previous_outputs != outputs:
                    self._require_thermal_storage()

            if thermal_changes is None:
                self._async_save(data)
            else:
                try:
                    await self._async_save_thermal_systems(
                        thermal_changes,
                        data,
                        native_first=bool(removed),
                        reset_orphans=reset_orphans,
                    )
                except asyncio.CancelledError, ThermalSystemError:
                    if self.data is data:
                        self._async_schedule_update_notification()
                    raise
        try:
            await self._async_notify_updates()
        except asyncio.CancelledError:
            if (task := asyncio.current_task()) is not None and task.cancelling():
                self._async_schedule_update_notification()
            raise

    @callback
    def _async_schedule_update_notification(self) -> None:
        """Notify listeners for a committed update without an awaiting caller."""
        if not self._hass.is_stopping:
            self._hass.async_create_task(
                self._async_notify_updates(),
                "energy preference update listeners",
                eager_start=False,
            )

    @callback
    def _async_save(self, data: EnergyPreferences) -> None:
        """Schedule a native preferences save."""
        self.data = data
        self._store.async_schedule_save(data)

    async def _async_notify_updates(self) -> None:
        """Notify listeners after a preference update, one batch at a time."""
        if not self._update_listeners:
            return
        async with self._notify_lock:
            # Let every listener settle before a later batch can start.
            results = await asyncio.gather(
                *(listener() for listener in self._update_listeners),
                return_exceptions=True,
            )
        for result in results:
            if isinstance(result, BaseException):
                raise result

    @staticmethod
    def _heat_outputs(data: EnergyPreferences) -> set[str]:
        """Get the statistic IDs anchoring thermal attachments."""
        return {
            source["stat_energy_from"]
            for source in data["energy_sources"]
            if source["type"] == "heat"
        }

    def _thermal_presence_changes(
        self,
        outputs: set[str],
        removed: Iterable[str] = (),
        added: Iterable[str] = (),
    ) -> dict[str, ThermalSystem]:
        """Assign revisions to new and retired Heat outputs."""
        retired = {
            output
            for output, system in self._thermal_systems.items()
            if "retired" in system
        }
        absent = (self._thermal_systems.keys() - outputs - retired).union(removed)
        return {
            **{
                output: {"revision": self._thermal_systems[output]["revision"]}
                for output in retired & outputs
            },
            **{output: {"revision": uuid4().hex, "retired": True} for output in absent},
            **{
                output: {"revision": uuid4().hex}
                for output in set(added) - self._thermal_systems.keys()
            },
        }

    @callback
    def _async_clear_core_thermal_corruption_issues(self) -> None:
        """Clear persistent Core repairs after a successful load or reset."""
        registry = ir.async_get(self._hass)
        for (domain, issue_id), issue in list(registry.issues.items()):
            if (
                domain == HOMEASSISTANT_DOMAIN
                and issue.translation_key == "storage_corruption"
                and issue.is_persistent
                and (paths := issue.translation_placeholders)
                and paths.get("storage_key") == self._thermal_store.key
                and paths.get("original_path") == self._thermal_store.path
            ):
                registry.async_delete(domain, issue_id)

    async def _async_save_thermal_systems(
        self,
        changes: dict[str, ThermalSystem],
        preferences: EnergyPreferences | None = None,
        *,
        flush_preferences: EnergyPreferences | None = None,
        native_first: bool = False,
        reset_orphans: bool = False,
    ) -> None:
        """Persist thermal changes before publishing them."""
        self._require_thermal_storage()
        await self._async_commit_thermal_systems(
            {**self._thermal_systems, **changes},
            preferences,
            flush_preferences=flush_preferences,
            native_first=native_first,
            reset_orphans=reset_orphans,
        )

    async def _async_restore_thermal_snapshot(self, preserved: str | None) -> None:
        """Put back the thermal snapshot replaced by a failed initial setup."""
        if preserved is None:
            return
        try:
            await self._hass.async_add_executor_job(
                self._thermal_store.restore_after_setup_failure, preserved
            )
        except OSError:
            self._thermal_storage_available = False
            _LOGGER.warning(
                "Unable to restore the previous thermal snapshot; "
                "it remains available at %s. Restart Home Assistant before "
                "editing Energy preferences",
                preserved,
                exc_info=True,
            )

    async def _async_save_initial_preferences(
        self,
        preferences: EnergyPreferences,
        systems: dict[str, ThermalSystem],
        preserved: str | None,
    ) -> None:
        """Match live state to what a failed initial save left on disk."""
        try:
            await self._store.async_save_immediately(preferences)
        except (OSError, WriteError, SerializationError, RuntimeError) as err:
            try:
                landed = await self._hass.async_add_executor_job(
                    self._store.holds, preferences
                )
            except OSError, SerializationError, RuntimeError:
                landed = False
            if landed is None:
                await self._async_restore_thermal_snapshot(preserved)
            elif landed:
                # The bytes may not be durable, so rewrite them later.
                self._async_save(preferences)
                self._thermal_systems = systems
                self._thermal_prune_pending = False
                raise ThermalSystemError(
                    "partial_save",
                    "Energy preferences changed on disk, but the write reported "
                    "an error. Reload Energy preferences before retrying.",
                ) from err
            else:
                self._thermal_storage_available = False
                _LOGGER.warning(
                    "Unable to confirm what was saved to %s; restart Home Assistant "
                    "before editing Energy preferences (previous thermal snapshot: %s)",
                    self._store.path,
                    preserved or "none",
                )
            raise

    async def _async_preserve_thermal_snapshot(self) -> str:
        """Keep the original links intact if the backup cannot be created."""
        try:
            return await self._hass.async_add_executor_job(
                self._thermal_store.preserve_before_setup
            )
        except OSError as err:
            _LOGGER.warning("Unable to preserve thermal system storage", exc_info=True)
            raise ThermalSystemError(
                "storage_unavailable",
                "Could not create a backup of the existing Heat links. No changes "
                "were made. Check storage permissions and use a configuration "
                "filesystem that supports hard links before retrying.",
            ) from err

    async def _async_commit_native_removal(
        self, preferences: EnergyPreferences, systems: dict[str, ThermalSystem]
    ) -> None:
        """Reconcile a native removal before reporting a write failure."""
        try:
            await self._store.async_save_removal(preferences)
        except _NativeRemovalLandedError as err:
            # Publish what is already visible on disk. A later write must
            # retire the revision before making the output available again.
            self.data = preferences
            self._thermal_systems = systems
            self._thermal_prune_pending = True
            raise ThermalSystemError(
                "partial_save",
                "Energy preferences changed on disk, but the write reported "
                "an error. Reload Energy preferences before retrying.",
            ) from err
        except OSError, WriteError, SerializationError, RuntimeError:
            if self.data is not None:
                self._async_save(self.data)
            raise

    async def _async_thermal_file_stamp(self) -> tuple[int, int, int, int, int] | None:
        """Verify we can observe the sidecar before changing it."""
        try:
            return await self._hass.async_add_executor_job(
                self._thermal_store.file_stamp
            )
        except OSError as err:
            self._thermal_storage_available = False
            raise ThermalSystemError(
                "storage_unavailable",
                "Unable to read thermal system storage. "
                "Restart Home Assistant before editing Heat links.",
            ) from err

    async def _async_check_failed_thermal_write(
        self, stamp: tuple[int, int, int, int, int] | None, err: Exception
    ) -> None:
        """Reject further revisions unless the active file remained unchanged."""
        try:
            unchanged = stamp == await self._hass.async_add_executor_job(
                self._thermal_store.file_stamp
            )
        except OSError:
            unchanged = False
        if not unchanged:
            self._thermal_storage_available = False
            _LOGGER.warning(
                "Thermal system storage may have changed after a failed write; "
                "restart Home Assistant before editing Heat links: %s",
                err,
            )
            raise ThermalSystemError(
                "storage_unavailable",
                "Thermal system storage may have changed. "
                "Restart Home Assistant before editing Heat links.",
            ) from err

    async def _async_commit_thermal_systems(
        self,
        systems: dict[str, ThermalSystem],
        preferences: EnergyPreferences | None = None,
        *,
        recovering: bool = False,
        flush_preferences: EnergyPreferences | None = None,
        native_first: bool = False,
        reset_orphans: bool = False,
    ) -> None:
        """Track the save through completion before publishing its results."""

        async def drain(_event: Event) -> None:
            await asyncio.wait((task,))

        @callback
        def retry_pending_preferences() -> None:
            # A failed write may have consumed the last accepted delayed save.
            if self.data is not None and self._store.persisted is not self.data:
                self._async_save(self.data)

        async def write_with_retry(write: Awaitable[None]) -> None:
            try:
                await write
            except OSError, WriteError, SerializationError, RuntimeError:
                retry_pending_preferences()
                raise

        async def commit() -> None:
            if self._hass.is_stopping:
                raise ThermalSystemError(
                    "storage_unavailable",
                    "Thermal system storage cannot save during shutdown",
                )
            unsubscribe = self._hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, drain)
            try:
                if (
                    flush_preferences is not None
                    and self._store.persisted is not flush_preferences
                ):
                    await write_with_retry(
                        self._store.async_save_immediately(flush_preferences)
                    )
                if preferences is not None and native_first:
                    if self._thermal_prune_pending:
                        # A prior retirement must be durable before its output can
                        # appear in another native snapshot.
                        await write_with_retry(
                            self._thermal_store.async_save(self._thermal_systems)
                        )
                        self._thermal_prune_pending = False
                    await self._async_commit_native_removal(preferences, systems)

                preserved = None
                if reset_orphans and any(
                    "heating" in system for system in self._thermal_systems.values()
                ):
                    # Writing native first could revive an old link after restart.
                    # Keep the original file recoverable before retiring its links.
                    preserved = await self._async_preserve_thermal_snapshot()
                if recovering:
                    await write_with_retry(
                        self._thermal_store.async_save_recovery(systems)
                    )
                else:
                    # A preserved first save can roll back. Native-first cleanup
                    # already publishes the accepted native state and retries.
                    check_thermal_write = preserved is None and not native_first
                    thermal_stamp = (
                        await self._async_thermal_file_stamp()
                        if check_thermal_write
                        else None
                    )
                    try:
                        await self._thermal_store.async_save(systems)
                    except (
                        OSError,
                        WriteError,
                        SerializationError,
                        RuntimeError,
                    ) as err:
                        if preferences is None or not native_first:
                            # Native preferences were not attempted yet.
                            await self._async_restore_thermal_snapshot(preserved)
                            retry_pending_preferences()
                            if check_thermal_write:
                                await self._async_check_failed_thermal_write(
                                    thermal_stamp, err
                                )
                            raise
                        # Native membership is already durable. Keep removed
                        # links hidden and retry retirement before any re-add.
                        self.data = preferences
                        self._thermal_systems = systems
                        self._thermal_prune_pending = True
                        _LOGGER.warning(
                            "Unable to save thermal link cleanup after saving Energy preferences",
                            exc_info=True,
                        )
                        raise ThermalSystemError(
                            "partial_save",
                            "Energy preferences were saved, but thermal link cleanup "
                            "could not be saved. Reload Energy preferences and retry "
                            "the save.",
                        ) from err

                if preferences is not None and reset_orphans:
                    await self._async_save_initial_preferences(
                        preferences, systems, preserved
                    )

                self._thermal_systems = systems
                self._thermal_prune_pending = False
                if recovering:
                    self._thermal_storage_available = True
                    self._thermal_quarantined = False
                    ir.async_delete_issue(self._hass, DOMAIN, THERMAL_STORAGE_CORRUPT)
                    self._async_clear_core_thermal_corruption_issues()
                if preferences is not None:
                    if native_first or reset_orphans:
                        self.data = preferences
                    else:
                        self._async_save(preferences)
            finally:
                unsubscribe()

        # Core must track the task before Store submits its executor write.
        task = self._hass.async_create_task(
            commit(), "energy thermal storage commit", eager_start=False
        )
        cancellation = None
        # Keep the caller's lock held even if it is cancelled repeatedly.
        while not task.done():
            try:
                await asyncio.wait((task,))
            except asyncio.CancelledError as err:
                if cancellation is None:
                    cancellation = err

        try:
            task.result()
        finally:
            if cancellation is not None:
                raise cancellation

    def _require_native_storage(self) -> None:
        """Raise if the native file may differ from the published preferences."""
        if self._store.restart_required:
            raise ThermalSystemError(
                "storage_unavailable",
                "Energy preferences may have changed on disk. "
                "Restart Home Assistant before editing Energy preferences.",
            )

    def _require_thermal_storage(self) -> None:
        """Raise if thermal storage could not be loaded."""
        if not self._thermal_storage_available:
            raise ThermalSystemError(
                "storage_unavailable", "Thermal system storage is unavailable"
            )

    @staticmethod
    def _thermal_input_config_status(
        data: EnergyPreferences,
        systems: dict[str, ThermalSystem],
        output: str,
        stat: str,
    ) -> ThermalInputStatus:
        """Check that the statistic belongs to a dedicated electrical device."""
        if (
            any(
                (
                    source["type"] in ("heat", "gas", "grid", "solar", "water")
                    and source.get("stat_energy_from") == stat
                )
                or (
                    source["type"] in ("grid", "home")
                    and source.get("stat_energy_to") == stat
                )
                or (
                    source["type"] == "battery"
                    and (
                        stat
                        in (
                            source.get("stat_energy_from"),
                            source.get("stat_energy_to"),
                        )
                        or any(source.get(key) == stat for key, _ in BATTERY_DIRECTIONS)
                    )
                )
                for source in data["energy_sources"]
            )
            or any(
                device["stat_consumption"] == stat
                for device in chain(
                    data.get("device_consumption_heat", []),
                    data.get("device_consumption_gas", []),
                    data.get("device_consumption_water", []),
                )
            )
            or any(
                device.get("included_in_stat") == stat
                for device in data["device_consumption"]
            )
            or any(
                other != output
                and "heating" in system
                and system["heating"]["input"]["stat_consumption"] == stat
                for other, system in systems.items()
            )
        ):
            return "ambiguous"
        if not any(
            device["stat_consumption"] == stat for device in data["device_consumption"]
        ):
            return "not_configured"
        return "available"

    async def _async_thermal_statistics(
        self, ids: set[str]
    ) -> dict[str, ThermalInputStatus]:
        """Check Recorder metadata for cumulative energy statistics."""
        if not ids:
            return {}
        return {
            metadata["statistic_id"]: (
                "available"
                if metadata["has_sum"]
                and metadata["statistics_unit_of_measurement"] in UnitOfEnergy
                else "invalid"
            )
            for metadata in await recorder.statistics.async_list_statistic_ids(
                self._hass, ids
            )
        }

    @callback
    def _async_thermal_status(
        self, stat: str, statistics: dict[str, ThermalInputStatus]
    ) -> ThermalInputStatus:
        """Check metadata and current entity availability."""
        status = statistics.get(stat, "unavailable")
        if status != "available" or not valid_entity_id(stat):
            return status
        if not recorder.is_entity_recorded(self._hass, stat):
            return "invalid"
        if (state := self._hass.states.get(stat)) is None or state.state in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            return "unavailable"
        try:
            value = float(state.state)
        except ValueError:
            return "invalid"
        if not math.isfinite(value) or value < 0:
            return "invalid"
        attributes = state.attributes
        if (
            attributes.get(EntityStateAttribute.DEVICE_CLASS)
            != sensor.SensorDeviceClass.ENERGY
            or attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
            not in UnitOfEnergy
        ):
            return "invalid"
        state_class = attributes.get(sensor.SensorEntityCapabilityAttribute.STATE_CLASS)
        if state_class not in (
            sensor.SensorStateClass.TOTAL,
            sensor.SensorStateClass.TOTAL_INCREASING,
        ):
            return "invalid"
        return "available"

    async def async_get_thermal_systems(self) -> dict[str, ThermalSystemStatus]:
        """Read configured output attachments and their input status."""
        self._require_thermal_storage()
        if self.data is None:
            return {}
        data = self.data
        systems = self._thermal_systems
        outputs = self._heat_outputs(data)
        statistics = await self._async_thermal_statistics(
            {
                system["heating"]["input"]["stat_consumption"]
                for output, system in systems.items()
                if output in outputs and "heating" in system
            }
        )
        result: dict[str, ThermalSystemStatus] = {}
        for output, system in systems.items():
            if output not in outputs:
                continue
            entry: ThermalSystemStatus = {"revision": system["revision"]}
            if "heating" in system:
                heating = system["heating"]
                stat = heating["input"]["stat_consumption"]
                status = self._thermal_input_config_status(data, systems, output, stat)
                if status == "available":
                    status = self._async_thermal_status(stat, statistics)
                entry["heating"] = {**heating, "status": status}
            result[output] = entry
        return result

    async def async_mutate_thermal_system(
        self, output: str, revision: str | None, thermal_input: ThermalInput | None
    ) -> ThermalSystemStatus:
        """Compare and set a heating attachment against the latest preferences."""
        self._require_thermal_storage()
        stat = thermal_input["stat_consumption"] if thermal_input is not None else None
        statistics = await self._async_thermal_statistics({stat} if stat else set())

        async with self._update_lock:
            self._require_native_storage()
            data = self.data
            if data is None or output not in self._heat_outputs(data):
                raise ThermalSystemError("not_found", "Heat output is not configured")

            # Revision-only entries keep stale edits from relinking an unlinked output.
            current = self._thermal_systems.get(output)
            if revision != (current["revision"] if current else None):
                raise ThermalSystemError(
                    "conflict", "Thermal system revision has changed"
                )

            new_revision = uuid4().hex
            system: ThermalSystem = {"revision": new_revision}
            result: ThermalSystemStatus = {"revision": new_revision}

            if thermal_input is not None and stat is not None:
                status = self._thermal_input_config_status(
                    data, self._thermal_systems, output, stat
                )
                if status == "available":
                    status = statistics.get(stat, "unavailable")
                if status != "available":
                    raise ThermalSystemError(
                        status, _THERMAL_INPUT_ERROR_MESSAGES[status]
                    )

                # Valid recorded statistics can be linked while the entity is offline.
                status = self._async_thermal_status(stat, statistics)
                if status == "invalid":
                    raise ThermalSystemError(
                        status, _THERMAL_INPUT_ERROR_MESSAGES[status]
                    )

                effective_from = dt_util.utcnow().isoformat()
                if (
                    current is not None
                    and "heating" in current
                    and current["heating"]["input"] == thermal_input
                ):
                    effective_from = current["heating"]["effective_from"]
                heating: ThermalHeating = {
                    "input": thermal_input,
                    "effective_from": effective_from,
                }
                system["heating"] = heating
                result["heating"] = {
                    **heating,
                    "status": status,
                }

            # An unlink only needs the native output to exist on disk, not any
            # newer unrelated edits. A link needs the current meter settings too.
            persisted = self._store.persisted
            needs_native_flush = (
                thermal_input is not None
                or persisted is None
                or output not in self._heat_outputs(persisted)
            )
            await self._async_save_thermal_systems(
                {output: system}, flush_preferences=data if needs_native_flush else None
            )
        return result

    def _power_sensor_entity_id(self, source_type: str, config: PowerConfig) -> str:
        """Return the entity_id of a power transform sensor.

        The generated entity_id is only a suggestion, the sensor may have been
        renamed or registered with another entity_id.
        """
        from .helpers import (  # noqa: PLC0415
            generate_power_sensor_entity_id,
            generate_power_sensor_unique_id,
        )

        unique_id = generate_power_sensor_unique_id(source_type, config)
        if entity_id := er.async_get(self._hass).async_get_entity_id(
            Platform.SENSOR, DOMAIN, unique_id
        ):
            return entity_id
        return generate_power_sensor_entity_id(source_type, config)

    def _process_energy_sources(self, sources: list[SourceType]) -> list[SourceType]:
        """Process energy sources and set stat_rate for power configs."""
        processed: list[SourceType] = []
        for source in sources:
            if source["type"] == "battery":
                source = self._process_battery_power(
                    source, self._power_sensor_entity_id
                )
            elif source["type"] == "grid":
                source = self._process_grid_power(source, self._power_sensor_entity_id)
            processed.append(source)
        return processed

    def _process_battery_power(
        self,
        source: BatterySourceType,
        generate_entity_id: Callable[[str, PowerConfig], str],
    ) -> BatterySourceType:
        """Set stat_rate for battery if power_config is specified."""
        if "power_config" not in source:
            return source

        config = source["power_config"]

        # If power_config has stat_rate (standard), just use it directly
        if "stat_rate" in config:
            return {**source, "stat_rate": config["stat_rate"]}

        # For inverted or two-sensor config, set stat_rate to the power sensor
        return {**source, "stat_rate": generate_entity_id("battery", config)}

    def _process_grid_power(
        self,
        source: GridSourceType,
        generate_entity_id: Callable[[str, PowerConfig], str],
    ) -> GridSourceType:
        """Set stat_rate for grid if power_config is specified."""
        if "power_config" not in source:
            return source

        config = source["power_config"]

        # If power_config has stat_rate (standard), just use it directly
        if "stat_rate" in config:
            return {**source, "stat_rate": config["stat_rate"]}

        # For inverted or two-sensor config, set stat_rate to the power sensor
        return {**source, "stat_rate": generate_entity_id("grid", config)}

    @callback
    def async_listen_updates(self, update_listener: Callable[[], Awaitable]) -> None:
        """Listen for data updates."""
        self._update_listeners.append(update_listener)
