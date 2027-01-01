"""Matter climate platform."""

from asyncio import Lock
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import IntEnum
from functools import partial
from typing import Any, override

from chip.clusters import Objects as clusters
from chip.clusters.Types import Nullable, NullValue
from matter_server.client.exceptions import MatterClientException, ServerVersionTooOld
from matter_server.client.models import device_types
from matter_server.common.errors import MatterError
from matter_server.common.helpers.util import create_attribute_path_from_attribute

from homeassistant.components.climate import (
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    PRESET_AWAY,
    PRESET_HOME,
    PRESET_NONE,
    PRESET_SLEEP,
    ClimateEntity,
    ClimateEntityDescription,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .const import (
    DOMAIN,
    PRESET_SCENARIO_REVERSE_MAP,
    TEMPERATURE_SCALING_FACTOR,
    MatterServiceArgument,
)
from .entity import MatterEntity, MatterEntityDescription
from .helpers import MatterConfigEntry, write_error_status
from .models import MatterDiscoverySchema
from .thermostat_helpers import (
    GetThermostatSchedulesResult,
    get_thermostat_schedules,
    read_presets,
    remove_thermostat_preset,
    resolve_thermostat_schedule_handle,
    set_thermostat_preset,
    system_mode_to_hvac_mode,
    temperature_in_degrees,
)

HUMIDITY_SCALING_FACTOR = 100
HVAC_SYSTEM_MODE_MAP = {
    HVACMode.OFF: 0,
    HVACMode.HEAT_COOL: 1,
    HVACMode.COOL: 3,
    HVACMode.HEAT: 4,
    HVACMode.DRY: 8,
    HVACMode.FAN_ONLY: 7,
}

# Map of Matter PresetScenarioEnum to HA standard preset constants or custom names
# This ensures presets are translated correctly using HA's translation system.
# kUserDefined scenarios always use device-provided names.
PRESET_SCENARIO_TO_HA_PRESET: dict[int, str] = {
    clusters.Thermostat.Enums.PresetScenarioEnum.kOccupied: PRESET_HOME,
    clusters.Thermostat.Enums.PresetScenarioEnum.kUnoccupied: PRESET_AWAY,
    clusters.Thermostat.Enums.PresetScenarioEnum.kSleep: PRESET_SLEEP,
    clusters.Thermostat.Enums.PresetScenarioEnum.kWake: "wake",
    clusters.Thermostat.Enums.PresetScenarioEnum.kVacation: "vacation",
    clusters.Thermostat.Enums.PresetScenarioEnum.kGoingToSleep: "going_to_sleep",
}


def _unique_preset_name(name: str, used_names: set[str]) -> str:
    """Return `name`, with a counter suffix if another preset already uses it."""
    candidate, counter = name, 1
    while candidate in used_names:
        counter += 1
        candidate = f"{name} {counter}"
    return candidate


def _preset_handle(
    preset: clusters.Thermostat.Structs.PresetStruct,
) -> bytes | None:
    """Return the preset's handle, or None if the device reported none."""
    return preset.presetHandle if isinstance(preset.presetHandle, bytes) else None


def _preset_identity(
    preset: clusters.Thermostat.Structs.PresetStruct,
) -> tuple[int, str]:
    """Return the fields of `preset` its assigned name depends on."""
    device_name = "" if preset.name in (None, NullValue) else str(preset.name).strip()
    return (preset.presetScenario, device_name)


def _assign_preset_names(
    indexed_presets: list[tuple[int, clusters.Thermostat.Structs.PresetStruct]],
    *,
    claimed_scenarios: set[int],
    suffixed: set[int],
    used_names: set[str],
) -> dict[int, str]:
    """Return a name for each (original list index, preset) pair.

    The plain scenario name goes to the scenario's built-in preset, or to its
    lowest handle when none is built in, unless `claimed_scenarios` already
    has an owner for it. The list indexes in `suffixed` never get it: they
    already had a suffixed name, and an automation using the plain name was
    meant for another preset. Other presets of that scenario get their device
    name, which is unique per scenario, or their handle appended. A
    user-defined name gets its handle appended too, but only if it actually
    collides with a name already claimed (`used_names`, or `none`, which is
    PRESET_NONE's own name and reserved unconditionally). A nameless preset
    of a scenario Home Assistant doesn't translate keeps the pre-existing
    `Preset{n}` fallback, numbered by its original position in the device's
    list. `used_names` seeds names already taken elsewhere, so these avoid
    them too.
    """
    order = sorted(
        range(len(indexed_presets)),
        key=lambda i: (
            indexed_presets[i][1].builtIn is not True,
            _preset_handle(indexed_presets[i][1]) or b"",
        ),
    )
    owners: set[int] = set()
    claimed_scenarios = set(claimed_scenarios)
    for i in order:
        scenario = indexed_presets[i][1].presetScenario
        if (
            scenario in PRESET_SCENARIO_TO_HA_PRESET
            and scenario not in claimed_scenarios
            and indexed_presets[i][0] not in suffixed
        ):
            claimed_scenarios.add(scenario)
            owners.add(i)

    # Only `none` needs a preemptive check: it is PRESET_NONE's own name but
    # never in `used_names`, since that sentinel is added outside this
    # function. An actual scenario-name collision is already caught below.
    reserved_names = {PRESET_NONE}
    names: dict[int, str] = {}
    used_names = set(used_names)
    for i in sorted(order, key=lambda i: i not in owners):
        original_index, preset = indexed_presets[i]
        handle = _preset_handle(preset)
        handle_suffix = handle.hex() if handle is not None else str(original_index + 1)
        device_name = (
            "" if preset.name in (None, NullValue) else str(preset.name).strip()
        )
        if translation := PRESET_SCENARIO_TO_HA_PRESET.get(preset.presetScenario):
            name = translation
            if i not in owners:
                name = f"{translation} ({device_name or handle_suffix})"
        elif not device_name:
            name = f"Preset{original_index + 1}"
        elif device_name in reserved_names:
            name = f"{device_name} ({handle_suffix})"
        else:
            name = device_name
        if name in used_names:
            name = f"{name} ({handle_suffix})"
        name = _unique_preset_name(name, used_names)
        used_names.add(name)
        names[original_index] = name
    return names


def _sync_preset_names(
    presets: list[clusters.Thermostat.Structs.PresetStruct],
    sticky_names: dict[bytes | None, str],
    sticky_identities: dict[bytes, tuple[int, str]],
) -> list[str]:
    """Return a name for each of `presets`, keeping a handle's existing name.

    Recomputing every name from scratch on each update can move an existing
    name to a different preset when one is added or removed elsewhere, or
    when a removed preset leaves a sibling as the sole survivor of its
    scenario. Instead, a handle whose scenario and device name haven't
    changed since it was last named keeps that name, and so does the owner of
    a scenario's plain name when it is only renamed; only a new, changed, or
    previously unseen handle gets one computed fresh, avoiding the names and
    scenario ownership a stable preset already has.
    """
    names: dict[int, str] = {}
    changed: list[tuple[int, clusters.Thermostat.Structs.PresetStruct]] = []
    claimed_scenarios: set[int] = set()
    suffixed: set[int] = set()
    used_names: set[str] = set()

    for index, preset in enumerate(presets):
        handle = _preset_handle(preset)
        if handle is None or (identity := sticky_identities.get(handle)) is None:
            changed.append((index, preset))
            continue
        name = sticky_names[handle]
        scenario = preset.presetScenario
        plain_name = PRESET_SCENARIO_TO_HA_PRESET.get(scenario)
        owns_plain_name = identity[0] == scenario and name == plain_name
        if not owns_plain_name and identity != _preset_identity(preset):
            if identity[0] == scenario:
                suffixed.add(index)
            changed.append((index, preset))
            continue
        names[index] = name
        used_names.add(name)
        if owns_plain_name:
            claimed_scenarios.add(scenario)

    if changed:
        names.update(
            _assign_preset_names(
                changed,
                claimed_scenarios=claimed_scenarios,
                suffixed=suffixed,
                used_names=used_names,
            )
        )
    return [names[index] for index in range(len(presets))]


SINGLE_SETPOINT_DEVICES: set[tuple[int, int]] = {
    # Some devices only have a single setpoint while the matter spec
    # assumes that you need separate setpoints for heating and cooling.
    # We were told this is just some legacy inheritance from zigbee specs.
    # In the list below specify tuples of (vendorid, productid) of devices for
    # which we just need a single setpoint to control both heating and cooling.
    (0x1209, 0x8000),
    (0x1209, 0x8001),
    (0x1209, 0x8002),
    (0x1209, 0x8003),
    (0x1209, 0x8004),
    (0x1209, 0x8005),
    (0x1209, 0x8006),
    (0x1209, 0x8007),
    (0x1209, 0x8008),
    (0x1209, 0x8009),
    (0x1209, 0x800A),
    (0x1209, 0x800B),
    (0x1209, 0x800C),
    (0x1209, 0x800D),
    (0x1209, 0x800E),
    (0x1209, 0x8010),
    (0x1209, 0x8011),
    (0x1209, 0x8012),
    (0x1209, 0x8013),
    (0x1209, 0x8014),
    (0x1209, 0x8020),
    (0x1209, 0x8021),
    (0x1209, 0x8022),
    (0x1209, 0x8023),
    (0x1209, 0x8024),
    (0x1209, 0x8025),
    (0x1209, 0x8026),
    (0x1209, 0x8027),
    (0x1209, 0x8028),
    (0x1209, 0x8029),
}

SUPPORT_DRY_MODE_DEVICES: set[tuple[int, int]] = {
    # The Matter spec is missing a feature flag if the device supports a dry mode.
    # In the list below specify tuples of (vendorid, productid) of devices that
    # support dry mode.
    (0x0001, 0x0108),
    (0x0001, 0x010A),
    (0x0001, 0x013F),
    (0x118C, 0x2022),
    (0x1209, 0x8000),
    (0x1209, 0x8001),
    (0x1209, 0x8002),
    (0x1209, 0x8003),
    (0x1209, 0x8004),
    (0x1209, 0x8005),
    (0x1209, 0x8006),
    (0x1209, 0x8007),
    (0x1209, 0x8008),
    (0x1209, 0x8009),
    (0x1209, 0x800A),
    (0x1209, 0x800B),
    (0x1209, 0x800C),
    (0x1209, 0x800D),
    (0x1209, 0x800E),
    (0x1209, 0x8010),
    (0x1209, 0x8011),
    (0x1209, 0x8012),
    (0x1209, 0x8013),
    (0x1209, 0x8014),
    (0x1209, 0x8020),
    (0x1209, 0x8021),
    (0x1209, 0x8022),
    (0x1209, 0x8023),
    (0x1209, 0x8024),
    (0x1209, 0x8025),
    (0x1209, 0x8026),
    (0x1209, 0x8027),
    (0x1209, 0x8028),
    (0x1209, 0x8029),
    (0x138C, 0x0101),
    (0x138C, 0x3601),
}

SUPPORT_FAN_MODE_DEVICES: set[tuple[int, int]] = {
    # The Matter spec is missing a feature flag if the device supports a fan-only mode.
    # In the list below specify tuples of (vendorid, productid) of devices that
    # support fan-only mode.
    (0x0001, 0x0101),
    (0x0001, 0x0102),
    (0x0001, 0x0103),
    (0x0001, 0x0104),
    (0x0001, 0x0105),
    (0x0001, 0x0106),
    (0x0001, 0x0107),
    (0x0001, 0x0108),
    (0x0001, 0x0109),
    (0x0001, 0x010A),
    (0x0001, 0x010B),
    (0x0001, 0x010C),
    (0x0001, 0x010D),
    (0x0001, 0x010E),
    (0x0001, 0x010F),
    (0x0001, 0x0110),
    (0x0001, 0x0111),
    (0x0001, 0x0112),
    (0x0001, 0x0113),
    (0x0001, 0x0114),
    (0x0001, 0x0115),
    (0x0001, 0x0116),
    (0x0001, 0x0117),
    (0x0001, 0x0118),
    (0x0001, 0x0119),
    (0x0001, 0x011A),
    (0x0001, 0x011B),
    (0x0001, 0x011C),
    (0x0001, 0x011D),
    (0x0001, 0x011E),
    (0x0001, 0x011F),
    (0x0001, 0x0120),
    (0x0001, 0x0121),
    (0x0001, 0x0122),
    (0x0001, 0x0123),
    (0x0001, 0x0124),
    (0x0001, 0x0125),
    (0x0001, 0x0126),
    (0x0001, 0x0127),
    (0x0001, 0x0128),
    (0x0001, 0x0129),
    (0x0001, 0x012A),
    (0x0001, 0x012B),
    (0x0001, 0x012C),
    (0x0001, 0x012D),
    (0x0001, 0x012E),
    (0x0001, 0x012F),
    (0x0001, 0x0130),
    (0x0001, 0x0131),
    (0x0001, 0x0132),
    (0x0001, 0x0133),
    (0x0001, 0x0134),
    (0x0001, 0x0135),
    (0x0001, 0x0136),
    (0x0001, 0x0137),
    (0x0001, 0x0138),
    (0x0001, 0x0139),
    (0x0001, 0x013A),
    (0x0001, 0x013B),
    (0x0001, 0x013C),
    (0x0001, 0x013D),
    (0x0001, 0x013E),
    (0x0001, 0x013F),
    (0x0001, 0x0140),
    (0x0001, 0x0141),
    (0x0001, 0x0142),
    (0x0001, 0x0143),
    (0x0001, 0x0144),
    (0x0001, 0x0145),
    (0x0001, 0x0146),
    (0x0001, 0x0147),
    (0x0001, 0x0148),
    (0x0001, 0x0149),
    (0x118C, 0x2022),
    (0x1209, 0x8000),
    (0x1209, 0x8001),
    (0x1209, 0x8002),
    (0x1209, 0x8003),
    (0x1209, 0x8004),
    (0x1209, 0x8005),
    (0x1209, 0x8006),
    (0x1209, 0x8007),
    (0x1209, 0x8008),
    (0x1209, 0x8009),
    (0x1209, 0x800A),
    (0x1209, 0x800B),
    (0x1209, 0x800C),
    (0x1209, 0x800D),
    (0x1209, 0x800E),
    (0x1209, 0x8010),
    (0x1209, 0x8011),
    (0x1209, 0x8012),
    (0x1209, 0x8013),
    (0x1209, 0x8014),
    (0x1209, 0x8020),
    (0x1209, 0x8021),
    (0x1209, 0x8022),
    (0x1209, 0x8023),
    (0x1209, 0x8024),
    (0x1209, 0x8025),
    (0x1209, 0x8026),
    (0x1209, 0x8027),
    (0x1209, 0x8028),
    (0x1209, 0x8029),
    (0x131A, 0x1000),
    (0x138C, 0x0101),
    (0x138C, 0x3601),
}

ThermostatFeature = clusters.Thermostat.Bitmaps.Feature


class ThermostatRunningState(IntEnum):
    """Thermostat Running State, Matter spec Thermostat 7.33."""

    Heat = 1  # 1 << 0 = 1
    Cool = 2  # 1 << 1 = 2
    Fan = 4  # 1 << 2 = 4
    HeatStage2 = 8  # 1 << 3 = 8
    CoolStage2 = 16  # 1 << 4 = 16
    FanStage2 = 32  # 1 << 5 = 32
    FanStage3 = 64  # 1 << 6 = 64


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MatterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Matter climate platform from Config Entry."""
    matter = config_entry.runtime_data.adapter
    matter.register_platform_handler(Platform.CLIMATE, async_add_entities)


@dataclass(frozen=True, kw_only=True)
class MatterClimateEntityDescription(ClimateEntityDescription, MatterEntityDescription):
    """Describe Matter Climate entities."""


@dataclass
class MatterClimateExtraStoredData(ExtraStoredData):
    """Store the last running mode and sticky preset names separately from the device state."""

    last_hvac_mode: HVACMode | None
    preset_identities: dict[str, tuple[int, str]]
    preset_names: dict[str, str]

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the stored data."""
        return {
            "last_hvac_mode": self.last_hvac_mode,
            "preset_identities": self.preset_identities,
            "preset_names": self.preset_names,
        }


@dataclass
class _PresetWrite:
    """Track what the device reported around a preset write."""

    # The list the device is known to have; None until a write starts.
    known_presets: list[clusters.Thermostat.Structs.PresetStruct] | None = None
    # The node's cached list when the write started.
    cached_presets: list[clusters.Thermostat.Structs.PresetStruct] | None = None


class MatterClimate(MatterEntity, ClimateEntity, RestoreEntity):
    """Representation of a Matter climate entity."""

    _attr_native_temperature_unit: str = UnitOfTemperature.CELSIUS
    _attr_hvac_mode: HVACMode = HVACMode.OFF
    _matter_presets: list[clusters.Thermostat.Structs.PresetStruct]
    _attr_preset_mode: str | None = None
    _attr_preset_modes: list[str] | None = None
    _feature_map: int | None = None
    _last_hvac_mode: HVACMode | None = None

    _platform_translation_key = "thermostat"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the climate entity."""
        # Initialize preset handle mapping as instance attribute
        # before calling super().__init__() because
        # MatterEntity.__init__() calls _update_from_device()
        # which needs this attribute
        self._matter_presets = []
        self._preset_writes_in_progress = 0
        self._preset_handle_by_name: dict[str, bytes | None] = {}
        self._preset_name_by_handle: dict[bytes | None, str] = {}
        self._preset_identity_by_handle: dict[bytes, tuple[int, str]] = {}
        self._setpoint_hold_lock = Lock()
        super().__init__(*args, **kwargs)

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last running mode and sticky preset names without changing device state."""
        await super().async_added_to_hass()
        if (extra_data := await self.async_get_last_extra_data()) is None:
            return
        data = extra_data.as_dict()
        if self._last_hvac_mode is None:
            last_hvac_mode = data.get("last_hvac_mode")
            if last_hvac_mode in self.hvac_modes and last_hvac_mode != HVACMode.OFF:
                self._last_hvac_mode = HVACMode(last_hvac_mode)
        self._restore_sticky_preset_names(data)

    def _restore_sticky_preset_names(self, data: dict[str, Any]) -> None:
        """Restore preset names, discarding startup guesses that could conflict."""
        restored_identities: dict[str, Any] | None = data.get("preset_identities")
        restored_names: dict[str, str] | None = data.get("preset_names")
        if not restored_identities or not restored_names:
            return
        self._preset_identity_by_handle = {}
        self._preset_name_by_handle = {}
        for handle_hex, name in restored_names.items():
            if (identity := restored_identities.get(handle_hex)) is None:
                continue
            handle = bytes.fromhex(handle_hex)
            self._preset_identity_by_handle[handle] = (identity[0], identity[1])
            self._preset_name_by_handle[handle] = name
        self._update_presets()

    @property
    @override
    def extra_restore_state_data(self) -> MatterClimateExtraStoredData | None:
        """Return the last running mode and sticky preset names for restoration."""
        if self._last_hvac_mode is None and not self._preset_identity_by_handle:
            return None
        return MatterClimateExtraStoredData(
            self._last_hvac_mode,
            {
                handle.hex(): identity
                for handle, identity in self._preset_identity_by_handle.items()
            },
            {
                handle.hex(): name
                for handle, name in self._preset_name_by_handle.items()
                if handle is not None
            },
        )

    @override
    async def async_turn_on(self) -> None:
        """Turn on using the last supported running mode."""
        if self.hvac_mode != HVACMode.OFF:
            return
        if self.get_matter_attribute_value(clusters.OnOff.Attributes.OnOff) is False:
            # Dead front may reject mode writes until the device is powered on.
            await self.send_device_command(clusters.OnOff.Commands.On())
            if (
                system_hvac_mode := self._get_system_hvac_mode()
            ) != HVACMode.OFF and system_hvac_mode in self.hvac_modes:
                return
        if self._last_hvac_mode is not None and self._last_hvac_mode in self.hvac_modes:
            await self.async_set_hvac_mode(self._last_hvac_mode)
        else:
            await super().async_turn_on()

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        target_hvac_mode: HVACMode | None = kwargs.get(ClimateServiceArgument.HVAC_MODE)
        target_temperature: float | None = kwargs.get(
            ClimateServiceArgument.TEMPERATURE
        )
        target_temperature_low: float | None = kwargs.get(
            ClimateServiceArgument.TARGET_TEMP_LOW
        )
        target_temperature_high: float | None = kwargs.get(
            ClimateServiceArgument.TARGET_TEMP_HIGH
        )

        if target_hvac_mode is not None:
            await self.async_set_hvac_mode(target_hvac_mode)
        current_mode = target_hvac_mode or self.hvac_mode

        if target_temperature is not None:
            # single setpoint control
            # Always write: the current value is stale while an earlier write
            # is still in progress, so comparing with it can drop a change.
            if self._uses_cooling_setpoint(current_mode):
                matter_attribute = (
                    clusters.Thermostat.Attributes.OccupiedCoolingSetpoint
                )
            else:
                matter_attribute = (
                    clusters.Thermostat.Attributes.OccupiedHeatingSetpoint
                )
            await self.write_attribute(
                value=round(target_temperature * TEMPERATURE_SCALING_FACTOR),
                matter_attribute=matter_attribute,
            )
            return

        if target_temperature_low is not None:
            # multi setpoint control - low setpoint (heat)
            if self.native_target_temperature_low != target_temperature_low:
                await self.write_attribute(
                    value=round(target_temperature_low * TEMPERATURE_SCALING_FACTOR),
                    matter_attribute=clusters.Thermostat.Attributes.OccupiedHeatingSetpoint,
                )

        if target_temperature_high is not None:
            # multi setpoint control - high setpoint (cool)
            if self.native_target_temperature_high != target_temperature_high:
                await self.write_attribute(
                    value=round(target_temperature_high * TEMPERATURE_SCALING_FACTOR),
                    matter_attribute=clusters.Thermostat.Attributes.OccupiedCoolingSetpoint,
                )

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new preset mode."""
        preset_handle = self._preset_handle_by_name[preset_mode]

        command = clusters.Thermostat.Commands.SetActivePresetRequest(
            presetHandle=preset_handle
        )
        await self.send_device_command(command)

        # Optimistic update is required because Matter devices usually confirm
        # preset changes asynchronously via a later attribute subscription.
        # Additionally, some devices based on connectedhomeip do not send a
        # subscription report for ActivePresetHandle after SetActivePresetRequest
        # because thermostat-server-presets.cpp/SetActivePreset() updates the
        # value without notifying the reporting engine. Keep this optimistic
        # update as a workaround for that SDK bug and for normal report delays.
        # Reference: project-chip/connectedhomeip,
        # src/app/clusters/thermostat-server/thermostat-server-presets.cpp.
        self._attr_preset_mode = preset_mode
        self.async_write_ha_state()

        # Keep the local ActivePresetHandle in sync until subscription update.
        active_preset_path = create_attribute_path_from_attribute(
            endpoint_id=self._endpoint.endpoint_id,
            attribute=clusters.Thermostat.Attributes.ActivePresetHandle,
        )
        self._endpoint.set_attribute_value(active_preset_path, preset_handle)

    def _get_preset_handle(self, preset_mode: str) -> bytes | None:
        """Return the handle of a named preset, raising if it is unknown."""
        if preset_mode not in self._preset_handle_by_name:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="preset_unknown",
                translation_placeholders={"preset_mode": preset_mode},
            )
        return self._preset_handle_by_name[preset_mode]

    @asynccontextmanager
    async def _preset_write(self) -> AsyncIterator[_PresetWrite]:
        """Translate client errors of a preset write and refresh presets after it."""
        write = _PresetWrite()
        try:
            yield write
        except ServerVersionTooOld as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="preset_server_too_old"
            ) from err
        except (MatterError, MatterClientException) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="preset_update_failed"
            ) from err
        finally:
            if write.known_presets is not None:
                try:
                    await self._resolve_empty_presets(write.known_presets)
                finally:
                    self._preset_writes_in_progress -= 1
                    self._update_presets()
                    self.async_write_ha_state()

    async def _resolve_empty_presets(
        self, known_presets: list[clusters.Thermostat.Structs.PresetStruct]
    ) -> None:
        """Replace an empty list left by a write, unless the device confirms it.

        An empty report can be an intermediate state of the atomic write, or
        mean that the last preset was removed elsewhere.
        """
        if not known_presets or self._get_cached_presets():
            return
        attribute = clusters.Thermostat.Attributes.Presets
        empty_report = self.get_matter_attribute_value(attribute)
        try:
            presets, _ = await read_presets(self.matter_client, self._endpoint)
        except HomeAssistantError, MatterError, MatterClientException:
            presets = known_presets
        # Each report stores a new list object, so this also detects a newer empty one.
        if self.get_matter_attribute_value(attribute) is empty_report:
            self._cache_presets(presets)

    def _get_cached_presets(self) -> list[clusters.Thermostat.Structs.PresetStruct]:
        """Return the presets in the node's cache."""
        return (
            self.get_matter_attribute_value(clusters.Thermostat.Attributes.Presets)
            or []
        )

    def _cache_presets(
        self, presets: list[clusters.Thermostat.Structs.PresetStruct]
    ) -> None:
        """Store a list in the node's cache until the device reports its own."""
        self._endpoint.set_attribute_value(
            self.get_matter_attribute_path(clusters.Thermostat.Attributes.Presets),
            presets,
        )

    def _preset_write_started(
        self,
        write: _PresetWrite,
        presets: list[clusters.Thermostat.Structs.PresetStruct],
    ) -> None:
        """Hide empty reports from now on, and remember the lists before the write."""
        if write.known_presets is None:
            self._preset_writes_in_progress += 1
        write.known_presets = presets
        write.cached_presets = self._get_cached_presets()

    def _apply_written_presets(
        self,
        write: _PresetWrite,
        presets: list[clusters.Thermostat.Structs.PresetStruct],
    ) -> None:
        """Cache a written list, unless the device already reported a newer one."""
        cached_presets = self._get_cached_presets()
        if cached_presets and cached_presets in (
            write.cached_presets,
            write.known_presets,
        ):
            self._cache_presets(presets)
        write.known_presets = presets

    async def async_set_thermostat_preset(self, **kwargs: Any) -> None:
        """Create a new thermostat preset, or edit an existing one."""
        preset_mode: str | None = kwargs.get(ClimateServiceArgument.PRESET_MODE)
        preset_scenario_str: str | None = kwargs.get(
            MatterServiceArgument.PRESET_SCENARIO
        )
        preset_handle: bytes | None = None
        if preset_mode is not None:
            if preset_scenario_str is not None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="preset_scenario_not_editable",
                )
            preset_handle = self._get_preset_handle(preset_mode)
            if preset_handle is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="preset_not_editable",
                    translation_placeholders={"preset_mode": preset_mode},
                )
        preset_scenario = (
            PRESET_SCENARIO_REVERSE_MAP[preset_scenario_str]
            if preset_scenario_str is not None
            else None
        )
        heating_setpoint: float | None = kwargs.get(
            MatterServiceArgument.HEATING_SETPOINT
        )
        cooling_setpoint: float | None = kwargs.get(
            MatterServiceArgument.COOLING_SETPOINT
        )
        async with self._preset_write() as write:
            written_presets = await set_thermostat_preset(
                self.matter_client,
                self._endpoint,
                preset_handle=preset_handle,
                preset_scenario=preset_scenario,
                name=kwargs.get(MatterServiceArgument.NAME),
                heating_setpoint=(
                    round(heating_setpoint * TEMPERATURE_SCALING_FACTOR)
                    if heating_setpoint is not None
                    else None
                ),
                cooling_setpoint=(
                    round(cooling_setpoint * TEMPERATURE_SCALING_FACTOR)
                    if cooling_setpoint is not None
                    else None
                ),
                on_write=partial(self._preset_write_started, write),
            )
            # An added preset has no handle until the device reports it.
            if preset_handle is not None:
                self._apply_written_presets(write, written_presets)

    async def async_clear_thermostat_preset(self, **kwargs: Any) -> None:
        """Remove a thermostat preset."""
        preset_mode: str = kwargs[ClimateServiceArgument.PRESET_MODE]
        preset_handle = self._get_preset_handle(preset_mode)
        if preset_handle is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="preset_not_removable",
                translation_placeholders={"preset_mode": preset_mode},
            )
        if any(
            p.presetHandle == preset_handle and p.builtIn is True
            for p in self._matter_presets
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="preset_builtin_not_removable",
            )
        if preset_handle == self.get_matter_attribute_value(
            clusters.Thermostat.Attributes.ActivePresetHandle
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="preset_active_not_removable"
            )
        async with self._preset_write() as write:
            self._apply_written_presets(
                write,
                await remove_thermostat_preset(
                    self.matter_client,
                    self._endpoint,
                    preset_handle,
                    on_write=partial(self._preset_write_started, write),
                ),
            )

    async def async_get_thermostat_schedules(self) -> GetThermostatSchedulesResult:
        """Get the schedules stored on the thermostat."""
        return get_thermostat_schedules(self._endpoint)

    async def async_set_thermostat_active_schedule(
        self, *, schedule_handle: str | None = None, schedule_name: str | None = None
    ) -> None:
        """Activate a stored thermostat schedule."""
        handle = resolve_thermostat_schedule_handle(
            self._endpoint,
            schedule_handle=schedule_handle,
            schedule_name=schedule_name,
        )
        await self.send_device_command(
            clusters.Thermostat.Commands.SetActiveScheduleRequest(scheduleHandle=handle)
        )

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""

        system_mode_value = HVAC_SYSTEM_MODE_MAP.get(hvac_mode)
        if system_mode_value is None:
            raise ValueError(f"Unsupported hvac mode {hvac_mode} in Matter")
        await self.write_attribute(
            value=system_mode_value,
            matter_attribute=clusters.Thermostat.Attributes.SystemMode,
        )
        # we need to optimistically update the attribute's value here
        # to prevent a race condition when adjusting the mode and temperature
        # in the same call
        system_mode_path = create_attribute_path_from_attribute(
            endpoint_id=self._endpoint.endpoint_id,
            attribute=clusters.Thermostat.Attributes.SystemMode,
        )
        self._endpoint.set_attribute_value(system_mode_path, system_mode_value)
        self._update_from_device()

    async def async_set_thermostat_setpoint_hold(
        self, *, enabled: bool, duration: int | None = None
    ) -> None:
        """Hold or release the thermostat's current setpoint."""
        attributes = clusters.Thermostat.Attributes
        if not self._endpoint.has_attribute(None, attributes.TemperatureSetpointHold):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="thermostat_setpoint_hold_not_supported",
            )
        async with self._setpoint_hold_lock:
            if enabled:
                if self._endpoint.has_attribute(
                    None, attributes.TemperatureSetpointHoldDuration
                ):
                    # An untimed hold must clear any duration left by a previous hold.
                    await self._async_write_hold_attribute(
                        attributes.TemperatureSetpointHoldDuration,
                        duration if duration is not None else NullValue,
                    )
                elif duration is not None:
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key="thermostat_setpoint_hold_duration_not_supported",
                    )

            hold = clusters.Thermostat.Enums.TemperatureSetpointHoldEnum
            await self._async_write_hold_attribute(
                attributes.TemperatureSetpointHold,
                hold.kSetpointHoldOn if enabled else hold.kSetpointHoldOff,
            )

    async def _async_write_hold_attribute(
        self,
        attribute: type[clusters.ClusterAttributeDescriptor],
        value: int | Nullable,
    ) -> None:
        """Check the thermostat accepted the write before continuing."""
        result = await self.write_attribute(value=value, matter_attribute=attribute)
        if status := write_error_status(result):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="thermostat_setpoint_hold_failed",
                translation_placeholders={"status": str(status)},
            )

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        self._calculate_features()

        self._attr_native_current_temperature = self._get_temperature_in_degrees(
            clusters.Thermostat.Attributes.LocalTemperature
        )
        self._attr_current_humidity = (
            int(raw_measured_humidity) / HUMIDITY_SCALING_FACTOR
            if (
                raw_measured_humidity := self.get_matter_attribute_value(
                    clusters.RelativeHumidityMeasurement.Attributes.MeasuredValue
                )
            )
            is not None
            else None
        )

        self._update_presets()

        self._update_hvac_mode_and_action()
        # Dedicated power masks the selected SystemMode as off in the entity state.
        if (
            system_hvac_mode := self._get_system_hvac_mode()
        ) != HVACMode.OFF and system_hvac_mode in self.hvac_modes:
            self._last_hvac_mode = system_hvac_mode
        self._update_target_temperatures()
        self._update_temperature_limits()

    @callback
    def _update_presets(self) -> None:
        """Update preset modes and active preset."""
        # Check if the device supports presets feature before attempting to load.
        # Use the already computed supported features instead of re-reading
        # the FeatureMap attribute to keep a single source of truth and avoid
        # casting None when the attribute is temporarily unavailable.
        supported_features = self._attr_supported_features or 0
        if not (supported_features & ClimateEntityFeature.PRESET_MODE):
            # Device does not support presets, skip preset update
            self._preset_handle_by_name.clear()
            self._preset_name_by_handle.clear()
            self._preset_identity_by_handle.clear()
            self._attr_preset_modes = []
            self._attr_preset_mode = None
            return

        presets = self._get_cached_presets()
        # The device may report an empty list in the middle of an atomic write.
        if presets or not self._preset_writes_in_progress:
            self._matter_presets = presets

        names = _sync_preset_names(
            self._matter_presets,
            self._preset_name_by_handle,
            self._preset_identity_by_handle,
        )
        self._preset_handle_by_name = {}
        # An empty list can be the intermediate state of an atomic write, so it
        # keeps the names for when the handles are reported again.
        if self._matter_presets:
            self._preset_name_by_handle = {}
            self._preset_identity_by_handle = {}
        for preset, preset_name in zip(self._matter_presets, names, strict=True):
            preset_handle = _preset_handle(preset)
            self._preset_handle_by_name[preset_name] = preset_handle
            self._preset_name_by_handle[preset_handle] = preset_name
            if preset_handle is not None:
                self._preset_identity_by_handle[preset_handle] = _preset_identity(
                    preset
                )

        # Always include PRESET_NONE to allow users to clear the preset
        self._preset_handle_by_name[PRESET_NONE] = None
        self._preset_name_by_handle[None] = PRESET_NONE

        self._attr_preset_modes = list(self._preset_handle_by_name)

        # Update active preset mode
        active_preset_handle = self.get_matter_attribute_value(
            clusters.Thermostat.Attributes.ActivePresetHandle
        )
        active_preset = self._preset_name_by_handle.get(active_preset_handle)
        self._attr_preset_mode = (
            active_preset
            if active_preset in self._preset_handle_by_name
            else PRESET_NONE
        )

    @callback
    def _update_hvac_mode_and_action(self) -> None:
        """Update HVAC mode and action from device."""
        if self.get_matter_attribute_value(clusters.OnOff.Attributes.OnOff) is False:
            # special case: the appliance has a dedicated Power
            # switch on the OnOff cluster
            # if the mains power is off - treat it as if the
            # HVAC mode is off
            self._attr_hvac_mode = HVACMode.OFF
            self._attr_hvac_action = None
        else:
            self._attr_hvac_mode = self._get_system_hvac_mode()
            # running state is an optional attribute
            # which we map to hvac_action if it exists (its value is not None);
            # a value of 0 (no relay active) is a valid state and means idle
            self._attr_hvac_action = None
            if (
                running_state_value := self.get_matter_attribute_value(
                    clusters.Thermostat.Attributes.ThermostatRunningState
                )
            ) is not None:
                if running_state_value & (
                    ThermostatRunningState.Heat | ThermostatRunningState.HeatStage2
                ):
                    self._attr_hvac_action = HVACAction.HEATING
                elif running_state_value & (
                    ThermostatRunningState.Cool | ThermostatRunningState.CoolStage2
                ):
                    self._attr_hvac_action = HVACAction.COOLING
                elif running_state_value & (
                    ThermostatRunningState.Fan
                    | ThermostatRunningState.FanStage2
                    | ThermostatRunningState.FanStage3
                ):
                    self._attr_hvac_action = HVACAction.FAN
                elif running_state_value == 0 and self._attr_hvac_mode == HVACMode.OFF:
                    self._attr_hvac_action = HVACAction.OFF
                elif running_state_value == 0:
                    self._attr_hvac_action = HVACAction.IDLE
                else:
                    self._attr_hvac_action = HVACAction.OFF

    @callback
    def _get_system_hvac_mode(self) -> HVACMode:
        """Return the selected HVAC mode independently of dedicated power."""
        return system_mode_to_hvac_mode(
            self.get_matter_attribute_value(clusters.Thermostat.Attributes.SystemMode)
        )

    @callback
    def _update_target_temperatures(self) -> None:
        """Update target temperature or temperature range."""
        supports_range = (
            self._attr_supported_features
            & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        )
        if supports_range and self._attr_hvac_mode == HVACMode.HEAT_COOL:
            self._attr_native_target_temperature = None
            self._attr_native_target_temperature_high = (
                self._get_temperature_in_degrees(
                    clusters.Thermostat.Attributes.OccupiedCoolingSetpoint
                )
            )
            self._attr_native_target_temperature_low = self._get_temperature_in_degrees(
                clusters.Thermostat.Attributes.OccupiedHeatingSetpoint
            )
        else:
            self._attr_native_target_temperature_high = None
            self._attr_native_target_temperature_low = None
            # update target_temperature
            if self._uses_cooling_setpoint(self._attr_hvac_mode):
                self._attr_native_target_temperature = self._get_temperature_in_degrees(
                    clusters.Thermostat.Attributes.OccupiedCoolingSetpoint
                )
            else:
                self._attr_native_target_temperature = self._get_temperature_in_degrees(
                    clusters.Thermostat.Attributes.OccupiedHeatingSetpoint
                )

    @callback
    def _uses_cooling_setpoint(self, hvac_mode: HVACMode | None) -> bool:
        """Return if the single setpoint in this mode is the cooling one."""
        if hvac_mode == HVACMode.COOL:
            return True
        if hvac_mode in (HVACMode.HEAT, HVACMode.HEAT_COOL):
            return False
        # The heating setpoint is only mandatory with the Heating feature
        feature_map = self._feature_map or 0
        return bool(feature_map & ThermostatFeature.kCooling) and not (
            feature_map & ThermostatFeature.kHeating
        )

    @callback
    def _update_temperature_limits(self) -> None:
        """Update min and max temperature limits."""
        # update min_temp
        if self._uses_cooling_setpoint(self._attr_hvac_mode):
            min_attrs = (
                clusters.Thermostat.Attributes.MinCoolSetpointLimit,
                clusters.Thermostat.Attributes.AbsMinCoolSetpointLimit,
            )
        else:
            min_attrs = (
                clusters.Thermostat.Attributes.MinHeatSetpointLimit,
                clusters.Thermostat.Attributes.AbsMinHeatSetpointLimit,
            )
        if (
            value := self._get_effective_temperature_limit(max, *min_attrs)
        ) is not None:
            self._attr_min_temp = value
        else:
            self._attr_min_temp = DEFAULT_MIN_TEMP

        # update max_temp
        if (
            self._uses_cooling_setpoint(self._attr_hvac_mode)
            or self._attr_hvac_mode == HVACMode.HEAT_COOL
        ):
            max_attrs = (
                clusters.Thermostat.Attributes.MaxCoolSetpointLimit,
                clusters.Thermostat.Attributes.AbsMaxCoolSetpointLimit,
            )
        else:
            max_attrs = (
                clusters.Thermostat.Attributes.MaxHeatSetpointLimit,
                clusters.Thermostat.Attributes.AbsMaxHeatSetpointLimit,
            )
        if (
            value := self._get_effective_temperature_limit(min, *max_attrs)
        ) is not None:
            self._attr_max_temp = value
        else:
            self._attr_max_temp = DEFAULT_MAX_TEMP

    @callback
    def _calculate_features(
        self,
    ) -> None:
        """Calculate features for HA Thermostat platform from Matter FeatureMap."""
        feature_map = int(
            self.get_matter_attribute_value(clusters.Thermostat.Attributes.FeatureMap)
        )
        # NOTE: the featuremap can dynamically change, so we need to update the
        # supported features if the featuremap changes.
        # work out supported features and presets from matter featuremap
        if self._feature_map == feature_map:
            return
        self._feature_map = feature_map
        device_info = self._endpoint.node.device_info
        product_id = device_info.productID if device_info is not None else None
        vendor_id = device_info.vendorID if device_info is not None else None
        self._attr_hvac_modes: list[HVACMode] = [HVACMode.OFF]
        self._attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.TURN_OFF
        )
        if feature_map & ThermostatFeature.kPresets:
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE
        # determine supported hvac modes
        if feature_map & ThermostatFeature.kHeating:
            self._attr_hvac_modes.append(HVACMode.HEAT)
        if feature_map & ThermostatFeature.kCooling:
            self._attr_hvac_modes.append(HVACMode.COOL)
        if (vendor_id, product_id) in SUPPORT_DRY_MODE_DEVICES:
            self._attr_hvac_modes.append(HVACMode.DRY)
        if (vendor_id, product_id) in SUPPORT_FAN_MODE_DEVICES:
            self._attr_hvac_modes.append(HVACMode.FAN_ONLY)
        if feature_map & ThermostatFeature.kAutoMode:
            self._attr_hvac_modes.append(HVACMode.HEAT_COOL)
            # only enable temperature_range feature if the device actually supports that

            if (vendor_id, product_id) not in SINGLE_SETPOINT_DEVICES:
                self._attr_supported_features |= (
                    ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
                )
        if any(mode for mode in self.hvac_modes if mode != HVACMode.OFF):
            self._attr_supported_features |= ClimateEntityFeature.TURN_ON

    @callback
    def _get_effective_temperature_limit(
        self,
        pick_limit: Callable[[list[float]], float],
        *attributes: type[clusters.ClusterAttributeDescriptor],
    ) -> float | None:
        """Return the tightest non-None temperature limit across attributes."""
        values = [
            value
            for attribute in attributes
            if (value := self._get_temperature_in_degrees(attribute)) is not None
        ]
        return pick_limit(values) if values else None

    @callback
    def _get_temperature_in_degrees(
        self, attribute: type[clusters.ClusterAttributeDescriptor]
    ) -> float | None:
        """Return the scaled temperature value for the given attribute."""
        return temperature_in_degrees(self.get_matter_attribute_value(attribute))


# Discovery schema(s) to map Matter Attributes to HA entities
DISCOVERY_SCHEMAS = [
    MatterDiscoverySchema(
        platform=Platform.CLIMATE,
        entity_description=MatterClimateEntityDescription(
            key="MatterThermostat",
            name=None,
        ),
        entity_class=MatterClimate,
        required_attributes=(clusters.Thermostat.Attributes.LocalTemperature,),
        optional_attributes=(
            clusters.Thermostat.Attributes.FeatureMap,
            clusters.Thermostat.Attributes.ControlSequenceOfOperation,
            clusters.Thermostat.Attributes.AbsMinHeatSetpointLimit,
            clusters.Thermostat.Attributes.AbsMaxHeatSetpointLimit,
            clusters.Thermostat.Attributes.AbsMinCoolSetpointLimit,
            clusters.Thermostat.Attributes.AbsMaxCoolSetpointLimit,
            clusters.Thermostat.Attributes.MinHeatSetpointLimit,
            clusters.Thermostat.Attributes.MaxHeatSetpointLimit,
            clusters.Thermostat.Attributes.MinCoolSetpointLimit,
            clusters.Thermostat.Attributes.MaxCoolSetpointLimit,
            clusters.Thermostat.Attributes.NumberOfPresets,
            clusters.Thermostat.Attributes.Occupancy,
            clusters.Thermostat.Attributes.OccupiedCoolingSetpoint,
            clusters.Thermostat.Attributes.OccupiedHeatingSetpoint,
            clusters.Thermostat.Attributes.Presets,
            clusters.Thermostat.Attributes.PresetTypes,
            clusters.Thermostat.Attributes.ActivePresetHandle,
            clusters.Thermostat.Attributes.SystemMode,
            clusters.Thermostat.Attributes.ThermostatRunningMode,
            clusters.Thermostat.Attributes.ThermostatRunningState,
            clusters.Thermostat.Attributes.TemperatureSetpointHold,
            clusters.Thermostat.Attributes.UnoccupiedCoolingSetpoint,
            clusters.Thermostat.Attributes.UnoccupiedHeatingSetpoint,
            clusters.RelativeHumidityMeasurement.Attributes.MeasuredValue,
            clusters.OnOff.Attributes.OnOff,
        ),
        device_type=(device_types.Thermostat, device_types.RoomAirConditioner),
        allow_multi=True,  # also used for sensor entity
        allow_none_value=True,
    ),
]
