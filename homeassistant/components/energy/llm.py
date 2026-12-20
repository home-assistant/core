"""LLM tools for the energy integration."""

from typing import TYPE_CHECKING, Any, cast, override
import uuid

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.helpers.typing import VolDictType
from homeassistant.util.json import JsonObjectType, json_loads_object

from .const import (
    BATTERY_DIRECTIONS,
    DEVICE_CONSUMPTION_SCHEMA,
    DOMAIN,
    ELECTRICITY_DEVICE_SCHEMA,
    ELECTRICITY_DEVICES_SCHEMA,
)
from .data import (
    ENERGY_SOURCE_SCHEMA,
    FIXED_COSTS_SCHEMA,
    EnergyManager,
    EnergyPreferences,
    EnergyPreferencesUpdate,
    FixedCostType,
    async_get_manager,
)
from .validate import async_validate

_SOURCE_KEYS = {
    "grid": "grid_sources",
    "solar": "solar_sources",
    "battery": "battery_sources",
    "gas": "gas_sources",
    "water": "water_sources",
    "heat": "heat_sources",
    "home": "home_sources",
}
_DEVICE_KEYS = (
    "device_consumption",
    "device_consumption_water",
    "device_consumption_gas",
    "device_consumption_heat",
)

# The tool parameters only declare the fields, so every LLM can fill them in.
# The schemas of data.py validate the values in async_call.
_STR_OR_NONE = probatio.Any(None, str)
_FLOAT_OR_NONE = probatio.Any(None, probatio.Coerce(float))

_POWER_CONFIG: VolDictType = {
    probatio.Optional("stat_rate"): str,
    probatio.Optional("stat_rate_inverted"): str,
    probatio.Optional("stat_rate_from"): str,
    probatio.Optional("stat_rate_to"): str,
}
_POWER_CONFIG_DESCRIPTION = (
    "Power sensors, used instead of stat_rate: one sensor in stat_rate, one with "
    "the opposite sign in stat_rate_inverted, or one per direction in "
    "stat_rate_from and stat_rate_to."
)
_COSTS: VolDictType = {
    probatio.Optional("stat_cost"): _STR_OR_NONE,
    probatio.Optional("entity_energy_price"): _STR_OR_NONE,
    probatio.Optional("number_energy_price"): _FLOAT_OR_NONE,
}
_COSTS_DESCRIPTION = (
    "The costs come from the statistic in stat_cost, or from a price per unit in "
    "the entity in entity_energy_price or the number in number_energy_price."
)

_GRID_SOURCE: VolDictType = {
    probatio.Optional("stat_energy_from"): _STR_OR_NONE,
    probatio.Optional("stat_energy_to"): _STR_OR_NONE,
    **_COSTS,
    probatio.Optional("stat_compensation"): _STR_OR_NONE,
    probatio.Optional("entity_energy_price_export"): _STR_OR_NONE,
    probatio.Optional("number_energy_price_export"): _FLOAT_OR_NONE,
    probatio.Optional("stat_rate"): str,
    probatio.Optional("power_config", description=_POWER_CONFIG_DESCRIPTION): (
        _POWER_CONFIG
    ),
    probatio.Optional("name"): str,
}
_SOLAR_SOURCE: VolDictType = {
    probatio.Required("stat_energy_from"): str,
    probatio.Optional("stat_rate"): str,
    probatio.Optional("config_entry_solar_forecast"): probatio.Any(None, [str]),
    probatio.Optional("name"): str,
}
_BATTERY_SOURCE: VolDictType = {
    probatio.Optional("stat_energy_from"): str,
    probatio.Optional("stat_energy_to"): str,
    **{probatio.Optional(energy_key): str for energy_key, _ in BATTERY_DIRECTIONS},
    probatio.Optional("stat_rate"): str,
    probatio.Optional("power_config", description=_POWER_CONFIG_DESCRIPTION): {
        **_POWER_CONFIG,
        **{probatio.Optional(power_key): str for _, power_key in BATTERY_DIRECTIONS},
    },
    probatio.Optional("stat_soc"): str,
    probatio.Optional("capacity"): probatio.Coerce(float),
    probatio.Optional("entity_capacity"): str,
    probatio.Optional("name"): str,
}
_METER_SOURCE: VolDictType = {
    probatio.Required("stat_energy_from"): str,
    probatio.Optional("stat_rate"): str,
    **_COSTS,
    probatio.Optional("name"): str,
}
_HOME_SOURCE: VolDictType = {
    probatio.Required("stat_energy_to"): str,
    probatio.Optional("stat_rate"): str,
    probatio.Optional("name"): str,
}
_DEVICE_DESCRIPTION = (
    "devices. stat_consumption is the meter of the device, included_in_stat the "
    "stat_consumption of a device whose meter also measures this device."
)
_FIXED_COST_FIELDS = ("type", "name", "number_amount", "entity_amount", "period")
_FIXED_COST: VolDictType = {
    probatio.Optional("id"): _STR_OR_NONE,
    probatio.Required("type"): str,
    probatio.Required("name"): str,
    probatio.Optional("number_amount"): _FLOAT_OR_NONE,
    probatio.Optional("entity_amount"): _STR_OR_NONE,
    probatio.Required("period"): str,
}

_PARAMETERS = probatio.Schema(
    {
        probatio.Optional(
            "grid_sources",
            description=(
                "Grid connections. stat_energy_from is the meter of the energy from "
                "the grid, stat_energy_to of the energy returned to the grid. "
                f"{_COSTS_DESCRIPTION} stat_compensation, "
                "entity_energy_price_export and number_energy_price_export do the "
                "same for the returned energy."
            ),
        ): [_GRID_SOURCE],
        probatio.Optional(
            "solar_sources",
            description=(
                "Solar panels. stat_energy_from is the meter of the produced energy. "
                "config_entry_solar_forecast lists the config entry IDs of solar "
                "forecast integrations."
            ),
        ): [_SOLAR_SOURCE],
        probatio.Optional(
            "battery_sources",
            description=(
                "Home batteries, measured in total with stat_energy_from "
                "(discharged) and stat_energy_to (charged), or per direction with "
                "stat_energy_from_grid, stat_energy_from_solar, stat_energy_to_home "
                "and stat_energy_to_grid. stat_soc is the state of charge in %, "
                "capacity the usable capacity in kWh, or entity_capacity a sensor "
                "with the usable capacity."
            ),
        ): [_BATTERY_SOURCE],
        probatio.Optional(
            "gas_sources",
            description=(
                "Gas meters. stat_energy_from is the meter of the used gas. "
                f"{_COSTS_DESCRIPTION}"
            ),
        ): [_METER_SOURCE],
        probatio.Optional(
            "water_sources",
            description=(
                "Water meters. stat_energy_from is the meter of the used water. "
                f"{_COSTS_DESCRIPTION}"
            ),
        ): [_METER_SOURCE],
        probatio.Optional(
            "heat_sources",
            description=(
                "Heat meters. stat_energy_from is the meter of the used heat, in "
                f"energy units. {_COSTS_DESCRIPTION} The price is per kWh."
            ),
        ): [_METER_SOURCE],
        probatio.Optional(
            "home_sources",
            description=(
                "At most one meter of all the energy the home uses, in stat_energy_to."
            ),
        ): [_HOME_SOURCE],
        probatio.Optional(
            "device_consumption",
            description=(
                f"Electricity {_DEVICE_DESCRIPTION} Set floor_id on one meter per "
                "floor to measure its total. A floor meter cannot have included_in_stat."
            ),
        ): [ELECTRICITY_DEVICE_SCHEMA],
        probatio.Optional(
            "device_consumption_water", description=f"Water {_DEVICE_DESCRIPTION}"
        ): [DEVICE_CONSUMPTION_SCHEMA],
        probatio.Optional(
            "device_consumption_gas", description=f"Gas {_DEVICE_DESCRIPTION}"
        ): [DEVICE_CONSUMPTION_SCHEMA],
        probatio.Optional(
            "device_consumption_heat", description=f"Heat {_DEVICE_DESCRIPTION}"
        ): [DEVICE_CONSUMPTION_SCHEMA],
        probatio.Optional(
            "fixed_costs",
            description=(
                "Fixed costs, like standing charges, that are charged at the start "
                "of each period. type is grid, gas, water or heat, and period is "
                "day, month or year. The amount per period, in the currency of Home "
                "Assistant, is the number in number_amount or the state of the "
                "entity in entity_amount. id identifies an existing fixed cost: "
                "send it back to change that fixed cost and keep its history. "
                "Without id, a fixed cost takes the id of the current one with the "
                "same type and name when it is clear which one that is. Send a new "
                "id to start a fixed cost with a new history."
            ),
        ): [_FIXED_COST],
    }
)


def _split_by_type(
    preferences: EnergyPreferences, values: list[Any]
) -> dict[str, list[Any]]:
    """Return the values of the energy sources, in the same order, per source type."""
    split: dict[str, list[Any]] = {key: [] for key in _SOURCE_KEYS.values()}
    for source, value in zip(preferences["energy_sources"], values, strict=True):
        split[_SOURCE_KEYS[source["type"]]].append(value)
    return split


def _with_ids(
    current: list[FixedCostType], fixed_costs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return the fixed costs, each with an ID.

    A fixed cost without an ID reuses the ID of a current fixed cost that is the
    same, or else of the only one with the same type and name, so a repeated call
    keeps the sensors. Otherwise it gets a new ID.
    """
    given = {fixed_cost.get("id") for fixed_cost in fixed_costs}
    unclaimed = [existing for existing in current if existing["id"] not in given]
    ids = [fixed_cost.get("id") for fixed_cost in fixed_costs]
    for fields, unique in ((_FIXED_COST_FIELDS, False), (("type", "name"), True)):
        for index, fixed_cost in enumerate(fixed_costs):
            if ids[index]:
                continue
            matches = [
                existing
                for existing in unclaimed
                if all(existing.get(field) == fixed_cost.get(field) for field in fields)
            ]
            if matches and not (unique and len(matches) > 1):
                unclaimed.remove(matches[0])
                ids[index] = matches[0]["id"]
    return [
        {**fixed_cost, "id": fixed_cost_id or str(uuid.uuid4())}
        for fixed_cost, fixed_cost_id in zip(fixed_costs, ids, strict=True)
    ]


def _format_preferences(preferences: EnergyPreferences) -> JsonObjectType:
    """Return the preferences with the energy sources per type, without the type."""
    sources = [
        {key: value for key, value in source.items() if key != "type"}
        for source in preferences["energy_sources"]
    ]
    return cast(
        JsonObjectType,
        {
            **_split_by_type(preferences, sources),
            **{key: preferences.get(key, []) for key in _DEVICE_KEYS},
            "fixed_costs": preferences.get("fixed_costs", []),
        },
    )


class GetPreferencesTool(Tool):
    """LLM Tool to get the energy preferences."""

    name = "energy__get_preferences"
    title = "Get energy preferences"
    description = (
        "Get the energy preferences that the energy dashboard uses: the grid, "
        "solar, battery, gas, water, heat and home energy sources, the devices "
        "that track their electricity, water, gas and heat consumption, and the "
        "fixed costs, like standing charges, of the grid, gas, water and heat."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the energy preferences."""
        manager = await async_get_manager(hass)
        preferences = manager.data or EnergyManager.default_preferences()
        return ToolResult(data=_format_preferences(preferences))


class UpdatePreferencesTool(Tool):
    """LLM Tool to update the energy preferences."""

    name = "energy__update_preferences"
    title = "Update energy preferences"
    description = (
        "Update the energy preferences that the energy dashboard uses: the energy "
        "sources, the devices and the fixed costs. Each given list replaces the "
        "complete current list, so get the preferences first and send all items of "
        "a list, also the items that do not change. Lists that are not given stay "
        "the same. Fields that start with stat_ hold statistic IDs, usually the "
        "entity IDs of sensors. stat_rate is a power or flow rate sensor. Returns "
        "the new preferences and the validation issues of each item."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = _PARAMETERS

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Update the energy preferences."""
        args = self.parameters(tool_input.tool_args)
        manager = await async_get_manager(hass)
        current = manager.data or EnergyManager.default_preferences()

        update: dict[str, Any] = {key: args[key] for key in _DEVICE_KEYS if key in args}
        if "device_consumption" in args:
            try:
                update["device_consumption"] = ELECTRICITY_DEVICES_SCHEMA(
                    args["device_consumption"]
                )
            except probatio.Invalid as err:
                return ToolResult(data={"error": str(err)}, error=True)
        if any(key in args for key in _SOURCE_KEYS.values()):
            lists = {**_format_preferences(current), **args}
            sources = [
                {"type": source_type, **item}
                for source_type, key in _SOURCE_KEYS.items()
                for item in lists[key]
            ]
            try:
                update["energy_sources"] = ENERGY_SOURCE_SCHEMA(sources)
            except probatio.Invalid as err:
                return ToolResult(data={"error": str(err)}, error=True)
        if "fixed_costs" in args:
            fixed_costs = _with_ids(current.get("fixed_costs", []), args["fixed_costs"])
            try:
                update["fixed_costs"] = FIXED_COSTS_SCHEMA(fixed_costs)
            except probatio.Invalid as err:
                return ToolResult(data={"error": str(err)}, error=True)

        await manager.async_update(cast(EnergyPreferencesUpdate, update))
        # Validation reads the preferences before its first await, so these are
        # the preferences it checks, even if another update follows.
        preferences = manager.data
        if TYPE_CHECKING:
            assert preferences is not None
        # The issues hold sets of tuples, which plain JSON encoders reject
        validation = json_loads_object(
            json_dumps((await async_validate(hass)).as_dict())
        )
        energy_validation = cast(list[Any], validation.pop("energy_sources"))
        return ToolResult(
            data={
                "preferences": _format_preferences(preferences),
                "validation": {
                    **_split_by_type(preferences, energy_validation),
                    **validation,
                },
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the energy LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None
    return LLMTools(tools=[GetPreferencesTool(), UpdatePreferencesTool()])
