"""Sensor platform for the Repetier-Server integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import override

from aiorepetier import HeaterState, PrinterData, PrinterState

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfLength,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util
from homeassistant.util.variance import ignore_variance

from .coordinator import RepetierConfigEntry, RepetierDataUpdateCoordinator
from .entity import RepetierEntity

PARALLEL_UPDATES = 0


def _job_start_timestamp(printer: PrinterData) -> datetime | None:
    """Return the job start timestamp in UTC derived from elapsed print time."""
    if printer.job is None or printer.printed_time_comp is None:
        return None
    return dt_util.utcnow() - timedelta(seconds=printer.printed_time_comp)


def _job_end_timestamp(printer: PrinterData) -> datetime | None:
    """Return the estimated job end timestamp in UTC from remaining print time."""
    if (
        printer.job is None
        or printer.print_time is None
        or printer.printed_time_comp is None
    ):
        return None
    remaining = max(0.0, printer.print_time - printer.printed_time_comp)
    return dt_util.utcnow() + timedelta(seconds=remaining)


@dataclass(frozen=True, kw_only=True)
class RepetierSensorEntityDescription(SensorEntityDescription):
    """Describes a Repetier-Server printer sensor entity."""

    value_fn: Callable[[PrinterData], datetime | StateType]
    available_fn: Callable[[PrinterData], bool] = lambda _: True
    ignored_variance: timedelta | None = None


@dataclass(frozen=True, kw_only=True)
class RepetierHeaterSensorEntityDescription(SensorEntityDescription):
    """Describes a Repetier-Server heater sensor entity."""

    heaters_fn: Callable[[PrinterData], tuple[HeaterState, ...]]
    value_fn: Callable[[HeaterState], StateType]


PRINTER_SENSORS: tuple[RepetierSensorEntityDescription, ...] = (
    RepetierSensorEntityDescription(
        key="printer_state",
        translation_key="printer_state",
        device_class=SensorDeviceClass.ENUM,
        options=[state.value for state in PrinterState],
        value_fn=lambda printer: printer.state,
    ),
    RepetierSensorEntityDescription(
        key="job_progress",
        translation_key="job_progress",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        available_fn=lambda printer: printer.online,
        value_fn=lambda printer: printer.done if printer.job is not None else None,
    ),
    RepetierSensorEntityDescription(
        key="job_name",
        translation_key="job_name",
        available_fn=lambda printer: printer.online,
        value_fn=lambda printer: printer.job,
    ),
    RepetierSensorEntityDescription(
        key="job_start",
        translation_key="job_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        ignored_variance=timedelta(minutes=2),
        available_fn=lambda printer: printer.online,
        value_fn=_job_start_timestamp,
    ),
    RepetierSensorEntityDescription(
        key="job_end",
        translation_key="job_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        ignored_variance=timedelta(minutes=2),
        available_fn=lambda printer: printer.online,
        value_fn=_job_end_timestamp,
    ),
    RepetierSensorEntityDescription(
        key="current_layer",
        translation_key="current_layer",
        available_fn=lambda printer: printer.online,
        value_fn=lambda printer: printer.layer if printer.job is not None else None,
    ),
    RepetierSensorEntityDescription(
        key="total_layers",
        translation_key="total_layers",
        available_fn=lambda printer: printer.online,
        value_fn=lambda printer: (
            printer.total_layers if printer.job is not None else None
        ),
    ),
    RepetierSensorEntityDescription(
        key="lines_sent",
        translation_key="lines_sent",
        entity_registry_enabled_default=False,
        available_fn=lambda printer: printer.online,
        value_fn=lambda printer: (
            printer.lines_sent if printer.job is not None else None
        ),
    ),
    RepetierSensorEntityDescription(
        key="total_lines",
        translation_key="total_lines",
        entity_registry_enabled_default=False,
        available_fn=lambda printer: printer.online,
        value_fn=lambda printer: (
            printer.total_lines if printer.job is not None else None
        ),
    ),
    RepetierSensorEntityDescription(
        key="x_position",
        translation_key="x_position",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.MILLIMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        available_fn=lambda printer: printer.online,
        value_fn=lambda printer: printer.x,
    ),
    RepetierSensorEntityDescription(
        key="y_position",
        translation_key="y_position",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.MILLIMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        available_fn=lambda printer: printer.online,
        value_fn=lambda printer: printer.y,
    ),
    RepetierSensorEntityDescription(
        key="z_position",
        translation_key="z_position",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.MILLIMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        available_fn=lambda printer: printer.online,
        value_fn=lambda printer: printer.z,
    ),
    RepetierSensorEntityDescription(
        key="active_extruder",
        translation_key="active_extruder",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        available_fn=lambda printer: printer.online,
        value_fn=lambda printer: printer.active_extruder,
    ),
)

HEATER_SENSORS: tuple[RepetierHeaterSensorEntityDescription, ...] = (
    RepetierHeaterSensorEntityDescription(
        key="extruder_temperature",
        translation_key="extruder_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        heaters_fn=lambda printer: printer.extruders,
        value_fn=lambda heater: heater.temp_read,
    ),
    RepetierHeaterSensorEntityDescription(
        key="extruder_output",
        translation_key="extruder_output",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        heaters_fn=lambda printer: printer.extruders,
        value_fn=lambda heater: heater.output,
    ),
    RepetierHeaterSensorEntityDescription(
        key="bed_temperature",
        translation_key="bed_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        heaters_fn=lambda printer: printer.heated_beds,
        value_fn=lambda heater: heater.temp_read,
    ),
    RepetierHeaterSensorEntityDescription(
        key="bed_output",
        translation_key="bed_output",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        heaters_fn=lambda printer: printer.heated_beds,
        value_fn=lambda heater: heater.output,
    ),
    RepetierHeaterSensorEntityDescription(
        key="chamber_temperature",
        translation_key="chamber_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        heaters_fn=lambda printer: printer.heated_chambers,
        value_fn=lambda heater: heater.temp_read,
    ),
    RepetierHeaterSensorEntityDescription(
        key="chamber_output",
        translation_key="chamber_output",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        heaters_fn=lambda printer: printer.heated_chambers,
        value_fn=lambda heater: heater.output,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RepetierConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Repetier-Server sensors from a config entry."""
    coordinator = entry.runtime_data
    known_printers: set[str] = set()
    known_heaters: set[tuple[str, str, int]] = set()

    @callback
    def _async_add_new_entities() -> None:
        if not coordinator.last_update_success:
            return
        active_printers = set(coordinator.data.printers)
        known_printers.intersection_update(active_printers)
        known_heaters.intersection_update(
            {key for key in known_heaters if key[0] in active_printers}
        )
        new_entities: list[SensorEntity] = []
        for slug, printer in coordinator.data.printers.items():
            if slug not in known_printers:
                known_printers.add(slug)
                new_entities.extend(
                    RepetierSensor(coordinator, slug, description)
                    for description in PRINTER_SENSORS
                )

            for description in HEATER_SENSORS:
                heaters = description.heaters_fn(printer)
                for index in range(len(heaters)):
                    heater_key = (slug, description.key, index)
                    if heater_key not in known_heaters:
                        known_heaters.add(heater_key)
                        new_entities.append(
                            RepetierHeaterSensor(coordinator, slug, description, index)
                        )

        if new_entities:
            async_add_entities(new_entities)

    _async_add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_entities))


class RepetierSensor(RepetierEntity, SensorEntity):
    """Represents a Repetier-Server printer sensor."""

    entity_description: RepetierSensorEntityDescription

    def __init__(
        self,
        coordinator: RepetierDataUpdateCoordinator,
        printer_slug: str,
        description: RepetierSensorEntityDescription,
    ) -> None:
        """Initialize the Repetier printer sensor."""
        super().__init__(coordinator, printer_slug)
        self.entity_description = description
        server_uuid = coordinator.data.server.server_uuid
        self._attr_unique_id = f"{server_uuid}_{printer_slug}_{description.key}"
        self._last_job_key: tuple[str | None, int | None] | None = None
        self._ignore_variance: Callable[[datetime], datetime] | None = None
        self._sync_ignore_variance()

    def _sync_ignore_variance(self) -> None:
        """Reset timestamp variance filtering when the active job changes."""
        if (ignored_variance := self.entity_description.ignored_variance) is None:
            return
        job_key = (
            (self.printer.job, self.printer.job_id)
            if self.available and self.printer.job is not None
            else None
        )
        if job_key != self._last_job_key or self._ignore_variance is None:
            self._last_job_key = job_key
            self._ignore_variance = ignore_variance(
                lambda value: value, ignored_variance
            )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._sync_ignore_variance()
        super()._handle_coordinator_update()

    @property
    @override
    def available(self) -> bool:
        """Return True if the sensor has valid data for this printer."""
        return super().available and self.entity_description.available_fn(self.printer)

    @property
    @override
    def native_value(self) -> datetime | StateType:
        """Return the sensor value."""
        value = self.entity_description.value_fn(self.printer)
        if self._ignore_variance is not None and isinstance(value, datetime):
            return self._ignore_variance(value)
        return value


class RepetierHeaterSensor(RepetierEntity, SensorEntity):
    """Represents a Repetier-Server extruder, heated bed, or chamber sensor."""

    entity_description: RepetierHeaterSensorEntityDescription

    def __init__(
        self,
        coordinator: RepetierDataUpdateCoordinator,
        printer_slug: str,
        description: RepetierHeaterSensorEntityDescription,
        heater_index: int,
    ) -> None:
        """Initialize the Repetier heater sensor."""
        super().__init__(coordinator, printer_slug)
        self.entity_description = description
        self._heater_index = heater_index
        server_uuid = coordinator.data.server.server_uuid
        self._attr_unique_id = (
            f"{server_uuid}_{printer_slug}_{description.key}_{heater_index}"
        )
        self._attr_translation_placeholders = {"index": str(heater_index + 1)}

    @property
    @override
    def available(self) -> bool:
        """Return True if the printer is online and reports this heater."""
        return (
            super().available
            and self.printer.online
            and self._heater_index
            < len(self.entity_description.heaters_fn(self.printer))
        )

    @property
    @override
    def native_value(self) -> StateType:
        """Return the heater sensor value."""
        heater = self.entity_description.heaters_fn(self.printer)[self._heater_index]
        return self.entity_description.value_fn(heater)
