"""Repairs for the energy integration."""

from collections.abc import Mapping
import functools
from typing import TYPE_CHECKING, Any, cast

from homeassistant.components import recorder
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.const import (
    EntityStateAttribute,
    Platform,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util.unit_conversion import EnergyConverter

from .const import DOMAIN
from .data import (
    EnergyManager,
    EnergyPreferencesUpdate,
    GasSourceType,
    async_get_manager,
)
from .helpers import cost_sensor_unique_id

ISSUE_GAS_IN_ENERGY_UNITS = "gas_in_energy_units"

# Therms are a unit of gas billing
_ENERGY_UNITS = tuple(unit for unit in UnitOfEnergy if unit != UnitOfEnergy.THERM)
_POWER_UNITS = tuple(UnitOfPower)


async def _async_get_units(
    hass: HomeAssistant, statistic_ids: set[str]
) -> dict[str, str | None]:
    """Return the unit of each statistic, from its entity or else its metadata.

    The entity has the unit that the cost sensor prices.
    """
    units: dict[str, str | None] = {}
    for statistic_id in statistic_ids:
        if (state := hass.states.get(statistic_id)) and (
            unit := state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        ) is not None:
            units[statistic_id] = unit
    if missing := statistic_ids - units.keys():
        metadata = await recorder.get_instance(hass).async_add_executor_job(
            functools.partial(
                recorder.statistics.get_metadata, hass, statistic_ids=missing
            )
        )
        units.update(
            (statistic_id, meta.get("unit_of_measurement"))
            for statistic_id, (_, meta) in metadata.items()
        )
    return units


def _gas_sources(manager: EnergyManager) -> list[GasSourceType]:
    """Return the gas sources of the preferences."""
    sources = manager.data["energy_sources"] if manager.data else []
    return [source for source in sources if source["type"] == "gas"]


async def async_check_gas_in_energy_units(
    hass: HomeAssistant, manager: EnergyManager
) -> None:
    """Raise an issue for each gas source measured in energy units."""
    stats = {source["stat_energy_from"] for source in _gas_sources(manager)}
    units = await _async_get_units(hass, stats) if stats else {}
    with ir.async_refresh_issues(
        hass, DOMAIN, issue_id_pattern=f"{ISSUE_GAS_IN_ENERGY_UNITS}_"
    ):
        # Read the sources again, a newer update may have been checked already
        for source in _gas_sources(manager):
            stat_energy_from = source["stat_energy_from"]
            issue_id = f"{ISSUE_GAS_IN_ENERGY_UNITS}_{stat_energy_from}"
            if units.get(stat_energy_from) is None:
                # Unit unknown, keep the issue and its ignore flag
                ir.async_keep_issue(hass, DOMAIN, issue_id)
                continue
            if units[stat_energy_from] not in _ENERGY_UNITS:
                continue
            if not (name := source.get("name", "")):
                state = hass.states.get(stat_energy_from)
                name = state.name if state else stat_energy_from
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                data={"stat_energy_from": stat_energy_from, "name": name},
                is_fixable=True,
                is_persistent=False,
                learn_more_url="https://www.home-assistant.io/docs/energy/",
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_GAS_IN_ENERGY_UNITS,
                translation_placeholders={"name": name},
            )


def _without_flow_rate(
    item: Mapping[str, Any], units: dict[str, str | None]
) -> dict[str, Any]:
    """Return the item without a stat_rate that does not measure power."""
    return {
        key: value
        for key, value in item.items()
        if key != "stat_rate" or units.get(value) in (None, *_POWER_UNITS)
    }


def _async_move_cost_sensor(hass: HomeAssistant, stat_energy_from: str) -> None:
    """Let the heat cost sensor take over the gas cost sensor and its history."""
    entity_registry = er.async_get(hass)
    heat_unique_id = cost_sensor_unique_id(hass, stat_energy_from, "heat")
    if (
        entity_id := entity_registry.async_get_entity_id(
            Platform.SENSOR,
            DOMAIN,
            cost_sensor_unique_id(hass, stat_energy_from, "gas"),
        )
    ) is None or entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, heat_unique_id
    ):
        return
    entity_registry.async_update_entity(entity_id, new_unique_id=heat_unique_id)


async def async_migrate_gas_to_heat(hass: HomeAssistant, stat_energy_from: str) -> bool:
    """Move a gas source to heat.

    The last gas source also takes the gas devices measured in energy units and
    the gas fixed costs along.
    """
    manager = await async_get_manager(hass)
    # Look the units up again if the preferences changed meanwhile
    while True:
        if (prefs := manager.data) is None:
            return False
        all_gas_devices = prefs.get("device_consumption_gas", [])
        stats = {
            stat_energy_from,
            *(device["stat_consumption"] for device in all_gas_devices),
        }
        stats.update(
            stat_rate
            for item in (*_gas_sources(manager), *all_gas_devices)
            if (stat_rate := item.get("stat_rate")) is not None
        )
        units = await _async_get_units(hass, stats)
        if manager.data is prefs:
            break

    gas_sources = _gas_sources(manager)
    source = next(
        (
            source
            for source in gas_sources
            if source["stat_energy_from"] == stat_energy_from
        ),
        None,
    )
    if source is None:
        return False

    last_gas_source = len(gas_sources) == 1
    gas_devices = prefs.get("device_consumption_gas", []) if last_gas_source else []
    heat_source = {**_without_flow_rate(source, units), "type": "heat"}
    # Removed in 2022.10, only the gas schema still drops it
    heat_source.pop("entity_energy_from", None)
    # A gas price is per unit of the meter, a heat price per kWh
    if (price := heat_source.get("number_energy_price")) is not None and (
        meter_unit := units.get(stat_energy_from)
    ) in _ENERGY_UNITS:
        heat_source["number_energy_price"] = EnergyConverter.convert(
            price, UnitOfEnergy.KILO_WATT_HOUR, meter_unit
        )

    _async_move_cost_sensor(hass, stat_energy_from)
    update: dict[str, Any] = {
        "energy_sources": [
            heat_source if item is source else item for item in prefs["energy_sources"]
        ]
    }
    if last_gas_source:
        heat_devices = [
            device
            for device in gas_devices
            if units.get(device["stat_consumption"]) in _ENERGY_UNITS
        ]
        update["device_consumption_gas"] = [
            device for device in gas_devices if device not in heat_devices
        ]
        update["device_consumption_heat"] = [
            *prefs.get("device_consumption_heat", []),
            *(_without_flow_rate(device, units) for device in heat_devices),
        ]
        update["fixed_costs"] = [
            {**fixed_cost, "type": "heat"}
            if fixed_cost["type"] == "gas"
            else fixed_cost
            for fixed_cost in prefs.get("fixed_costs", [])
        ]
    await manager.async_update(cast(EnergyPreferencesUpdate, update))
    return True


class GasToHeatRepairFlow(RepairsFlow):
    """Offer to move a gas source measured in energy units to heat."""

    def __init__(self, data: dict[str, Any]) -> None:
        """Initialize the flow."""
        self._stat_energy_from: str = data["stat_energy_from"]
        self._placeholders = {"name": data["name"]}

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ask whether the source is gas or another heat source."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["migrate", "ignore"],
            description_placeholders=self._placeholders,
        )

    async def async_step_migrate(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Move the source to heat."""
        if not await async_migrate_gas_to_heat(self.hass, self._stat_energy_from):
            return self.async_abort(
                reason="source_not_found", description_placeholders=self._placeholders
            )
        return self.async_create_entry(data={})

    async def async_step_ignore(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Keep the source as gas and ignore the issue."""
        if ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id) is None:
            return self.async_abort(
                reason="source_not_found", description_placeholders=self._placeholders
            )
        ir.async_ignore_issue(self.hass, DOMAIN, self.issue_id, True)
        return self.async_abort(
            reason="issue_ignored", description_placeholders=self._placeholders
        )


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create a fix flow."""
    if TYPE_CHECKING:
        assert data is not None
    return GasToHeatRepairFlow(data)
