"""Thermostat cluster helpers for the Matter integration.

Covers reading and activating stored schedules, and preset management:
creating, editing and removing entries in the Thermostat cluster's Presets
attribute, which may only be written inside an atomic write (Matter 1.4 spec
§7.15 "Atomic Request"). The server runs that handshake behind
`write_atomic_attribute`. The device still applies its own write rules
(§4.3.11.50) on commit, and this module checks what it can of them beforehand
(scenario support, required name/setpoints, preset and per-scenario limits,
name uniqueness, setpoint limits and deadband) so a conforming device's
refusal shows as a clear, translated error instead of a bare status number.
"""

from base64 import b64encode
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypedDict, cast

from chip.clusters import Objects as clusters
from chip.clusters.Objects import Thermostat
from chip.clusters.Types import Nullable, NullValue
from matter_server.common.helpers.util import (
    create_attribute_path_from_attribute,
    parse_value,
)

from homeassistant.components.climate import HVACMode
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import DOMAIN, TEMPERATURE_SCALING_FACTOR, WEEKDAY_MAP
from .helpers import write_error_status

if TYPE_CHECKING:
    from matter_server.client import MatterClient
    from matter_server.client.models.node import MatterEndpoint

SystemModeEnum = Thermostat.Enums.SystemModeEnum
ScheduleTypeFeatures = Thermostat.Bitmaps.ScheduleTypeFeaturesBitmap

_Status = clusters.Globals.Enums.status
_PresetTypeFeature = clusters.Thermostat.Bitmaps.PresetTypeFeaturesBitmap
_ThermostatFeature = clusters.Thermostat.Bitmaps.Feature
_PresetScenario = clusters.Thermostat.Enums.PresetScenarioEnum
_PresetStruct = clusters.Thermostat.Structs.PresetStruct
_PresetsType = clusters.Thermostat.Attributes.Presets.attribute_type.Type

# A DATA_VERSION_MISMATCH mostly comes from another attribute of the cluster
# changing, such as the measured temperature, so a retried read usually
# succeeds; this is the write-server's own retry count for that case.
PRESET_WRITE_ATTEMPTS = 2

# What a rejected preset write means for the user, for the statuses that
# the device returns for a reason other than our own request shape.
_PRESET_WRITE_HINTS: dict[int, str] = {
    _Status.kDataVersionMismatch: "preset_write_data_version_mismatch",
    _Status.kBusy: "preset_write_busy",
    _Status.kInvalidInState: "preset_write_invalid_in_state",
}

# Matter default of the MinSetpointDeadBand attribute, in tenths of a degree.
_DEFAULT_SETPOINT_DEADBAND = 20

# Matter defaults of the Abs{Min,Max}{Heat,Cool}SetpointLimit attributes, in centidegrees.
_DEFAULT_HEAT_SETPOINT_LIMITS = (700, 3000)
_DEFAULT_COOL_SETPOINT_LIMITS = (1600, 3200)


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


def resolve_thermostat_schedule_handle(
    endpoint: MatterEndpoint,
    *,
    schedule_handle: str | None = None,
    schedule_name: str | None = None,
) -> bytes:
    """Find a stored schedule by its base64 handle or unique name."""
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
    return matches[0]


class PresetsNotSupportedError(ServiceValidationError):
    """Thermostat does not support the Presets feature."""

    def __init__(self) -> None:
        """Initialize the error with a translated message."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key="presets_not_supported",
        )


class PresetNotFoundError(ServiceValidationError):
    """Referenced preset handle no longer exists on the device."""

    def __init__(self) -> None:
        """Initialize the error with a translated message."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key="preset_not_found_on_device",
        )


class InvalidPresetDataError(ServiceValidationError):
    """The preset data is missing or outside what the thermostat accepts."""

    def __init__(
        self, translation_key: str, placeholders: dict[str, str] | None = None
    ) -> None:
        """Initialize the error with a translated message."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders=placeholders,
        )


class PresetWriteRejectedError(HomeAssistantError):
    """The device rejected a Presets write; `status` is its Matter status."""

    def __init__(self, status: int) -> None:
        """Translate the device's status into a HomeAssistantError."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key=_PRESET_WRITE_HINTS.get(status, "preset_write_failed"),
            translation_placeholders={"status": str(status)},
        )
        self.status = status


def _normalize[T](value: T) -> T | None:
    """Treat the Matter SDK's NullValue sentinel as None."""
    return None if value is NullValue else value


def _feature_map(endpoint: MatterEndpoint) -> int:
    """Return the Thermostat cluster's FeatureMap."""
    return (
        endpoint.get_attribute_value(None, clusters.Thermostat.Attributes.FeatureMap)
        or 0
    )


def _ensure_presets_supported(endpoint: MatterEndpoint) -> None:
    """Raise if the endpoint does not advertise the Presets feature."""
    if not _feature_map(endpoint) & _ThermostatFeature.kPresets:
        raise PresetsNotSupportedError


def _preset_type_supports_names(preset_types: list[Any], scenario: int) -> bool:
    """Return whether a preset of `scenario` may carry a Name."""
    return any(
        preset_type.presetScenario == scenario
        and preset_type.presetTypeFeatures & _PresetTypeFeature.kSupportsNames
        for preset_type in preset_types
    )


def _resolve_name(
    preset_types: list[Any],
    scenario: int,
    name: str | None,
) -> str | None:
    """Return the name to write for a preset of `scenario`, or None without one.

    Raises if a name is given for a scenario that does not support names.
    """
    if not name or not (stripped_name := name.strip()):
        return None
    if not _preset_type_supports_names(preset_types, scenario):
        raise InvalidPresetDataError("preset_name_not_supported")
    return stripped_name


def _validate_setpoint(
    endpoint: MatterEndpoint,
    setpoint: int | None,
    min_attributes: tuple[type[clusters.ClusterAttributeDescriptor], ...],
    max_attributes: tuple[type[clusters.ClusterAttributeDescriptor], ...],
    default_limits: tuple[int, int],
    translation_key: str,
) -> None:
    """Raise if `setpoint` is outside the narrowest limits the thermostat reports."""
    if setpoint is None:
        return
    default_minimum, default_maximum = default_limits
    minimum = max(_reported_values(endpoint, min_attributes), default=default_minimum)
    maximum = min(_reported_values(endpoint, max_attributes), default=default_maximum)
    if not minimum <= setpoint <= maximum:
        raise InvalidPresetDataError(
            translation_key,
            {"min": str(minimum / 100), "max": str(maximum / 100)},
        )


def _reported_values(
    endpoint: MatterEndpoint,
    attributes: tuple[type[clusters.ClusterAttributeDescriptor], ...],
) -> list[int]:
    """Return the values of the `attributes` the thermostat reports."""
    return [
        value
        for attribute in attributes
        if (value := _normalize(endpoint.get_attribute_value(None, attribute)))
        is not None
    ]


def _validate_setpoints(
    endpoint: MatterEndpoint,
    heating_setpoint: int | None,
    cooling_setpoint: int | None,
) -> None:
    """Raise if a setpoint is not supported by the thermostat or outside its limits."""
    feature_map = _feature_map(endpoint)
    if heating_setpoint is not None and not feature_map & _ThermostatFeature.kHeating:
        raise InvalidPresetDataError("preset_heating_setpoint_not_supported")
    if cooling_setpoint is not None and not feature_map & _ThermostatFeature.kCooling:
        raise InvalidPresetDataError("preset_cooling_setpoint_not_supported")
    _validate_setpoint(
        endpoint,
        heating_setpoint,
        (
            clusters.Thermostat.Attributes.MinHeatSetpointLimit,
            clusters.Thermostat.Attributes.AbsMinHeatSetpointLimit,
        ),
        (
            clusters.Thermostat.Attributes.MaxHeatSetpointLimit,
            clusters.Thermostat.Attributes.AbsMaxHeatSetpointLimit,
        ),
        _DEFAULT_HEAT_SETPOINT_LIMITS,
        "preset_heating_setpoint_out_of_range",
    )
    _validate_setpoint(
        endpoint,
        cooling_setpoint,
        (
            clusters.Thermostat.Attributes.MinCoolSetpointLimit,
            clusters.Thermostat.Attributes.AbsMinCoolSetpointLimit,
        ),
        (
            clusters.Thermostat.Attributes.MaxCoolSetpointLimit,
            clusters.Thermostat.Attributes.AbsMaxCoolSetpointLimit,
        ),
        _DEFAULT_COOL_SETPOINT_LIMITS,
        "preset_cooling_setpoint_out_of_range",
    )


def _validate_setpoint_deadband(
    endpoint: MatterEndpoint,
    heating_setpoint: int | None,
    cooling_setpoint: int | None,
) -> None:
    """Raise if the setpoints are closer than the deadband an AUTO thermostat needs."""
    if (
        heating_setpoint is None
        or cooling_setpoint is None
        or not _feature_map(endpoint) & _ThermostatFeature.kAutoMode
    ):
        return
    deadband = _normalize(
        endpoint.get_attribute_value(
            None, clusters.Thermostat.Attributes.MinSetpointDeadBand
        )
    )
    if deadband is None:
        deadband = _DEFAULT_SETPOINT_DEADBAND
    if cooling_setpoint - heating_setpoint < deadband * 10:
        raise InvalidPresetDataError(
            "preset_setpoint_deadband", {"deadband": str(deadband / 10)}
        )


def _validate_new_preset(
    endpoint: MatterEndpoint,
    preset_types: list[Any],
    preset_scenario: int,
    name: str | None,
    heating_setpoint: int | None,
    cooling_setpoint: int | None,
) -> Any:
    """Raise if the device's write rules (§4.3.11.50) would refuse a new preset.

    Returns the scenario's PresetType. The preset limits are checked against
    the list read before the write, in `_validate_preset_limits`.
    """
    preset_type = next(
        (pt for pt in preset_types if pt.presetScenario == preset_scenario), None
    )
    if preset_type is None:
        raise InvalidPresetDataError("preset_scenario_not_supported")
    if preset_scenario == _PresetScenario.kUserDefined:
        if not _preset_type_supports_names(preset_types, preset_scenario):
            raise InvalidPresetDataError("preset_user_defined_names_unsupported")
        if not (name and name.strip()):
            raise InvalidPresetDataError("preset_name_required")
    feature_map = _feature_map(endpoint)
    if feature_map & _ThermostatFeature.kHeating and heating_setpoint is None:
        raise InvalidPresetDataError("preset_heating_setpoint_required")
    if feature_map & _ThermostatFeature.kCooling and cooling_setpoint is None:
        raise InvalidPresetDataError("preset_cooling_setpoint_required")
    _validate_setpoints(endpoint, heating_setpoint, cooling_setpoint)
    _validate_setpoint_deadband(endpoint, heating_setpoint, cooling_setpoint)
    return preset_type


def _validate_preset_limits(
    endpoint: MatterEndpoint,
    current_presets: list[Any],
    preset_type: Any,
) -> None:
    """Raise if the total or per-scenario preset limit is already reached."""
    max_presets = _normalize(
        endpoint.get_attribute_value(
            None, clusters.Thermostat.Attributes.NumberOfPresets
        )
    )
    if max_presets is not None and len(current_presets) >= max_presets:
        raise InvalidPresetDataError(
            "preset_limit_reached", {"limit": str(max_presets)}
        )
    scenario_count = sum(
        1
        for preset in current_presets
        if preset.presetScenario == preset_type.presetScenario
    )
    if scenario_count >= preset_type.numberOfPresets:
        raise InvalidPresetDataError(
            "preset_scenario_limit_reached",
            {"limit": str(preset_type.numberOfPresets)},
        )


async def read_presets(
    matter_client: MatterClient, endpoint: MatterEndpoint
) -> tuple[list[Any], int]:
    """Read the device's Presets and the data version of their cluster."""
    presets_path = create_attribute_path_from_attribute(
        endpoint_id=endpoint.endpoint_id,
        attribute=clusters.Thermostat.Attributes.Presets,
    )
    report = await matter_client.read(endpoint.node.node_id, [presets_path])
    data_version = (report.data_versions or {}).get(
        f"{endpoint.endpoint_id}/{clusters.Thermostat.id}"
    )
    # The raw read is the wire format; decode it into PresetStruct entries.
    presets = cast(
        list[Any] | None,
        parse_value("presets", report.attributes.get(presets_path), _PresetsType),
    )
    if presets is None or data_version is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="presets_not_reported"
        )
    return presets, data_version


async def _write_presets(
    matter_client: MatterClient,
    endpoint: MatterEndpoint,
    build_next: Callable[[list[Any]], list[Any]],
    on_write: Callable[[list[Any]], None],
) -> list[Any]:
    """Write the list `build_next` derives from the device's Presets, and return it.

    The result is the full intended list, not a diff: per §4.3.11.50 a handle
    missing from it is a removal, and a preset with `presetHandle` null is an
    addition. `write_atomic_attribute` runs the AtomicRequest handshake, and
    the device still applies its own write rules. The write carries the
    cluster's data version from this read, so the device refuses it instead
    of silently overwriting a change made elsewhere since.
    """
    node = endpoint.node
    presets_path = create_attribute_path_from_attribute(
        endpoint_id=endpoint.endpoint_id,
        attribute=clusters.Thermostat.Attributes.Presets,
    )
    status: int | None = None
    next_presets: list[Any] = []
    for attempt in range(PRESET_WRITE_ATTEMPTS):
        current_presets, data_version = await read_presets(matter_client, endpoint)
        next_presets = build_next(current_presets)
        on_write(current_presets)
        result = await matter_client.write_atomic_attribute(
            node_id=node.node_id,
            attribute_path=presets_path,
            value=next_presets,
            data_version=data_version,
        )
        status = write_error_status(result)
        if (
            status != _Status.kDataVersionMismatch
            or attempt == PRESET_WRITE_ATTEMPTS - 1
        ):
            break
    if status is not None:
        raise PresetWriteRejectedError(status)
    return next_presets


async def set_thermostat_preset(
    matter_client: MatterClient,
    endpoint: MatterEndpoint,
    *,
    preset_handle: bytes | None,
    preset_scenario: int | None,
    name: str | None,
    heating_setpoint: int | None,
    cooling_setpoint: int | None,
    on_write: Callable[[list[Any]], None],
) -> list[Any]:
    """Add a new preset, or edit an existing one, on the thermostat.

    `preset_handle` is None to add a preset (then `preset_scenario` is
    required); otherwise it identifies the preset to edit, whose scenario
    and built-in flag are kept unchanged. Setpoints are in centidegrees; a
    setpoint of None keeps the current value of an existing preset. `on_write`
    is called with the device's current list right before each write.

    Returns the written list. An added preset has a null handle in it, since
    the device assigns the handle.
    """
    _ensure_presets_supported(endpoint)
    preset_types = (
        endpoint.get_attribute_value(None, clusters.Thermostat.Attributes.PresetTypes)
        or []
    )

    if preset_handle is None:
        if preset_scenario is None:
            raise InvalidPresetDataError("preset_scenario_required")
        preset_type = _validate_new_preset(
            endpoint,
            preset_types,
            preset_scenario,
            name,
            heating_setpoint,
            cooling_setpoint,
        )
        new_preset = _PresetStruct(
            presetHandle=NullValue,
            presetScenario=preset_scenario,
            name=_resolve_name(preset_types, preset_scenario, name),
            coolingSetpoint=cooling_setpoint,
            heatingSetpoint=heating_setpoint,
            builtIn=False,
        )

        def build_add(current_presets: list[Any]) -> list[Any]:
            _validate_preset_limits(endpoint, current_presets, preset_type)
            _validate_unique_preset_name(
                current_presets,
                preset_types,
                preset_scenario,
                new_preset.name,
            )

            return [*current_presets, new_preset]

        return await _write_presets(matter_client, endpoint, build_add, on_write)

    _validate_setpoints(endpoint, heating_setpoint, cooling_setpoint)

    def build_next(current_presets: list[Any]) -> list[Any]:
        for preset in current_presets:
            if preset.presetHandle == preset_handle:
                break
        else:
            raise PresetNotFoundError

        current_name = _normalize(preset.name)
        resolved_name = _resolve_name(preset_types, preset.presetScenario, name)
        if resolved_name is None:
            resolved_name = current_name

        edited_preset = _PresetStruct(
            presetHandle=preset_handle,
            presetScenario=preset.presetScenario,
            name=resolved_name,
            coolingSetpoint=(
                cooling_setpoint
                if cooling_setpoint is not None
                else _normalize(preset.coolingSetpoint)
            ),
            heatingSetpoint=(
                heating_setpoint
                if heating_setpoint is not None
                else _normalize(preset.heatingSetpoint)
            ),
            builtIn=_normalize(preset.builtIn) is True,
        )
        if heating_setpoint is not None or cooling_setpoint is not None:
            _validate_setpoint_deadband(
                endpoint, edited_preset.heatingSetpoint, edited_preset.coolingSetpoint
            )

        if _normalize(edited_preset.name) != current_name:
            _validate_unique_preset_name(
                current_presets,
                preset_types,
                edited_preset.presetScenario,
                edited_preset.name,
            )

        return [
            edited_preset if preset.presetHandle == preset_handle else preset
            for preset in current_presets
        ]

    return await _write_presets(matter_client, endpoint, build_next, on_write)


def _validate_unique_preset_name(
    current_presets: list[Any],
    preset_types: list[Any],
    scenario: int,
    name: str | None,
) -> None:
    """Ensure preset names are unique within their scenario."""
    normalized_name = _normalize(name)

    for preset in current_presets:
        if _normalize(preset.presetScenario) != _normalize(scenario):
            continue

        if _normalize(preset.name) != normalized_name:
            continue

        if normalized_name is not None:
            raise InvalidPresetDataError("preset_name_not_unique")
        if _preset_type_supports_names(preset_types, scenario):
            raise InvalidPresetDataError("preset_name_missing")
        raise InvalidPresetDataError("preset_scenario_names_unsupported")


async def remove_thermostat_preset(
    matter_client: MatterClient,
    endpoint: MatterEndpoint,
    preset_handle: bytes,
    *,
    on_write: Callable[[list[Any]], None],
) -> list[Any]:
    """Remove a preset from the thermostat and return the written list.

    A preset that a schedule references is refused by the device's own write
    rules (§4.3.11.50).
    """
    _ensure_presets_supported(endpoint)

    def build_next(current_presets: list[Any]) -> list[Any]:
        if not any(preset.presetHandle == preset_handle for preset in current_presets):
            raise PresetNotFoundError
        return [
            preset for preset in current_presets if preset.presetHandle != preset_handle
        ]

    return await _write_presets(matter_client, endpoint, build_next, on_write)
