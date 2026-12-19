"""Validate the energy preferences provide valid data."""

from collections.abc import Mapping, Sequence
import dataclasses
import functools
import math
from typing import cast

from homeassistant.components import recorder, sensor
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, EntityStateAttribute
from homeassistant.core import HomeAssistant, callback, valid_entity_id

from . import data
from .const import DOMAIN
from .resources import (
    ENERGY_PRICE_UNIT_ERROR,
    ENERGY_RESOURCES,
    ENERGY_UNIT_ERROR,
    ENERGY_UNITS,
    GAS_PRICE_UNIT_ERROR,
    GAS_UNIT_ERROR,
    GAS_VOLUME_UNITS,
    POWER_UNIT_ERROR,
    POWER_UNITS,
    SOURCE_TYPE_TO_RESOURCE,
    VOLUME_FLOW_RATE_UNIT_ERROR,
    VOLUME_FLOW_RATE_UNITS,
    WATER_PRICE_UNIT_ERROR,
    WATER_UNIT_ERROR,
    WATER_VOLUME_UNITS,
    EnergyResource,
    UnitClassSpec,
)

FIXED_COST_UNIT_ERROR = "entity_unexpected_unit_fixed_cost"


def _get_placeholders(hass: HomeAssistant, issue_type: str) -> dict[str, str] | None:
    currency = hass.config.currency
    if issue_type == ENERGY_UNIT_ERROR:
        return {"energy_units": ", ".join(ENERGY_UNITS.units)}
    if issue_type == ENERGY_PRICE_UNIT_ERROR:
        return {
            "price_units": ", ".join(
                f"{currency}{unit}"
                for unit in ENERGY_RESOURCES["electricity"].price_units
            ),
        }
    if issue_type == POWER_UNIT_ERROR:
        return {"power_units": ", ".join(POWER_UNITS.units)}
    if issue_type == GAS_UNIT_ERROR:
        return {
            "energy_units": ", ".join(ENERGY_UNITS.units),
            "gas_units": ", ".join(GAS_VOLUME_UNITS.units),
        }
    if issue_type == GAS_PRICE_UNIT_ERROR:
        return {
            "price_units": ", ".join(
                f"{currency}{unit}" for unit in ENERGY_RESOURCES["gas"].price_units
            ),
        }
    if issue_type == WATER_UNIT_ERROR:
        return {"water_units": ", ".join(WATER_VOLUME_UNITS.units)}
    if issue_type == WATER_PRICE_UNIT_ERROR:
        return {
            "price_units": ", ".join(
                f"{currency}{unit}" for unit in ENERGY_RESOURCES["water"].price_units
            ),
        }
    if issue_type == FIXED_COST_UNIT_ERROR:
        return {"currency": currency}
    if issue_type == VOLUME_FLOW_RATE_UNIT_ERROR:
        return {"flow_rate_units": ", ".join(VOLUME_FLOW_RATE_UNITS.units)}
    return None


@dataclasses.dataclass(slots=True)
class ValidationIssue:
    """Error or warning message."""

    type: str
    affected_entities: set[tuple[str, float | str | None]] = dataclasses.field(
        default_factory=set
    )
    translation_placeholders: dict[str, str] | None = None


@dataclasses.dataclass(slots=True)
class ValidationIssues:
    """Container for validation issues."""

    issues: dict[str, ValidationIssue] = dataclasses.field(default_factory=dict)

    def __init__(self) -> None:
        """Container for validiation issues."""
        self.issues = {}

    def add_issue(
        self,
        hass: HomeAssistant,
        issue_type: str,
        affected_entity: str,
        detail: float | str | None = None,
    ) -> None:
        """Add an issue for an entity."""
        if not (issue := self.issues.get(issue_type)):
            self.issues[issue_type] = issue = ValidationIssue(issue_type)
            issue.translation_placeholders = _get_placeholders(hass, issue_type)
        issue.affected_entities.add((affected_entity, detail))


@dataclasses.dataclass(slots=True)
class EnergyPreferencesValidation:
    """Dictionary holding validation information."""

    energy_sources: list[ValidationIssues] = dataclasses.field(default_factory=list)
    device_consumption: list[ValidationIssues] = dataclasses.field(default_factory=list)
    device_consumption_water: list[ValidationIssues] = dataclasses.field(
        default_factory=list
    )
    device_consumption_gas: list[ValidationIssues] = dataclasses.field(
        default_factory=list
    )
    device_consumption_heat: list[ValidationIssues] = dataclasses.field(
        default_factory=list
    )
    fixed_costs: list[ValidationIssues] = dataclasses.field(default_factory=list)

    def as_dict(self) -> dict:
        """Return dictionary version."""
        return {
            "energy_sources": [
                [dataclasses.asdict(issue) for issue in issues.issues.values()]
                for issues in self.energy_sources
            ],
            "device_consumption": [
                [dataclasses.asdict(issue) for issue in issues.issues.values()]
                for issues in self.device_consumption
            ],
            "device_consumption_water": [
                [dataclasses.asdict(issue) for issue in issues.issues.values()]
                for issues in self.device_consumption_water
            ],
            "device_consumption_gas": [
                [dataclasses.asdict(issue) for issue in issues.issues.values()]
                for issues in self.device_consumption_gas
            ],
            "device_consumption_heat": [
                [dataclasses.asdict(issue) for issue in issues.issues.values()]
                for issues in self.device_consumption_heat
            ],
            "fixed_costs": [
                [dataclasses.asdict(issue) for issue in issues.issues.values()]
                for issues in self.fixed_costs
            ],
        }


@callback
def _async_validate_stat_common(
    hass: HomeAssistant,
    metadata: dict[str, tuple[int, recorder.models.StatisticMetaData]],
    stat_id: str,
    allowed_device_classes: Sequence[str],
    allowed_units: Mapping[str, Sequence[str]],
    unit_error: str,
    issues: ValidationIssues,
    check_negative: bool = False,
) -> str | None:
    """Validate common aspects of a statistic.

    Returns the entity_id if validation succeeds, None otherwise.
    """
    if stat_id not in metadata:
        issues.add_issue(hass, "statistics_not_defined", stat_id)

    has_entity_source = valid_entity_id(stat_id)

    if not has_entity_source:
        return None

    entity_id = stat_id

    if not recorder.is_entity_recorded(hass, entity_id):
        issues.add_issue(hass, "recorder_untracked", entity_id)
        return None

    if (state := hass.states.get(entity_id)) is None:
        issues.add_issue(hass, "entity_not_defined", entity_id)
        return None

    if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        issues.add_issue(hass, "entity_unavailable", entity_id, state.state)
        return None

    try:
        current_value: float | None = float(state.state)
    except ValueError:
        issues.add_issue(hass, "entity_state_non_numeric", entity_id, state.state)
        return None

    if check_negative and current_value is not None and current_value < 0:
        issues.add_issue(hass, "entity_negative_state", entity_id, current_value)

    device_class = state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
    if device_class not in allowed_device_classes:
        issues.add_issue(
            hass, "entity_unexpected_device_class", entity_id, device_class
        )
    else:
        unit = state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)

        if device_class and unit not in allowed_units.get(device_class, []):
            issues.add_issue(hass, unit_error, entity_id, unit)

    return entity_id


@callback
def _async_validate_usage_stat(
    hass: HomeAssistant,
    metadata: dict[str, tuple[int, recorder.models.StatisticMetaData]],
    stat_id: str,
    allowed_device_classes: Sequence[str],
    allowed_units: Mapping[str, Sequence[str]],
    unit_error: str,
    issues: ValidationIssues,
) -> None:
    """Validate a statistic."""
    entity_id = _async_validate_stat_common(
        hass,
        metadata,
        stat_id,
        allowed_device_classes,
        allowed_units,
        unit_error,
        issues,
        check_negative=True,
    )

    if entity_id is None:
        return

    state = hass.states.get(entity_id)
    assert state is not None
    state_class = state.attributes.get(
        sensor.SensorEntityCapabilityAttribute.STATE_CLASS
    )

    allowed_state_classes = [
        sensor.SensorStateClass.MEASUREMENT,
        sensor.SensorStateClass.TOTAL,
        sensor.SensorStateClass.TOTAL_INCREASING,
    ]
    if state_class not in allowed_state_classes:
        issues.add_issue(hass, "entity_unexpected_state_class", entity_id, state_class)

    if (
        state_class == sensor.SensorStateClass.MEASUREMENT
        and sensor.SensorEntityStateAttribute.LAST_RESET not in state.attributes
    ):
        issues.add_issue(
            hass, "entity_state_class_measurement_no_last_reset", entity_id
        )


@callback
def _async_validate_price_entity(
    hass: HomeAssistant,
    entity_id: str,
    issues: ValidationIssues,
    allowed_units: tuple[str, ...],
    unit_error: str,
) -> None:
    """Validate that the price entity is correct."""
    if (state := hass.states.get(entity_id)) is None:
        issues.add_issue(hass, "entity_not_defined", entity_id)
        return

    try:
        float(state.state)
    except ValueError:
        issues.add_issue(hass, "entity_state_non_numeric", entity_id, state.state)
        return

    unit = state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)

    if unit is None or not unit.endswith(allowed_units):
        issues.add_issue(hass, unit_error, entity_id, unit)


@callback
def _async_validate_price_unit_mismatch(
    hass: HomeAssistant,
    usage_entity_id: str,
    price_entity_id: str,
    resource: EnergyResource,
    issues: ValidationIssues,
) -> None:
    """Validate that the price unit can be converted to the usage unit."""
    if (usage_state := hass.states.get(usage_entity_id)) is None or (
        price_state := hass.states.get(price_entity_id)
    ) is None:
        return

    usage_unit = usage_state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
    price_unit = (
        price_state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) or ""
    )
    price_usage_unit = price_unit.partition("/")[2]
    # Unknown price units are reported by _async_validate_price_entity, and the
    # cost sensor still uses them as a price per meter unit
    usage_spec, price_spec = (
        next((spec for spec in resource.usage_unit_classes if unit in spec.units), None)
        for unit in (usage_unit, price_usage_unit)
    )
    if usage_spec and price_spec and usage_spec.unit_class != price_spec.unit_class:
        issues.add_issue(
            hass, resource.price_unit_mismatch_error, price_entity_id, price_unit
        )


@callback
def _async_validate_power_stat(
    hass: HomeAssistant,
    metadata: dict[str, tuple[int, recorder.models.StatisticMetaData]],
    stat_id: str,
    allowed_device_classes: Sequence[str],
    allowed_units: Mapping[str, Sequence[str]],
    unit_error: str,
    issues: ValidationIssues,
    check_negative: bool = False,
) -> None:
    """Validate a power statistic."""
    entity_id = _async_validate_stat_common(
        hass,
        metadata,
        stat_id,
        allowed_device_classes,
        allowed_units,
        unit_error,
        issues,
        check_negative=check_negative,
    )

    if entity_id is None:
        return

    state = hass.states.get(entity_id)
    assert state is not None
    state_class = state.attributes.get(
        sensor.SensorEntityCapabilityAttribute.STATE_CLASS
    )

    if state_class != sensor.SensorStateClass.MEASUREMENT:
        issues.add_issue(hass, "entity_unexpected_state_class", entity_id, state_class)


@callback
def _async_validate_cost_stat(
    hass: HomeAssistant,
    metadata: dict[str, tuple[int, recorder.models.StatisticMetaData]],
    stat_id: str,
    issues: ValidationIssues,
) -> None:
    """Validate that the cost stat is correct."""
    if stat_id not in metadata:
        issues.add_issue(hass, "statistics_not_defined", stat_id)

    has_entity = valid_entity_id(stat_id)

    if not has_entity:
        return

    if not recorder.is_entity_recorded(hass, stat_id):
        issues.add_issue(hass, "recorder_untracked", stat_id)

    if (state := hass.states.get(stat_id)) is None:
        issues.add_issue(hass, "entity_not_defined", stat_id)
        return

    state_class = state.attributes.get(
        sensor.SensorEntityCapabilityAttribute.STATE_CLASS
    )

    supported_state_classes = [
        sensor.SensorStateClass.MEASUREMENT,
        sensor.SensorStateClass.TOTAL,
        sensor.SensorStateClass.TOTAL_INCREASING,
    ]
    if state_class not in supported_state_classes:
        issues.add_issue(hass, "entity_unexpected_state_class", stat_id, state_class)

    if (
        state_class == sensor.SensorStateClass.MEASUREMENT
        and sensor.SensorEntityStateAttribute.LAST_RESET not in state.attributes
    ):
        issues.add_issue(hass, "entity_state_class_measurement_no_last_reset", stat_id)


@callback
def _async_validate_fixed_cost_entity(
    hass: HomeAssistant, entity_id: str, period: str, issues: ValidationIssues
) -> None:
    """Validate the entity holding the amount of a fixed cost."""
    if (state := hass.states.get(entity_id)) is None:
        issues.add_issue(hass, "entity_not_defined", entity_id)
        return

    try:
        amount = float(state.state)
    except ValueError:
        amount = math.nan
    if not math.isfinite(amount):
        issues.add_issue(hass, "entity_state_non_numeric", entity_id, state.state)
        return

    currency = hass.config.currency
    unit = state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
    # The amount is added as is, so the unit must be the currency itself
    if unit not in (currency, f"{currency}/{period}"):
        issues.add_issue(hass, FIXED_COST_UNIT_ERROR, entity_id, unit)


@callback
def _async_validate_fixed_cost(
    hass: HomeAssistant, fixed_cost: data.FixedCostType, issues: ValidationIssues
) -> None:
    """Validate the amount entity and the sensor of a fixed cost."""
    if (entity_id := fixed_cost["entity_amount"]) is not None:
        _async_validate_fixed_cost_entity(hass, entity_id, fixed_cost["period"], issues)

    if (
        sensor_entity_id := hass.data[DOMAIN]["fixed_cost_sensors"].get(
            fixed_cost["id"]
        )
    ) is not None and not recorder.is_entity_recorded(hass, sensor_entity_id):
        issues.add_issue(hass, "recorder_untracked", sensor_entity_id)


@callback
def _async_validate_auto_generated_cost_entity(
    hass: HomeAssistant, energy_entity_id: str, issues: ValidationIssues
) -> None:
    """Validate that the auto generated cost entity is correct."""
    if energy_entity_id not in hass.data[DOMAIN]["cost_sensors"]:
        # The cost entity has not been setup
        return

    cost_entity_id = hass.data[DOMAIN]["cost_sensors"][energy_entity_id]
    if not recorder.is_entity_recorded(hass, cost_entity_id):
        issues.add_issue(hass, "recorder_untracked", cost_entity_id)


def _allowed_units(
    unit_classes: Sequence[UnitClassSpec],
) -> tuple[tuple[str, ...], dict[str, tuple[str, ...]]]:
    """Return the allowed device classes and their units."""
    units: dict[str, tuple[str, ...]] = {
        device_class: spec.units
        for spec in unit_classes
        for device_class in spec.device_classes
    }
    return tuple(units), units


@dataclasses.dataclass(slots=True)
class ValidationContext:
    """Collect the checks of the energy preferences, to run them together."""

    hass: HomeAssistant
    statistics_metadata: dict[str, tuple[int, recorder.models.StatisticMetaData]] = (
        dataclasses.field(default_factory=dict)
    )
    wanted_statistics_metadata: set[str] = dataclasses.field(default_factory=set)
    validate_calls: list[functools.partial[None]] = dataclasses.field(
        default_factory=list
    )

    def usage_stat(
        self,
        stat_id: str,
        unit_classes: Sequence[UnitClassSpec],
        issues: ValidationIssues,
    ) -> None:
        """Validate a statistic of the usage of a resource."""
        self.wanted_statistics_metadata.add(stat_id)
        self.validate_calls.append(
            functools.partial(
                _async_validate_usage_stat,
                self.hass,
                self.statistics_metadata,
                stat_id,
                *_allowed_units(unit_classes),
                unit_classes[0].unit_error,
                issues,
            )
        )

    def rate_stat(
        self,
        stat_id: str,
        unit_class: UnitClassSpec,
        issues: ValidationIssues,
        check_negative: bool = False,
    ) -> None:
        """Validate a statistic of the rate of a resource, like power."""
        self.wanted_statistics_metadata.add(stat_id)
        self.validate_calls.append(
            functools.partial(
                _async_validate_power_stat,
                self.hass,
                self.statistics_metadata,
                stat_id,
                *_allowed_units((unit_class,)),
                unit_class.unit_error,
                issues,
                check_negative=check_negative,
            )
        )

    def cost_stat(self, stat_id: str, issues: ValidationIssues) -> None:
        """Validate a statistic of costs."""
        self.wanted_statistics_metadata.add(stat_id)
        self.validate_calls.append(
            functools.partial(
                _async_validate_cost_stat,
                self.hass,
                self.statistics_metadata,
                stat_id,
                issues,
            )
        )

    def price_entity(
        self, entity_id: str, resource: EnergyResource, issues: ValidationIssues
    ) -> None:
        """Validate an entity with the price of a resource."""
        self.validate_calls.append(
            functools.partial(
                _async_validate_price_entity,
                self.hass,
                entity_id,
                issues,
                resource.price_units,
                resource.price_unit_error,
            )
        )

    def price_unit_mismatch(
        self,
        usage_entity_id: str,
        price_entity_id: str,
        resource: EnergyResource,
        issues: ValidationIssues,
    ) -> None:
        """Validate the price is per unit of the unit class of the usage."""
        self.validate_calls.append(
            functools.partial(
                _async_validate_price_unit_mismatch,
                self.hass,
                usage_entity_id,
                price_entity_id,
                resource,
                issues,
            )
        )

    def auto_generated_cost(self, stat_id: str, issues: ValidationIssues) -> None:
        """Validate the cost sensor generated for a usage statistic."""
        self.validate_calls.append(
            functools.partial(
                _async_validate_auto_generated_cost_entity, self.hass, stat_id, issues
            )
        )

    async def async_run(self) -> None:
        """Fetch the statistics metadata and run the checks."""
        self.statistics_metadata.update(
            await recorder.get_instance(self.hass).async_add_executor_job(
                functools.partial(
                    recorder.statistics.get_metadata,
                    self.hass,
                    statistic_ids=set(self.wanted_statistics_metadata),
                )
            )
        )
        for call in self.validate_calls:
            call()


async def async_validate(hass: HomeAssistant) -> EnergyPreferencesValidation:
    """Validate the energy configuration."""
    manager: data.EnergyManager = await data.async_get_manager(hass)
    ctx = ValidationContext(hass)
    result = EnergyPreferencesValidation()

    if manager.data is None:
        return result

    sources = manager.data["energy_sources"]
    for source in sources:
        source_result = ValidationIssues()
        result.energy_sources.append(source_result)
        if (resource := SOURCE_TYPE_TO_RESOURCE.get(source["type"])) is not None:
            resource.validate_source(ctx, source, sources, source_result)

    for resource in ENERGY_RESOURCES.values():
        device_results: list[ValidationIssues] = getattr(
            result, resource.device_consumption_key
        )
        devices = cast(
            list[data.DeviceConsumption],
            manager.data.get(resource.device_consumption_key, []),
        )
        for device in devices:
            device_result = ValidationIssues()
            device_results.append(device_result)
            resource.validate_device(ctx, device, device_result)

    for fixed_cost in manager.data.get("fixed_costs", []):
        fixed_cost_result = ValidationIssues()
        result.fixed_costs.append(fixed_cost_result)
        ctx.validate_calls.append(
            functools.partial(
                _async_validate_fixed_cost, hass, fixed_cost, fixed_cost_result
            )
        )

    await ctx.async_run()
    return result
