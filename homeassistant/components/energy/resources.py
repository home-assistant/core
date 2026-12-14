"""Resources that the Energy integration meters."""

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, cast, override

import probatio

from homeassistant.components.recorder.statistics import UNIT_CLASS_TO_UNIT_CONVERTER
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    UnitOfEnergy,
    UnitOfPower,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.util.unit_conversion import BaseUnitConverter
from homeassistant.util.unit_system import METRIC_SYSTEM, UnitSystem

from .const import BATTERY_DIRECTIONS
from .data import (
    BATTERY_SOURCE_SCHEMA,
    GRID_SOURCE_SCHEMA,
    HOME_SOURCE_SCHEMA,
    LEGACY_DEVICE_CONSUMPTION_SCHEMA,
    LEGACY_SOURCE_TYPES,
    SOLAR_SOURCE_SCHEMA,
    BatterySourceType,
    DeviceConsumption,
    GridSourceType,
    SourceType,
    build_fixed_cost_schema,
    build_meter_source_schema,
    check_type_limits,
    generate_unique_value_validator,
    is_source,
    source_from_legacy,
    validate_battery_stat_uniqueness,
    validate_grid_stat_uniqueness,
)

if TYPE_CHECKING:
    from .validate import ValidationContext, ValidationIssues

ENERGY_UNIT_ERROR = "entity_unexpected_unit_energy"
ENERGY_PRICE_UNIT_ERROR = "entity_unexpected_unit_energy_price"
POWER_UNIT_ERROR = "entity_unexpected_unit_power"
GAS_UNIT_ERROR = "entity_unexpected_unit_gas"
GAS_PRICE_UNIT_ERROR = "entity_unexpected_unit_gas_price"
WATER_UNIT_ERROR = "entity_unexpected_unit_water"
WATER_PRICE_UNIT_ERROR = "entity_unexpected_unit_water_price"
VOLUME_FLOW_RATE_UNIT_ERROR = "entity_unexpected_unit_volume_flow_rate"


@dataclass(frozen=True, slots=True, kw_only=True)
class UnitClassSpec:
    """Sensors of one unit class that measure a resource."""

    unit_class: str
    device_classes: tuple[SensorDeviceClass, ...]
    units: tuple[str, ...]
    default_metric: str
    default_imperial: str
    unit_error: str
    price_unit_error: str | None = None
    combined_rate_unit: str | None = None

    @property
    def converter(self) -> type[BaseUnitConverter]:
        """Return the converter of the unit class."""
        return UNIT_CLASS_TO_UNIT_CONVERTER[self.unit_class]


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceAdapter:
    """Adapter to allow sources and their flows to be used as sensors."""

    resource: str
    source_type: str
    # The source type before storage version 2, which the unique IDs keep
    id_prefix: str
    flow_type: str | None
    stat_energy_key: str
    total_money_key: str
    translation_key: str
    entity_id_suffix: str
    entity_price_key: str = "entity_energy_price"
    number_price_key: str = "number_energy_price"


ENERGY_UNITS: Final = UnitClassSpec(
    unit_class="energy",
    device_classes=(SensorDeviceClass.ENERGY,),
    units=tuple(UnitOfEnergy),
    default_metric=UnitOfEnergy.KILO_WATT_HOUR,
    default_imperial=UnitOfEnergy.KILO_WATT_HOUR,
    unit_error=ENERGY_UNIT_ERROR,
    price_unit_error=ENERGY_PRICE_UNIT_ERROR,
)
GAS_ENERGY_UNITS: Final = replace(
    ENERGY_UNITS, unit_error=GAS_UNIT_ERROR, price_unit_error=GAS_PRICE_UNIT_ERROR
)
GAS_VOLUME_UNITS: Final = UnitClassSpec(
    unit_class="volume",
    device_classes=(SensorDeviceClass.GAS,),
    units=(
        UnitOfVolume.CENTUM_CUBIC_FEET,
        UnitOfVolume.CUBIC_FEET,
        UnitOfVolume.CUBIC_METERS,
        UnitOfVolume.LITERS,
        UnitOfVolume.MILLE_CUBIC_FEET,
    ),
    default_metric=UnitOfVolume.CUBIC_METERS,
    default_imperial=UnitOfVolume.CUBIC_FEET,
    unit_error=GAS_UNIT_ERROR,
    price_unit_error=GAS_PRICE_UNIT_ERROR,
)
WATER_VOLUME_UNITS: Final = UnitClassSpec(
    unit_class="volume",
    device_classes=(SensorDeviceClass.WATER,),
    units=(
        UnitOfVolume.CENTUM_CUBIC_FEET,
        UnitOfVolume.CUBIC_FEET,
        UnitOfVolume.CUBIC_METERS,
        UnitOfVolume.GALLONS,
        UnitOfVolume.LITERS,
        UnitOfVolume.MILLE_CUBIC_FEET,
    ),
    default_metric=UnitOfVolume.CUBIC_METERS,
    default_imperial=UnitOfVolume.GALLONS,
    unit_error=WATER_UNIT_ERROR,
    price_unit_error=WATER_PRICE_UNIT_ERROR,
)
POWER_UNITS: Final = UnitClassSpec(
    unit_class="power",
    device_classes=(SensorDeviceClass.POWER,),
    units=tuple(UnitOfPower),
    default_metric=UnitOfPower.KILO_WATT,
    default_imperial=UnitOfPower.KILO_WATT,
    unit_error=POWER_UNIT_ERROR,
    combined_rate_unit=UnitOfPower.WATT,
)
VOLUME_FLOW_RATE_UNITS: Final = UnitClassSpec(
    unit_class="volume_flow_rate",
    device_classes=(SensorDeviceClass.VOLUME_FLOW_RATE,),
    units=tuple(UnitOfVolumeFlowRate),
    default_metric=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
    default_imperial=UnitOfVolumeFlowRate.GALLONS_PER_MINUTE,
    unit_error=VOLUME_FLOW_RATE_UNIT_ERROR,
    combined_rate_unit=UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class EnergyResource:
    """A resource that is metered, like gas or water.

    The defaults describe a resource that is measured by meter sources with an
    optional price, like gas, water and heat.
    """

    key: str
    usage_unit_classes: tuple[UnitClassSpec, ...]
    rate_unit_class: UnitClassSpec | None = None
    default_price_unit_from_system: bool = False
    supports_fixed_cost: bool = True

    @property
    def unit_error(self) -> str:
        """Return the issue of a usage sensor with an unexpected unit."""
        return self.usage_unit_classes[0].unit_error

    @property
    def price_unit_error(self) -> str:
        """Return the issue of a price entity with an unexpected unit."""
        return cast(str, self.usage_unit_classes[0].price_unit_error)

    @property
    def price_unit_mismatch_error(self) -> str:
        """Return the issue of a price unit of another unit class than the meter."""
        return f"entity_{self.key}_price_unit_mismatch"

    @property
    def usage_units(self) -> tuple[str, ...]:
        """Return the units of the usage sensors."""
        return tuple(unit for spec in self.usage_unit_classes for unit in spec.units)

    @property
    def price_units(self) -> tuple[str, ...]:
        """Return the unit suffixes of the price entities."""
        return tuple(f"/{unit}" for unit in self.usage_units)

    def usage_converter(self, unit: str) -> type[BaseUnitConverter]:
        """Return the converter of one of the usage units."""
        return next(
            spec.converter for spec in self.usage_unit_classes if unit in spec.units
        )

    def default_price_unit(self, unit_system: UnitSystem) -> str | None:
        """Return the unit of a price without a unit, None to not convert it."""
        if len(self.usage_unit_classes) > 1:
            return None
        spec = self.usage_unit_classes[0]
        if self.default_price_unit_from_system and unit_system is not METRIC_SYSTEM:
            return spec.default_imperial
        return spec.default_metric

    def source_schemas(self) -> dict[str, Any]:
        """Return the schemas of the source types of the resource."""
        return {"meter": build_meter_source_schema(self.key)}

    def validate_source_list(self, sources: list[SourceType]) -> list[SourceType]:
        """Validate the sources of all resources together."""
        return sources

    def cost_adapters(self) -> tuple[SourceAdapter, ...]:
        """Return the adapters of the cost sensors of a source."""
        return (
            SourceAdapter(
                resource=self.key,
                source_type="meter",
                id_prefix=self.key,
                flow_type=None,
                stat_energy_key="stat_energy_from",
                total_money_key="stat_cost",
                translation_key="cost",
                entity_id_suffix="cost",
            ),
        )

    def validate_source(
        self,
        ctx: ValidationContext,
        source: SourceType,
        sources: list[SourceType],
        issues: ValidationIssues,
    ) -> None:
        """Validate a meter source."""
        meter = cast(dict[str, Any], source)
        stat_energy_from: str = meter["stat_energy_from"]
        ctx.usage_stat(stat_energy_from, self.usage_unit_classes, issues)
        self._validate_costs(ctx, meter, self.cost_adapters()[0], issues)
        if (stat_rate := meter.get("stat_rate")) and self.rate_unit_class:
            ctx.rate_stat(stat_rate, self.rate_unit_class, issues)

    def validate_device(
        self,
        ctx: ValidationContext,
        device: DeviceConsumption,
        issues: ValidationIssues,
    ) -> None:
        """Validate a device that uses the resource."""
        ctx.usage_stat(device["stat_consumption"], self.usage_unit_classes, issues)
        if (stat_rate := device.get("stat_rate")) and self.rate_unit_class:
            ctx.rate_stat(stat_rate, self.rate_unit_class, issues)

    def _validate_costs(
        self,
        ctx: ValidationContext,
        source: dict[str, Any],
        adapter: SourceAdapter,
        issues: ValidationIssues,
    ) -> None:
        """Validate the cost statistic or the price of a usage statistic."""
        stat_energy: str = source[adapter.stat_energy_key]
        entity_price = source.get(adapter.entity_price_key)
        if (stat_cost := source.get(adapter.total_money_key)) is not None:
            ctx.cost_stat(stat_cost, issues)
        elif entity_price is not None:
            ctx.price_entity(entity_price, self, issues)
            if len(self.usage_unit_classes) > 1:
                ctx.price_unit_mismatch(stat_energy, entity_price, self, issues)
        if entity_price is not None or source.get(adapter.number_price_key) is not None:
            ctx.auto_generated_cost(stat_energy, issues)


@dataclass(frozen=True, slots=True, kw_only=True)
class ElectricityResource(EnergyResource):
    """Electricity, with grid, solar, battery and home sources."""

    @override
    def source_schemas(self) -> dict[str, Any]:
        """Return the schemas of the electricity source types."""
        return {
            "meter": GRID_SOURCE_SCHEMA,
            "production": SOLAR_SOURCE_SCHEMA,
            "storage": BATTERY_SOURCE_SCHEMA,
            "home": HOME_SOURCE_SCHEMA,
        }

    @override
    def validate_source_list(self, sources: list[SourceType]) -> list[SourceType]:
        """Validate the home limit and the statistics shared by sources."""
        return validate_battery_stat_uniqueness(
            validate_grid_stat_uniqueness(check_type_limits(sources))
        )

    @override
    def cost_adapters(self) -> tuple[SourceAdapter, ...]:
        """Return the adapters of the grid import cost and export compensation."""
        return (
            SourceAdapter(
                resource=self.key,
                source_type="meter",
                id_prefix="grid",
                flow_type=None,
                stat_energy_key="stat_energy_from",
                total_money_key="stat_cost",
                translation_key="cost",
                entity_id_suffix="cost",
            ),
            SourceAdapter(
                resource=self.key,
                source_type="meter",
                id_prefix="grid",
                flow_type=None,
                stat_energy_key="stat_energy_to",
                total_money_key="stat_compensation",
                translation_key="compensation",
                entity_id_suffix="compensation",
                entity_price_key="entity_energy_price_export",
                number_price_key="number_energy_price_export",
            ),
        )

    @override
    def validate_source(
        self,
        ctx: ValidationContext,
        source: SourceType,
        sources: list[SourceType],
        issues: ValidationIssues,
    ) -> None:
        """Validate a grid, solar, home or battery source."""
        if source["type"] == "meter":
            self._validate_grid(ctx, cast(GridSourceType, source), issues)
        elif source["type"] == "production":
            ctx.usage_stat(source["stat_energy_from"], self.usage_unit_classes, issues)
        elif source["type"] == "home":
            ctx.usage_stat(source["stat_energy_to"], self.usage_unit_classes, issues)
            if stat_rate := source.get("stat_rate"):
                ctx.rate_stat(stat_rate, POWER_UNITS, issues)
        elif source["type"] == "storage":
            self._validate_battery(ctx, source, sources, issues)

    def _validate_grid(
        self, ctx: ValidationContext, source: GridSourceType, issues: ValidationIssues
    ) -> None:
        """Validate the meters, costs and power of a grid connection."""
        grid = cast(dict[str, Any], source)
        for adapter in self.cost_adapters():
            if stat_energy := grid.get(adapter.stat_energy_key):
                ctx.usage_stat(stat_energy, self.usage_unit_classes, issues)
                self._validate_costs(ctx, grid, adapter, issues)
        if stat_rate := source.get("stat_rate"):
            ctx.rate_stat(stat_rate, POWER_UNITS, issues)

    def _validate_battery(
        self,
        ctx: ValidationContext,
        source: BatterySourceType,
        sources: list[SourceType],
        issues: ValidationIssues,
    ) -> None:
        """Validate the meters of a battery and the sources its flows need."""
        for stat in (
            source.get("stat_energy_from"),
            source.get("stat_energy_to"),
            *(source.get(energy_key) for energy_key, _ in BATTERY_DIRECTIONS),
        ):
            if stat is not None:
                ctx.usage_stat(stat, self.usage_unit_classes, issues)

        if rate_config := source.get("rate_config"):
            for _, power_key in BATTERY_DIRECTIONS:
                if (stat_rate := rate_config.get(power_key)) is not None:
                    ctx.rate_stat(stat_rate, POWER_UNITS, issues, check_negative=True)

        grids = [
            cast(GridSourceType, grid)
            for grid in sources
            if is_source(grid, "electricity", "meter")
        ]
        # The dashboard has nowhere to draw a flow from or to a missing source
        for stat, has_source, issue_type in (
            (
                source.get("stat_energy_from_grid"),
                any(grid["stat_energy_from"] is not None for grid in grids),
                "battery_from_grid_without_grid_import",
            ),
            (
                source.get("stat_energy_to_grid"),
                any(grid["stat_energy_to"] is not None for grid in grids),
                "battery_to_grid_without_grid_export",
            ),
            (
                source.get("stat_energy_from_solar"),
                any(is_source(solar, "electricity", "production") for solar in sources),
                "battery_from_solar_without_solar",
            ),
        ):
            if stat is not None and not has_source:
                issues.add_issue(ctx.hass, issue_type, stat)


ENERGY_RESOURCES: Final[dict[str, EnergyResource]] = {
    resource.key: resource
    for resource in (
        ElectricityResource(
            key="electricity",
            usage_unit_classes=(ENERGY_UNITS,),
            rate_unit_class=POWER_UNITS,
        ),
        EnergyResource(
            key="gas",
            usage_unit_classes=(GAS_ENERGY_UNITS, GAS_VOLUME_UNITS),
            rate_unit_class=VOLUME_FLOW_RATE_UNITS,
        ),
        EnergyResource(
            key="water",
            usage_unit_classes=(WATER_VOLUME_UNITS,),
            rate_unit_class=VOLUME_FLOW_RATE_UNITS,
            default_price_unit_from_system=True,
        ),
        EnergyResource(
            key="heat",
            usage_unit_classes=(ENERGY_UNITS,),
            rate_unit_class=POWER_UNITS,
        ),
    )
}


def _validate_source_lists(value: list[SourceType]) -> list[SourceType]:
    """Validate the sources with the rules of each resource."""
    for resource in ENERGY_RESOURCES.values():
        value = resource.validate_source_list(value)
    return value


ENERGY_SOURCE_SCHEMA: Final = probatio.All(
    probatio.Schema(
        [
            probatio.TaggedUnion(
                "resource",
                {
                    key: probatio.TaggedUnion("type", resource.source_schemas())
                    for key, resource in ENERGY_RESOURCES.items()
                },
            )
        ]
    ),
    _validate_source_lists,
)


def _source_from_legacy(value: Any) -> dict[str, Any]:
    """Return a source of the deprecated format with its resource and type."""
    if not isinstance(value, dict) or value.get("type") not in LEGACY_SOURCE_TYPES:
        raise probatio.Invalid(
            f"Source type must be one of {', '.join(LEGACY_SOURCE_TYPES)}"
        )
    return source_from_legacy(value)


# The deprecated energy_sources format is removed in Home Assistant 2028.1
LEGACY_ENERGY_SOURCE_SCHEMA: Final = probatio.All(
    [_source_from_legacy], ENERGY_SOURCE_SCHEMA
)

DEVICE_CONSUMPTION_SCHEMA: Final = LEGACY_DEVICE_CONSUMPTION_SCHEMA.extend(
    {probatio.Required("resource"): probatio.In(tuple(ENERGY_RESOURCES))}
)

DEVICES_SCHEMA: Final = [DEVICE_CONSUMPTION_SCHEMA]

FIXED_COST_RESOURCES: Final = tuple(
    resource.key
    for resource in ENERGY_RESOURCES.values()
    if resource.supports_fixed_cost
)

FIXED_COST_SCHEMA: Final = build_fixed_cost_schema("resource", FIXED_COST_RESOURCES)

FIXED_COSTS_SCHEMA: Final = probatio.All(
    [FIXED_COST_SCHEMA], generate_unique_value_validator("id")
)
