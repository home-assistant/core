"""The Energy websocket API."""

import asyncio
from collections import defaultdict
from collections.abc import Callable, Coroutine
import functools
from itertools import chain
import logging
from statistics import mean as statistics_mean
from typing import TYPE_CHECKING, Any, cast

import probatio

from homeassistant.components import recorder, websocket_api
from homeassistant.components.recorder.statistics import StatisticsRow
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.integration_platform import (
    async_process_integration_platforms,
)
from homeassistant.helpers.singleton import singleton
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LEGACY_DEVICE_CONSUMPTION_KEYS, LEGACY_FIXED_COST_TYPES
from .data import (
    LEGACY_DEVICE_CONSUMPTION_SCHEMA,
    DeviceConsumption,
    EnergyManager,
    EnergyPreferences,
    EnergyPreferencesUpdate,
    FixedCostType,
    SolarSourceType,
    SourceType,
    async_get_manager,
    build_fixed_cost_schema,
    generate_unique_value_validator,
    is_source,
    source_to_legacy,
)
from .resources import (
    DEVICES_SCHEMA,
    ENERGY_SOURCE_SCHEMA,
    FIXED_COST_RESOURCES,
    FIXED_COST_SCHEMA,
    LEGACY_ENERGY_SOURCE_SCHEMA,
)
from .types import EnergyPlatform, GetSolarForecastType, SolarForecastType
from .validate import async_validate

_LOGGER = logging.getLogger(__name__)

# The deprecated fixed cost types and keys are removed in Home Assistant 2028.1
_RESOURCE_TO_LEGACY_FIXED_COST_TYPE = {
    resource: fixed_cost_type
    for fixed_cost_type, resource in LEGACY_FIXED_COST_TYPES.items()
}


_LEGACY_FIXED_COST_TYPES = tuple(
    _RESOURCE_TO_LEGACY_FIXED_COST_TYPE.get(resource, resource)
    for resource in FIXED_COST_RESOURCES
)
_LEGACY_FIXED_COST_SCHEMA = build_fixed_cost_schema("type", _LEGACY_FIXED_COST_TYPES)
_COMBINED_FIXED_COST_SCHEMA = probatio.All(
    FIXED_COST_SCHEMA.validators[0].extend(
        {probatio.Required("type"): probatio.In(_LEGACY_FIXED_COST_TYPES)}
    ),
    *FIXED_COST_SCHEMA.validators[1:],
)

type EnergyWebSocketCommandHandler = Callable[
    [HomeAssistant, websocket_api.ActiveConnection, dict[str, Any], EnergyManager],
    None,
]
type AsyncEnergyWebSocketCommandHandler = Callable[
    [HomeAssistant, websocket_api.ActiveConnection, dict[str, Any], EnergyManager],
    Coroutine[Any, Any, None],
]


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Set up the energy websocket API."""
    websocket_api.async_register_command(hass, ws_get_prefs)
    websocket_api.async_register_command(hass, ws_save_prefs)
    websocket_api.async_register_command(hass, ws_info)
    websocket_api.async_register_command(hass, ws_validate)
    websocket_api.async_register_command(hass, ws_solar_forecast)
    websocket_api.async_register_command(hass, ws_get_fossil_energy_consumption)


@singleton("energy_platforms")
async def async_get_energy_platforms(
    hass: HomeAssistant,
) -> dict[str, GetSolarForecastType]:
    """Get energy platforms."""
    platforms: dict[str, GetSolarForecastType] = {}

    @callback
    def _process_energy_platform(
        hass: HomeAssistant,
        domain: str,
        platform: EnergyPlatform,
    ) -> None:
        """Process energy platforms."""
        if not hasattr(platform, "async_get_solar_forecast"):
            return

        platforms[domain] = platform.async_get_solar_forecast

    await async_process_integration_platforms(
        hass, DOMAIN, _process_energy_platform, wait_for_platforms=True
    )

    return platforms


def _ws_with_manager(
    func: AsyncEnergyWebSocketCommandHandler | EnergyWebSocketCommandHandler,
) -> websocket_api.AsyncWebSocketCommandHandler:
    """Decorate a function to pass in a manager."""

    @functools.wraps(func)
    async def with_manager(
        hass: HomeAssistant,
        connection: websocket_api.ActiveConnection,
        msg: dict[str, Any],
    ) -> None:
        manager = await async_get_manager(hass)

        result = func(hass, connection, msg, manager)

        if asyncio.iscoroutine(result):
            await result

    return with_manager


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "energy/get_prefs",
    }
)
@websocket_api.async_response
@_ws_with_manager
@callback
def ws_get_prefs(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    manager: EnergyManager,
) -> None:
    """Handle get prefs command."""
    if manager.data is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "No prefs")
        return

    connection.send_result(msg["id"], _with_legacy_keys(manager.data))


def _split_devices(
    devices: list[DeviceConsumption], values: list[Any]
) -> dict[str, list[Any]]:
    """Return the values of the devices, in the same order, per legacy key."""
    split: dict[str, list[Any]] = {key: [] for key in LEGACY_DEVICE_CONSUMPTION_KEYS}
    legacy_keys = {
        resource: key for key, resource in LEGACY_DEVICE_CONSUMPTION_KEYS.items()
    }
    for device, value in zip(devices, values, strict=True):
        if (key := legacy_keys.get(device["resource"])) is not None:
            split[key].append(value)
    return split


def _legacy_devices(devices: list[DeviceConsumption]) -> dict[str, list[Any]]:
    """Return the devices without their resource, per legacy key."""
    return _split_devices(
        devices,
        [
            {key: value for key, value in device.items() if key != "resource"}
            for device in devices
        ],
    )


def _has_legacy_format(source: SourceType) -> bool:
    """Return if a source can be sent in the deprecated energy_sources."""
    return source_to_legacy(source) is not None


def _normalized_source(source: SourceType) -> SourceType:
    """Return a stored source with the defaults that a message gets from its schema."""
    try:
        return ENERGY_SOURCE_SCHEMA([source])[0]
    except probatio.Invalid:
        return source


def _with_legacy_keys(preferences: EnergyPreferences) -> dict[str, Any]:
    """Return the preferences with their deprecated keys."""
    return {
        **preferences,
        "fixed_costs": [
            {
                **fixed_cost,
                "type": _RESOURCE_TO_LEGACY_FIXED_COST_TYPE.get(
                    fixed_cost["resource"], fixed_cost["resource"]
                ),
            }
            for fixed_cost in preferences["fixed_costs"]
        ],
        "energy_sources": [
            legacy
            for source in preferences["sources"]
            if (legacy := source_to_legacy(source)) is not None
        ],
        **_legacy_devices(preferences["devices"]),
    }


def _legacy_update(
    msg: dict[str, Any], current: EnergyPreferences
) -> tuple[EnergyPreferencesUpdate, list[str], str | None]:
    """Return the update of a message, deprecated keys used, and any conflict error."""
    update = cast(
        EnergyPreferencesUpdate,
        {key: msg[key] for key in ("sources", "devices", "fixed_costs") if key in msg},
    )
    deprecated: list[str] = []
    if "energy_sources" in msg:
        deprecated.append("energy_sources")
        current_sources = [_normalized_source(s) for s in current["sources"]]
        legacy_changed = msg["energy_sources"] != [
            source for source in current_sources if _has_legacy_format(source)
        ]
        # Sources without a deprecated format are not in energy_sources
        legacy_sources = [
            *msg["energy_sources"],
            *(source for source in current_sources if not _has_legacy_format(source)),
        ]
        if "sources" in msg:
            v2_changed = msg["sources"] != current_sources
            if (
                legacy_changed
                and v2_changed
                and [s for s in msg["sources"] if _has_legacy_format(s)]
                != msg["energy_sources"]
            ):
                return (
                    update,
                    deprecated,
                    "sources and deprecated energy_sources cannot both be changed",
                )
            update["sources"] = (
                legacy_sources if legacy_changed and not v2_changed else msg["sources"]
            )
        else:
            update["sources"] = legacy_sources

    if legacy_keys := [key for key in LEGACY_DEVICE_CONSUMPTION_KEYS if key in msg]:
        deprecated.extend(legacy_keys)
        replaced = {LEGACY_DEVICE_CONSUMPTION_KEYS[key]: key for key in legacy_keys}
        legacy_devices = [
            *(
                device
                for device in current["devices"]
                if device["resource"] not in replaced
            ),
            *(
                cast(DeviceConsumption, {"resource": resource, **device})
                for resource, key in replaced.items()
                for device in msg[key]
            ),
        ]
        if "devices" in msg:
            current_split = _legacy_devices(current["devices"])
            msg_split = _legacy_devices(msg["devices"])
            legacy_changed = any(msg[key] != current_split[key] for key in legacy_keys)
            v2_changed = msg["devices"] != current["devices"]
            if (
                legacy_changed
                and v2_changed
                and any(msg[key] != msg_split[key] for key in legacy_keys)
            ):
                return (
                    update,
                    deprecated,
                    "devices and deprecated device_consumption keys cannot both be changed",
                )
            update["devices"] = (
                legacy_devices if legacy_changed and not v2_changed else msg["devices"]
            )
        else:
            update["devices"] = legacy_devices

    if any("type" in fixed_cost for fixed_cost in msg.get("fixed_costs", [])):
        deprecated.append("fixed_costs[].type")
        existing = {
            fixed_cost["id"]: fixed_cost["resource"]
            for fixed_cost in current["fixed_costs"]
        }
        fixed_costs: list[FixedCostType] = []
        for fixed_cost in msg["fixed_costs"]:
            if (
                migrated := _fixed_cost_from_legacy(
                    fixed_cost, existing.get(fixed_cost["id"])
                )
            ) is None:
                return (
                    update,
                    deprecated,
                    "Fixed cost resource and deprecated type do not match",
                )
            fixed_costs.append(migrated)
        update["fixed_costs"] = fixed_costs
    return update, deprecated, None


def _fixed_cost_from_legacy(
    fixed_cost: dict[str, Any], current_resource: str | None
) -> FixedCostType | None:
    """Return a fixed cost with its resource instead of its deprecated type.

    When both disagree, the one that differs from the current fixed cost changed.
    """
    if "type" not in fixed_cost:
        return cast(FixedCostType, fixed_cost)
    fixed_cost = fixed_cost.copy()
    fixed_cost_type = fixed_cost.pop("type")
    legacy_resource = LEGACY_FIXED_COST_TYPES.get(fixed_cost_type, fixed_cost_type)
    resource = fixed_cost.setdefault("resource", legacy_resource)
    if resource != legacy_resource:
        if current_resource is None or current_resource not in (
            resource,
            legacy_resource,
        ):
            return None
        if resource == current_resource:
            fixed_cost["resource"] = legacy_resource
    return cast(FixedCostType, fixed_cost)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "energy/save_prefs",
        probatio.Optional("sources"): ENERGY_SOURCE_SCHEMA,
        probatio.Optional("energy_sources"): LEGACY_ENERGY_SOURCE_SCHEMA,
        probatio.Optional("devices"): DEVICES_SCHEMA,
        **{
            probatio.Optional(key): [LEGACY_DEVICE_CONSUMPTION_SCHEMA]
            for key in LEGACY_DEVICE_CONSUMPTION_KEYS
        },
        probatio.Optional("fixed_costs"): probatio.All(
            [
                probatio.Any(
                    FIXED_COST_SCHEMA,
                    _LEGACY_FIXED_COST_SCHEMA,
                    _COMBINED_FIXED_COST_SCHEMA,
                )
            ],
            generate_unique_value_validator("id"),
        ),
    }
)
@websocket_api.async_response
@_ws_with_manager
async def ws_save_prefs(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    manager: EnergyManager,
) -> None:
    """Handle save prefs command."""
    update, deprecated, conflict_error = _legacy_update(
        msg, manager.data or EnergyManager.default_preferences()
    )
    if conflict_error is not None:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_INVALID_FORMAT,
            conflict_error,
        )
        return

    if deprecated:
        _LOGGER.warning(
            "Saving the energy preferences with %s is deprecated and will be"
            " removed in Home Assistant 2028.1. Use sources, devices and"
            " fixed_costs[].resource instead",
            ", ".join(deprecated),
        )
    await manager.async_update(update)
    if TYPE_CHECKING:
        assert manager.data is not None
    connection.send_result(msg["id"], _with_legacy_keys(manager.data))


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "energy/info",
    }
)
@websocket_api.async_response
async def ws_info(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle get info command."""
    forecast_platforms = await async_get_energy_platforms(hass)
    connection.send_result(
        msg["id"],
        {
            "cost_sensors": hass.data[DOMAIN]["cost_sensors"],
            "fixed_cost_sensors": hass.data[DOMAIN]["fixed_cost_sensors"],
            "solar_forecast_domains": list(forecast_platforms),
        },
    )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "energy/validate",
    }
)
@websocket_api.async_response
async def ws_validate(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle validate command."""
    manager = await async_get_manager(hass)
    # Validation reads the preferences before its first await, so these are the
    # devices it checks
    sources = manager.data["sources"] if manager.data else []
    devices = manager.data["devices"] if manager.data else []
    result = (await async_validate(hass)).as_dict()
    connection.send_result(
        msg["id"],
        {
            **result,
            "energy_sources": [
                issues
                for source, issues in zip(sources, result["sources"], strict=True)
                if _has_legacy_format(source)
            ],
            **_split_devices(devices, result["devices"]),
        },
    )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "energy/solar_forecast",
    }
)
@websocket_api.async_response
@_ws_with_manager
async def ws_solar_forecast(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    manager: EnergyManager,
) -> None:
    """Handle solar forecast command."""
    if manager.data is None:
        connection.send_result(msg["id"], {})
        return

    config_entries: dict[str, str | None] = {}

    for source in manager.data["sources"]:
        if (
            not is_source(source, "electricity", "production")
            or (
                solar_forecast := cast(SolarSourceType, source).get(
                    "config_entry_solar_forecast"
                )
            )
            is None
        ):
            continue

        for entry in solar_forecast:
            config_entries[entry] = None

    if not config_entries:
        connection.send_result(msg["id"], {})
        return

    forecasts: dict[str, SolarForecastType] = {}

    forecast_platforms = await async_get_energy_platforms(hass)

    for config_entry_id in config_entries:
        config_entry = hass.config_entries.async_get_entry(config_entry_id)
        # Filter out non-existing config entries or unsupported domains

        if config_entry is None or config_entry.domain not in forecast_platforms:
            continue

        forecast = await forecast_platforms[config_entry.domain](hass, config_entry_id)

        if forecast is not None:
            forecasts[config_entry_id] = forecast

    connection.send_result(msg["id"], forecasts)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "energy/fossil_energy_consumption",
        probatio.Required("start_time"): str,
        probatio.Required("end_time"): str,
        probatio.Required("energy_statistic_ids"): [str],
        probatio.Required("co2_statistic_id"): str,
        probatio.Required("period"): probatio.Any("5minute", "hour", "day", "month"),
    }
)
@websocket_api.async_response
async def ws_get_fossil_energy_consumption(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Calculate amount of fossil based energy."""
    start_time_str = msg["start_time"]
    end_time_str = msg["end_time"]

    if start_time := dt_util.parse_datetime(start_time_str):
        start_time = dt_util.as_utc(start_time)
    else:
        connection.send_error(msg["id"], "invalid_start_time", "Invalid start_time")
        return

    if end_time := dt_util.parse_datetime(end_time_str):
        end_time = dt_util.as_utc(end_time)
    else:
        connection.send_error(msg["id"], "invalid_end_time", "Invalid end_time")
        return

    statistic_ids = set(msg["energy_statistic_ids"])
    statistic_ids.add(msg["co2_statistic_id"])

    # Fetch energy + CO2 statistics
    statistics = await recorder.get_instance(hass).async_add_executor_job(
        recorder.statistics.statistics_during_period,
        hass,
        start_time,
        end_time,
        statistic_ids,
        "hour",
        {"energy": UnitOfEnergy.KILO_WATT_HOUR},
        {"mean", "change"},
    )

    def _combine_change_statistics(
        stats: dict[str, list[StatisticsRow]], statistic_ids: list[str]
    ) -> dict[float, float]:
        """Combine multiple statistics, returns a dict indexed by start time."""
        result: defaultdict[float, float] = defaultdict(float)

        for statistics_id, stat in stats.items():
            if statistics_id not in statistic_ids:
                continue
            for period in stat:
                if (change := period.get("change")) is None:
                    continue
                result[period["start"]] += change

        return {key: result[key] for key in sorted(result)}

    def _reduce_deltas(
        stat_list: list[dict[str, Any]],
        same_period: Callable[[float, float], bool],
        period_start_end: Callable[[float], tuple[float, float]],
    ) -> list[dict[str, Any]]:
        """Reduce hourly deltas to daily or monthly deltas."""
        result: list[dict[str, Any]] = []
        deltas: list[float] = []
        if not stat_list:
            return result
        prev_stat: dict[str, Any] = stat_list[0]
        # The end of the last period is the start of the next one, so the fake
        # entry always closes it, even across a DST change
        _, end = period_start_end(stat_list[-1]["start"])
        fake_stat = {"start": end}

        # Loop over the hourly deltas + a fake entry to end the period
        for statistic in chain(stat_list, (fake_stat,)):
            if not same_period(prev_stat["start"], statistic["start"]):
                start, _ = period_start_end(prev_stat["start"])
                # The previous statistic was the last entry of the period
                result.append(
                    {
                        "start": dt_util.utc_from_timestamp(start).isoformat(),
                        "delta": sum(deltas),
                    }
                )
                deltas = []
            if statistic.get("delta") is not None:
                deltas.append(statistic["delta"])
            prev_stat = statistic

        return result

    merged_energy_statistics = _combine_change_statistics(
        statistics, msg["energy_statistic_ids"]
    )
    indexed_co2_statistics = cast(
        dict[float, float],
        {
            period["start"]: period["mean"]
            for period in statistics.get(msg["co2_statistic_id"], {})
            if period.get("mean") is not None
        },
    )

    # Hours not compiled yet have no hourly CO₂ mean, average their 5-minute means
    if missing_co2 := [
        start
        for start in merged_energy_statistics
        if start not in indexed_co2_statistics
    ]:
        short_term_co2 = await recorder.get_instance(hass).async_add_executor_job(
            recorder.statistics.statistics_during_period,
            hass,
            dt_util.utc_from_timestamp(min(missing_co2)),
            dt_util.utc_from_timestamp(max(missing_co2) + 3600),
            {msg["co2_statistic_id"]},
            "5minute",
            None,
            {"mean"},
        )
        short_term_means = {
            period["start"]: mean
            for period in short_term_co2.get(msg["co2_statistic_id"], [])
            if (mean := period.get("mean")) is not None
        }
        for start in missing_co2:
            if means := [
                short_term_means[slot]
                for slot in range(int(start), int(start) + 3600, 300)
                if slot in short_term_means
            ]:
                indexed_co2_statistics[start] = statistics_mean(means)

    # Calculate amount of fossil based energy, assume 100% fossil if missing
    fossil_energy = [
        {"start": start, "delta": delta * indexed_co2_statistics.get(start, 100) / 100}
        for start, delta in merged_energy_statistics.items()
    ]

    if msg["period"] == "hour":
        reduced_fossil_energy = [
            {
                "start": dt_util.utc_from_timestamp(period["start"]).isoformat(),
                "delta": period["delta"],
            }
            for period in fossil_energy
        ]

    elif msg["period"] == "day":
        _same_day_ts, _day_start_end_ts = recorder.statistics.reduce_day_ts_factory()
        reduced_fossil_energy = _reduce_deltas(
            fossil_energy,
            _same_day_ts,
            _day_start_end_ts,
        )
    else:
        (
            _same_month_ts,
            _month_start_end_ts,
        ) = recorder.statistics.reduce_month_ts_factory()
        reduced_fossil_energy = _reduce_deltas(
            fossil_energy,
            _same_month_ts,
            _month_start_end_ts,
        )

    result = {period["start"]: period["delta"] for period in reduced_fossil_energy}
    connection.send_result(msg["id"], result)
