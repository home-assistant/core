"""Sensor platform for the Bambu Lab integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import override

from aiobambulab import (
    Ams,
    AmsFeature,
    BambuLabClient,
    Extruder,
    ExtruderPosition,
    Filament,
    NozzleModel,
    PrinterFeature,
    PrinterState,
    PrintStage,
    PrintState,
    RackSlotState,
    ToolType,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util.dt import utcnow
from homeassistant.util.variance import ignore_variance

from . import BambuLabConfigEntry
from .const import DOMAIN
from .entity import (
    BambuLabAmsEntity,
    BambuLabAmsSlotEntity,
    BambuLabEntity,
    BambuLabExternalSpoolEntity,
    BambuLabLoadedFilamentEntity,
    BambuLabRackEntity,
    BambuLabRackSlotEntity,
)

# The printer pushes its state, there is nothing to limit.
PARALLEL_UPDATES = 0

# The printer reports the remaining time in whole minutes. A smaller change of
# the moment the print finishes is rounding, or the clock that moved.
PRINT_FINISH_VARIANCE = timedelta(minutes=2)

# The states in which the printer knows how long the print still takes.
PRINT_IN_PROGRESS = {PrintState.PREPARING, PrintState.PRINTING, PrintState.PAUSED}

SLOT_EMPTY = "empty"
EXTERNAL_SPOOL_EMPTY = "empty"
RACK_SLOT_EMPTY = "empty"
RACK_NONE_MOUNTED = "none"
NO_FILAMENT_LOADED = "none"
HOTEND_NO_FILAMENT = "none"


@dataclass(frozen=True, kw_only=True)
class BambuLabSensorEntityDescription(SensorEntityDescription):
    """Describe a Bambu Lab sensor."""

    value_fn: Callable[[PrinterState], StateType]


SENSORS: tuple[BambuLabSensorEntityDescription, ...] = (
    BambuLabSensorEntityDescription(
        key="print_status",
        translation_key="print_status",
        device_class=SensorDeviceClass.ENUM,
        options=[state.value for state in PrintState],
        value_fn=lambda state: state.print_state,
    ),
    BambuLabSensorEntityDescription(
        key="current_stage",
        translation_key="current_stage",
        device_class=SensorDeviceClass.ENUM,
        options=[stage.value for stage in PrintStage],
        value_fn=lambda state: state.stage,
    ),
    BambuLabSensorEntityDescription(
        key="job_name",
        translation_key="job_name",
        value_fn=lambda state: state.job_name,
    ),
    BambuLabSensorEntityDescription(
        key="print_progress",
        translation_key="print_progress",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda state: state.progress,
    ),
    BambuLabSensorEntityDescription(
        key="current_layer",
        translation_key="current_layer",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda state: state.current_layer,
    ),
    BambuLabSensorEntityDescription(
        key="total_layers",
        translation_key="total_layers",
        value_fn=lambda state: state.total_layers,
    ),
    BambuLabSensorEntityDescription(
        key="bed_temperature",
        translation_key="bed_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda state: state.bed_temperature,
    ),
    BambuLabSensorEntityDescription(
        key="bed_target_temperature",
        translation_key="bed_target_temperature",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda state: state.bed_target_temperature,
    ),
)

# Not every printer measures the temperature of its chamber.
CHAMBER_TEMPERATURE_SENSOR = BambuLabSensorEntityDescription(
    key="chamber_temperature",
    translation_key="chamber_temperature",
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    suggested_display_precision=0,
    value_fn=lambda state: state.chamber_temperature,
)


def _extruder_value(
    position: ExtruderPosition, value_fn: Callable[[Extruder], StateType]
) -> Callable[[PrinterState], StateType]:
    """Return a function that reads a value of the extruder at a position."""
    return lambda state: (
        None
        if (extruder := state.extruders.get(position)) is None
        else value_fn(extruder)
    )


def _nozzle_temperature_sensor(
    key: str,
    position: ExtruderPosition,
    value_fn: Callable[[Extruder], StateType],
    entity_category: EntityCategory | None = None,
) -> BambuLabSensorEntityDescription:
    """Return the description of a nozzle temperature sensor of an extruder."""
    return BambuLabSensorEntityDescription(
        key=key,
        translation_key=key,
        entity_category=entity_category,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=_extruder_value(position, value_fn),
    )


def _nozzle_temperature_sensors(
    position: ExtruderPosition, prefix: str = ""
) -> tuple[BambuLabSensorEntityDescription, ...]:
    """Return the descriptions of the nozzle temperature sensors of an extruder."""
    return (
        _nozzle_temperature_sensor(
            f"{prefix}nozzle_temperature",
            position,
            lambda extruder: extruder.temperature,
        ),
        _nozzle_temperature_sensor(
            f"{prefix}nozzle_target_temperature",
            position,
            lambda extruder: extruder.target_temperature,
            EntityCategory.DIAGNOSTIC,
        ),
    )


# A printer with one extruder has the right one.
NOZZLE_SENSORS = _nozzle_temperature_sensors(ExtruderPosition.RIGHT)

DUAL_NOZZLE_SENSORS = (
    *(
        description
        for position in ExtruderPosition
        for description in _nozzle_temperature_sensors(position, f"{position}_")
    ),
    BambuLabSensorEntityDescription(
        key="active_nozzle",
        translation_key="active_nozzle",
        device_class=SensorDeviceClass.ENUM,
        options=[position.value for position in ExtruderPosition],
        value_fn=lambda state: next(
            (
                position
                for position, extruder in state.extruders.items()
                if extruder.active
            ),
            None,
        ),
    ),
)


@dataclass(frozen=True, kw_only=True)
class BambuLabAmsSensorEntityDescription(SensorEntityDescription):
    """Describe a sensor of an AMS."""

    feature: AmsFeature
    value_fn: Callable[[Ams], StateType]


AMS_SENSORS: tuple[BambuLabAmsSensorEntityDescription, ...] = (
    BambuLabAmsSensorEntityDescription(
        key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        feature=AmsFeature.HUMIDITY,
        value_fn=lambda ams: ams.humidity,
    ),
    BambuLabAmsSensorEntityDescription(
        key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        feature=AmsFeature.TEMPERATURE,
        value_fn=lambda ams: ams.temperature,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BambuLabConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors of a Bambu Lab printer."""
    client = entry.runtime_data

    descriptions = list(SENSORS)
    if client.state.chamber_temperature is not None:
        descriptions.append(CHAMBER_TEMPERATURE_SENSOR)
    two_extruders = len(client.state.extruders) > 1
    if two_extruders:
        descriptions.extend(DUAL_NOZZLE_SENSORS)
    elif client.state.extruders:
        descriptions.extend(NOZZLE_SENSORS)

    printer_device_id = dr.async_get_device_id_by_identifier(
        hass, (DOMAIN, client.serial), config_entry_id=entry.entry_id
    )

    entities: list[SensorEntity] = [
        *(BambuLabSensor(client, description) for description in descriptions),
        BambuLabPrintFinishSensor(client),
    ]
    for position in client.state.extruders:
        prefix = f"{position}_" if two_extruders else ""
        entities += (
            BambuLabLoadedFilamentSensor(client, position, f"{prefix}loaded_filament"),
            BambuLabLoadedFilamentTypeSensor(
                client, position, f"{prefix}loaded_filament_type"
            ),
        )
    for ams in client.state.ams.values():
        features = client.ams_features(ams.id)
        entities += (
            BambuLabAmsSensor(client, printer_device_id, ams, description)
            for description in AMS_SENSORS
            if description.feature in features
        )
        if AmsFeature.DRYING in features:
            entities.append(
                BambuLabAmsDryingFinishSensor(client, printer_device_id, ams)
            )
        if ams.model is None:
            continue
        for tray_id in ams.trays:
            entities += (
                BambuLabAmsSlotSensor(client, printer_device_id, ams, tray_id),
                BambuLabAmsSlotRemainingSensor(client, printer_device_id, ams, tray_id),
            )
    entities += (
        BambuLabExternalSpoolSensor(client, printer_device_id, position)
        for position in client.state.external_spools
    )
    if rack := client.state.nozzle_rack:
        entities.append(BambuLabRackActiveSensor(client, printer_device_id))
        entities += (
            BambuLabRackSlotSensor(client, printer_device_id, number) for number in rack
        )
        if PrinterFeature.TOOL_CHANGER not in client.features:
            entities += (
                BambuLabHotendFilamentSensor(client, printer_device_id, number)
                for number in rack
            )
    async_add_entities(entities)


class BambuLabSensor(BambuLabEntity, SensorEntity):
    """A sensor of a Bambu Lab printer."""

    entity_description: BambuLabSensorEntityDescription

    def __init__(
        self, client: BambuLabClient, description: BambuLabSensorEntityDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(client)
        self.entity_description = description
        self._attr_unique_id = f"{client.serial}_{description.key}"

    @override
    @property
    def native_value(self) -> StateType:
        """Return the value of the sensor."""
        return self.entity_description.value_fn(self._client.state)


def _finish_filter() -> Callable[[int], datetime]:
    """Return a function that keeps the moment a print finishes steady.

    It remembers its last value, so every sensor needs its own.
    """
    return ignore_variance(
        lambda remaining_minutes: utcnow() + timedelta(minutes=remaining_minutes),
        PRINT_FINISH_VARIANCE,
    )


class BambuLabPrintFinishSensor(BambuLabEntity, SensorEntity):
    """The moment the print of a Bambu Lab printer finishes."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "print_finish"

    def __init__(self, client: BambuLabClient) -> None:
        """Initialize the sensor."""
        super().__init__(client)
        self._attr_unique_id = f"{client.serial}_print_finish"
        self._finish = _finish_filter()

    @override
    @property
    def native_value(self) -> datetime | None:
        """Return the moment the print finishes."""
        state = self._client.state
        if state.remaining_minutes is None or state.print_state not in (
            PRINT_IN_PROGRESS
        ):
            # The next print must not start from the estimate of this one.
            self._finish = _finish_filter()
            return None
        return self._finish(state.remaining_minutes)


class BambuLabLoadedFilamentSensor(BambuLabLoadedFilamentEntity, SensorEntity):
    """The filament that is loaded in an extruder."""

    _unrecorded_attributes = frozenset({"color"})

    @override
    @property
    def native_value(self) -> str | None:
        """Return the name of the filament, or that none is loaded."""
        if not self._loaded:
            return NO_FILAMENT_LOADED
        return None if (filament := self._filament) is None else filament.label

    @override
    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Return the color of the filament."""
        filament = self._filament
        return {"color": f"#{filament.color}" if filament and filament.color else None}


class BambuLabLoadedFilamentTypeSensor(BambuLabLoadedFilamentEntity, SensorEntity):
    """The type of the filament that is loaded in an extruder."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @override
    @property
    def native_value(self) -> str | None:
        """Return the type of the filament, like PLA, or that none is loaded."""
        if not self._loaded:
            return NO_FILAMENT_LOADED
        return None if (filament := self._filament) is None else filament.type


class BambuLabAmsSensor(BambuLabAmsEntity, SensorEntity):
    """A sensor of an AMS."""

    entity_description: BambuLabAmsSensorEntityDescription

    def __init__(
        self,
        client: BambuLabClient,
        printer_device_id: str,
        ams: Ams,
        description: BambuLabAmsSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(client, printer_device_id, ams)
        self.entity_description = description
        self._attr_unique_id = f"{self._ams_key}_{description.key}"

    @override
    @property
    def native_value(self) -> StateType:
        """Return the value of the sensor."""
        return self.entity_description.value_fn(self._ams)


class BambuLabAmsDryingFinishSensor(BambuLabAmsEntity, SensorEntity):
    """The moment an AMS finishes drying its filament."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "drying_finish"

    def __init__(
        self, client: BambuLabClient, printer_device_id: str, ams: Ams
    ) -> None:
        """Initialize the sensor."""
        super().__init__(client, printer_device_id, ams)
        self._attr_unique_id = f"{self._ams_key}_drying_finish"
        self._finish = _finish_filter()

    @override
    @property
    def native_value(self) -> datetime | None:
        """Return the moment the AMS finishes drying its filament."""
        if not (minutes := self._ams.drying_remaining_minutes):
            # The next drying must not start from the estimate of this one.
            self._finish = _finish_filter()
            return None
        return self._finish(minutes)


class BambuLabAmsSlotSensor(BambuLabAmsSlotEntity, SensorEntity):
    """The filament in a slot of an AMS."""

    _unrecorded_attributes = frozenset({"color"})

    def __init__(
        self, client: BambuLabClient, printer_device_id: str, ams: Ams, tray_id: int
    ) -> None:
        """Initialize the sensor."""
        super().__init__(client, printer_device_id, ams, tray_id, "slot")
        self._attr_unique_id = self._slot_key

    @override
    @property
    def native_value(self) -> str | None:
        """Return the name of the filament, or that the slot is empty."""
        return SLOT_EMPTY if (filament := self._filament) is None else filament.label

    @override
    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Return the color of the filament."""
        filament = self._filament
        return {"color": f"#{filament.color}" if filament and filament.color else None}


class BambuLabAmsSlotRemainingSensor(BambuLabAmsSlotEntity, SensorEntity):
    """What remains of the filament in a slot of an AMS."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, client: BambuLabClient, printer_device_id: str, ams: Ams, tray_id: int
    ) -> None:
        """Initialize the sensor."""
        super().__init__(client, printer_device_id, ams, tray_id, "slot_remaining")
        self._attr_unique_id = f"{self._slot_key}_remaining"

    @override
    @property
    def native_value(self) -> int | None:
        """Return what remains of the filament, as a percentage."""
        return None if (filament := self._filament) is None else filament.remaining


class BambuLabExternalSpoolSensor(BambuLabExternalSpoolEntity, SensorEntity):
    """The filament of an external spool."""

    _attr_name = None
    _attr_translation_key = "external_spool"
    _unrecorded_attributes = frozenset({"color"})

    def __init__(
        self,
        client: BambuLabClient,
        printer_device_id: str,
        position: ExtruderPosition,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(client, printer_device_id, position)
        self._attr_unique_id = self._spool_key

    @property
    def _filament(self) -> Filament | None:
        """Return the filament of the spool, or None if the printer knows of none."""
        return self._spool.filament

    @override
    @property
    def native_value(self) -> str | None:
        """Return the name of the filament, or that there is no spool."""
        if (filament := self._filament) is None:
            return EXTERNAL_SPOOL_EMPTY
        return filament.label

    @override
    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Return the color of the filament."""
        filament = self._filament
        return {"color": f"#{filament.color}" if filament and filament.color else None}


class BambuLabRackActiveSensor(BambuLabRackEntity, SensorEntity):
    """The hotend or the tool of the rack that is on the toolhead."""

    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(self, client: BambuLabClient, printer_device_id: str) -> None:
        """Initialize the sensor."""
        super().__init__(client, printer_device_id)
        self._attr_unique_id = f"{self._rack_key}_active"
        self._attr_options = [
            *(str(number) for number in client.state.nozzle_rack),
            RACK_NONE_MOUNTED,
        ]
        self._attr_translation_key = (
            "active_tool" if self._changes_tools else "mounted_hotend"
        )

    @override
    @property
    def native_value(self) -> str:
        """Return the number of the slot that the hotend or the tool belongs in."""
        return next(
            (
                str(number)
                for number, slot in self._client.state.nozzle_rack.items()
                if slot.state is RackSlotState.MOUNTED
            ),
            RACK_NONE_MOUNTED,
        )


class BambuLabRackSlotSensor(BambuLabRackSlotEntity, SensorEntity):
    """The hotend or the tool that belongs in a slot of the rack."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [
        *(model.value for model in NozzleModel),
        *(tool.value for tool in ToolType if tool is not ToolType.NOZZLE),
        RACK_SLOT_EMPTY,
    ]

    def __init__(
        self, client: BambuLabClient, printer_device_id: str, number: int
    ) -> None:
        """Initialize the sensor."""
        super().__init__(client, printer_device_id, number)
        self._attr_unique_id = f"{self._rack_key}_slot_{number}"
        self._attr_translation_key = "tool" if self._changes_tools else "hotend"
        self._attr_translation_placeholders = {"number": str(number)}

    @override
    @property
    def native_value(self) -> str | None:
        """Return the model of the nozzle, or which other tool the slot holds."""
        if (nozzle := self._slot.nozzle) is None:
            return RACK_SLOT_EMPTY
        return nozzle.model if nozzle.tool is ToolType.NOZZLE else nozzle.tool


class BambuLabHotendFilamentSensor(BambuLabRackSlotEntity, SensorEntity):
    """The filament that was last in the hotend of a slot of the rack."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "hotend_filament"
    _unrecorded_attributes = frozenset({"color"})

    def __init__(
        self, client: BambuLabClient, printer_device_id: str, number: int
    ) -> None:
        """Initialize the sensor."""
        super().__init__(client, printer_device_id, number)
        self._attr_unique_id = f"{self._rack_key}_slot_{number}_filament"
        self._attr_translation_placeholders = {"number": str(number)}

    @property
    def _filament(self) -> Filament | None:
        """Return the filament of the hotend, or None if it has none."""
        return None if (nozzle := self._slot.nozzle) is None else nozzle.filament

    @override
    @property
    def native_value(self) -> str | None:
        """Return the name of the filament, or that the hotend has none."""
        if (filament := self._filament) is None:
            return HOTEND_NO_FILAMENT
        return filament.label

    @override
    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Return the color of the filament."""
        filament = self._filament
        return {"color": f"#{filament.color}" if filament and filament.color else None}
