"""Sensor platform for Roomba."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from roombapy import RoombaClient

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfArea,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from . import roomba_reported_state
from .entity import IRobotEntity
from .models import RoombaConfigEntry


@dataclass(frozen=True, kw_only=True)
class RoombaSensorEntityDescription(SensorEntityDescription):
    """Immutable class for describing Roomba data."""

    value_fn: Callable[[IRobotEntity], StateType]

    # IRobotEntity.new_state_filter drops messages whose only reported key is
    # "signal", so that a Wi-Fi update does not wake every entity. Sensors that
    # actually read "signal" have to opt back in or they never refresh.
    refresh_on_signal: bool = False

    exists_fn: Callable[[dict[str, Any]], bool] = lambda _: True


PHASE_TO_STATUS = {
    "charge": "charging",
    "chargingerror": "charging_error",
    "evac": "emptying",
    "hmMidMsn": "recharging",
    "hmPostMsn": "returning_finished",
    "hmUsrDock": "returning_canceled",
    "pause": "paused",
    "refill": "refilling",
    "run": "cleaning",
    "spot": "spot_cleaning",
    "stop": "stopped",
    "stuck": "stuck",
}


def _battery_cycles(entity: IRobotEntity) -> int | None:
    """Return the battery cycles, falling back to the battery's own count."""
    return next(
        (
            value
            for value in (
                entity.battery_stats.get("nLithChrg"),
                entity.battery_stats.get("nNimhChrg"),
                entity.battery_info.get("cCount"),
            )
            if value is not None
        ),
        None,
    )


def _total_cleaning_minutes(entity: IRobotEntity) -> int | None:
    """Return the lifetime cleaning time in minutes."""
    hours = entity.run_stats.get("hr")
    minutes = entity.run_stats.get("min")
    if hours is None and minutes is None:
        return None
    return (hours or 0) * 60 + (minutes or 0)


SENSORS: list[RoombaSensorEntityDescription] = [
    RoombaSensorEntityDescription(
        key="battery",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: self.vacuum_state.get("batPct"),
    ),
    RoombaSensorEntityDescription(
        key="tank_level",
        translation_key="tank_level",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: self.tank_level,
        exists_fn=lambda state: "tankLvl" in state,
    ),
    RoombaSensorEntityDescription(
        key="dock_tank_level",
        translation_key="dock_tank_level",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: self.dock_tank_level,
        exists_fn=lambda state: "tankLvl" in state.get("dock", {}),
    ),
    RoombaSensorEntityDescription(
        key="battery_cycles",
        translation_key="battery_cycles",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_battery_cycles,
    ),
    RoombaSensorEntityDescription(
        key="total_cleaning_time",
        translation_key="total_cleaning_time",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_total_cleaning_minutes,
    ),
    RoombaSensorEntityDescription(
        key="average_mission_time",
        translation_key="average_mission_time",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: self.mission_stats.get("aMssnM"),
    ),
    RoombaSensorEntityDescription(
        key="total_missions",
        translation_key="total_missions",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="Missions",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: self.mission_stats.get("nMssn"),
    ),
    RoombaSensorEntityDescription(
        key="successful_missions",
        translation_key="successful_missions",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="Missions",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: self.mission_stats.get("nMssnOk"),
    ),
    RoombaSensorEntityDescription(
        key="canceled_missions",
        translation_key="canceled_missions",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="Missions",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: self.mission_stats.get("nMssnC"),
    ),
    RoombaSensorEntityDescription(
        key="failed_missions",
        translation_key="failed_missions",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="Missions",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: self.mission_stats.get("nMssnF"),
    ),
    RoombaSensorEntityDescription(
        key="scrubs_count",
        translation_key="scrubs_count",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="Scrubs",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: self.run_stats.get("nScrubs"),
        entity_registry_enabled_default=False,
    ),
    RoombaSensorEntityDescription(
        key="total_cleaned_area",
        translation_key="total_cleaned_area",
        device_class=SensorDeviceClass.AREA,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfArea.SQUARE_FEET,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Reported in hundreds of square feet
        value_fn=lambda self: (
            None if (sqft := self.run_stats.get("sqft")) is None else sqft * 100
        ),
        suggested_display_precision=0,
        entity_registry_enabled_default=False,
    ),
    RoombaSensorEntityDescription(
        key="last_mission",
        translation_key="last_mission",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: self.last_mission,
        entity_registry_enabled_default=False,
    ),
    RoombaSensorEntityDescription(
        key="status",
        translation_key="status",
        device_class=SensorDeviceClass.ENUM,
        options=list(PHASE_TO_STATUS.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda self: PHASE_TO_STATUS.get(
            self.vacuum_state.get("cleanMissionStatus", {}).get("phase")
        ),
    ),
    RoombaSensorEntityDescription(
        key="rssi",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        refresh_on_signal=True,
        value_fn=lambda self: self.vacuum_state.get("signal", {}).get("rssi"),
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the iRobot Roomba vacuum cleaner."""
    domain_data = config_entry.runtime_data
    roomba = domain_data.roomba
    blid = domain_data.blid

    reported = roomba_reported_state(roomba)
    async_add_entities(
        RoombaSensor(roomba, blid, description)
        for description in SENSORS
        if description.exists_fn(reported)
    )

    # The first report can be partial, so add the rest once the robot reports them
    pending = [
        description for description in SENSORS if not description.exists_fn(reported)
    ]

    @callback
    def _async_add_reported_sensors(_json_data: dict[str, Any]) -> None:
        reported = roomba_reported_state(roomba)
        if not (new := [d for d in pending if d.exists_fn(reported)]):
            return
        for description in new:
            pending.remove(description)
        async_add_entities(RoombaSensor(roomba, blid, d) for d in new)

    if pending:
        config_entry.async_on_unload(
            roomba.register_on_message_callback(_async_add_reported_sensors)
        )


class RoombaSensor(IRobotEntity, SensorEntity):
    """Roomba sensor."""

    entity_description: RoombaSensorEntityDescription

    def __init__(
        self,
        roomba: RoombaClient,
        blid: str,
        entity_description: RoombaSensorEntityDescription,
    ) -> None:
        """Initialize Roomba sensor."""
        super().__init__(roomba, blid)
        self.entity_description = entity_description

    @override
    def new_state_filter(self, new_state):
        """Also accept Wi-Fi only messages for sensors that read them."""
        if self.entity_description.refresh_on_signal and "signal" in new_state:
            return True
        return super().new_state_filter(new_state)

    @property
    @override
    def unique_id(self) -> str:
        """Return a unique ID."""
        return f"{self.entity_description.key}_{self._blid}"

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        return self.entity_description.value_fn(self)
