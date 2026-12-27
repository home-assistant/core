"""Shared helpers for Matter thermostats."""

from base64 import b64encode
from typing import TYPE_CHECKING, TypedDict

from chip.clusters.Objects import Thermostat
from chip.clusters.Types import Nullable

from homeassistant.components.climate import HVACMode
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import DOMAIN, TEMPERATURE_SCALING_FACTOR, WEEKDAY_MAP

if TYPE_CHECKING:
    from matter_server.client import MatterClient
    from matter_server.client.models.node import MatterEndpoint

SystemModeEnum = Thermostat.Enums.SystemModeEnum
ScheduleTypeFeatures = Thermostat.Bitmaps.ScheduleTypeFeaturesBitmap


class ScheduleTransitionData(TypedDict):
    """A transition with only the overrides specified by the schedule."""

    days: list[str]
    time: str
    preset_handle: str | None
    system_mode: HVACMode | None
    heating_setpoint: float | None
    cooling_setpoint: float | None


class ScheduleData(TypedDict):
    """A stored thermostat schedule."""

    handle: str | None
    name: str | None
    system_mode: HVACMode
    preset_handle: str | None
    built_in: bool | None
    transitions: list[ScheduleTransitionData]


class ScheduleTypeData(TypedDict):
    """Schedule capabilities for one system mode."""

    system_mode: HVACMode
    max_schedules: int
    supports_presets: bool
    supports_setpoints: bool
    supports_names: bool
    supports_off: bool


class ScheduleLimits(TypedDict):
    """Thermostat schedule limits."""

    max_schedules: int
    max_transitions: int
    max_transitions_per_day: int | None
    schedule_types: list[ScheduleTypeData]


class GetThermostatSchedulesResult(TypedDict):
    """Response for get_thermostat_schedules."""

    active_schedule_handle: str | None
    schedules: list[ScheduleData]
    limits: ScheduleLimits


def system_mode_to_hvac_mode(system_mode: int) -> HVACMode:
    """Convert a Matter thermostat system mode to a Home Assistant HVAC mode."""
    match int(system_mode):
        case SystemModeEnum.kAuto:
            return HVACMode.HEAT_COOL
        case SystemModeEnum.kDry:
            return HVACMode.DRY
        case SystemModeEnum.kFanOnly:
            return HVACMode.FAN_ONLY
        case SystemModeEnum.kCool | SystemModeEnum.kPrecooling:
            return HVACMode.COOL
        case SystemModeEnum.kHeat | SystemModeEnum.kEmergencyHeat:
            return HVACMode.HEAT
        case _:
            return HVACMode.OFF


def temperature_in_degrees(value: int | None) -> float | None:
    """Convert a Matter thermostat temperature to degrees Celsius."""
    return float(value) / TEMPERATURE_SCALING_FACTOR if value is not None else None


def _encode_handle(handle: bytes | Nullable | None) -> str | None:
    """Encode a schedule or preset handle as base64."""
    return b64encode(handle).decode() if isinstance(handle, bytes) else None


def _format_transition(
    transition: Thermostat.Structs.ScheduleTransitionStruct,
) -> ScheduleTransitionData:
    """Format a transition without applying schedule defaults."""
    hour, minute = divmod(transition.transitionTime, 60)
    days = [day[:3] for day, bit in WEEKDAY_MAP.items() if transition.dayOfWeek & bit]
    if transition.dayOfWeek & Thermostat.Bitmaps.ScheduleDayOfWeekBitmap.kAway:
        days.append("away")
    return ScheduleTransitionData(
        days=days,
        time=f"{hour:02d}:{minute:02d}",
        preset_handle=_encode_handle(transition.presetHandle),
        system_mode=(
            system_mode_to_hvac_mode(transition.systemMode)
            if transition.systemMode is not None
            else None
        ),
        heating_setpoint=temperature_in_degrees(transition.heatingSetpoint),
        cooling_setpoint=temperature_in_degrees(transition.coolingSetpoint),
    )


def _format_schedule_type(
    schedule_type: Thermostat.Structs.ScheduleTypeStruct,
) -> ScheduleTypeData:
    """Describe the supported features of a schedule type."""
    features = schedule_type.scheduleTypeFeatures
    return ScheduleTypeData(
        system_mode=system_mode_to_hvac_mode(schedule_type.systemMode),
        max_schedules=schedule_type.numberOfSchedules,
        supports_presets=bool(features & ScheduleTypeFeatures.kSupportsPresets),
        supports_setpoints=bool(features & ScheduleTypeFeatures.kSupportsSetpoints),
        supports_names=bool(features & ScheduleTypeFeatures.kSupportsNames),
        supports_off=bool(features & ScheduleTypeFeatures.kSupportsOff),
    )


def _get_schedule_cluster(endpoint: MatterEndpoint) -> Thermostat:
    """Return the thermostat cluster if it supports Matter schedules."""
    thermostat = endpoint.get_cluster(Thermostat)
    feature = Thermostat.Bitmaps.Feature.kMatterScheduleConfiguration
    if thermostat is None or not thermostat.featureMap & feature:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="thermostat_schedules_not_supported",
        )
    return thermostat


def get_thermostat_schedules(endpoint: MatterEndpoint) -> GetThermostatSchedulesResult:
    """Return the endpoint's schedules, active handle and limits."""
    thermostat = _get_schedule_cluster(endpoint)
    if (
        thermostat.schedules is None
        or thermostat.scheduleTypes is None
        or thermostat.numberOfSchedules is None
        or thermostat.numberOfScheduleTransitions is None
        # The client decodes both an explicit null and an unreported value as None.
        or not endpoint.has_attribute(None, Thermostat.Attributes.ActiveScheduleHandle)
        or not endpoint.has_attribute(
            None, Thermostat.Attributes.NumberOfScheduleTransitionPerDay
        )
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="thermostat_schedule_data_missing",
        )
    daily_limit = thermostat.numberOfScheduleTransitionPerDay
    return GetThermostatSchedulesResult(
        active_schedule_handle=_encode_handle(thermostat.activeScheduleHandle),
        schedules=[
            ScheduleData(
                handle=_encode_handle(schedule.scheduleHandle),
                name=schedule.name,
                system_mode=system_mode_to_hvac_mode(schedule.systemMode),
                preset_handle=_encode_handle(schedule.presetHandle),
                built_in=None
                if isinstance(schedule.builtIn, Nullable)
                else schedule.builtIn,
                transitions=[_format_transition(t) for t in schedule.transitions],
            )
            for schedule in thermostat.schedules
        ],
        limits=ScheduleLimits(
            max_schedules=thermostat.numberOfSchedules,
            max_transitions=thermostat.numberOfScheduleTransitions,
            max_transitions_per_day=None
            if isinstance(daily_limit, Nullable)
            else daily_limit,
            schedule_types=[_format_schedule_type(t) for t in thermostat.scheduleTypes],
        ),
    )


async def set_thermostat_active_schedule(
    matter_client: MatterClient,
    endpoint: MatterEndpoint,
    *,
    schedule_handle: str | None = None,
    schedule_name: str | None = None,
) -> None:
    """Activate a stored schedule by its base64 handle or unique name."""
    thermostat = _get_schedule_cluster(endpoint)
    if thermostat.schedules is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="thermostat_schedule_data_missing",
        )
    matches = [
        schedule.scheduleHandle
        for schedule in thermostat.schedules
        if isinstance(schedule.scheduleHandle, bytes)
        and (
            schedule.name == schedule_name
            if schedule_name is not None
            else _encode_handle(schedule.scheduleHandle) == schedule_handle
        )
    ]
    if not matches:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="thermostat_schedule_not_found"
        )
    if len(matches) > 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="thermostat_schedule_name_ambiguous",
        )
    await matter_client.send_device_command(
        node_id=endpoint.node.node_id,
        endpoint_id=endpoint.endpoint_id,
        command=Thermostat.Commands.SetActiveScheduleRequest(scheduleHandle=matches[0]),
    )
