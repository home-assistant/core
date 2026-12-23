"""Number platform for Enphase Envoy solar energy monitor."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from operator import attrgetter
from typing import Any, override

from pyenphase import Envoy, EnvoyDryContactSettings
from pyenphase.const import SupportedFeatures
from pyenphase.models.generator import EnvoyGeneratorSchedule
from pyenphase.models.tariff import EnvoyStorageSettings

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import EnphaseConfigEntry, EnphaseUpdateCoordinator
from .entity import EnvoyBaseEntity, EnvoyGeneratorScheduleEntity, exception_handler

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class EnvoyRelayNumberEntityDescription(NumberEntityDescription):
    """Describes an Envoy Dry Contact Relay number entity."""

    value_fn: Callable[[EnvoyDryContactSettings], float]


@dataclass(frozen=True, kw_only=True)
class EnvoyStorageSettingsNumberEntityDescription(NumberEntityDescription):
    """Describes an Envoy storage mode number entity."""

    value_fn: Callable[[EnvoyStorageSettings], float]
    update_fn: Callable[[Envoy, float], Awaitable[dict[str, Any]]]


@dataclass(frozen=True, kw_only=True)
class EnvoyGeneratorScheduleNumberEntityDescription(NumberEntityDescription):
    """Describes a standby generator exercise schedule number entity."""

    value_fn: Callable[[EnvoyGeneratorSchedule], float]
    update_fn: Callable[[Envoy, int], Awaitable[dict[str, Any]]]


RELAY_ENTITIES = (
    EnvoyRelayNumberEntityDescription(
        key="soc_low",
        translation_key="cutoff_battery_level",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.CONFIG,
        value_fn=attrgetter("soc_low"),
    ),
    EnvoyRelayNumberEntityDescription(
        key="soc_high",
        translation_key="restore_battery_level",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.CONFIG,
        value_fn=attrgetter("soc_high"),
    ),
)

STORAGE_RESERVE_SOC_ENTITY = EnvoyStorageSettingsNumberEntityDescription(
    key="reserve_soc",
    translation_key="reserve_soc",
    native_unit_of_measurement=PERCENTAGE,
    value_fn=attrgetter("reserved_soc"),
    update_fn=lambda envoy, value: envoy.set_reserve_soc(int(value)),
)


# The value domains match the Enphase app. The firmware accepts and persists
# out-of-domain durations, but the Enlighten UI can not display them.
GENERATOR_SCHEDULE_ENTITIES = (
    EnvoyGeneratorScheduleNumberEntityDescription(
        key="generator_exercise_duration",
        translation_key="generator_exercise_duration",
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        native_min_value=10,
        native_max_value=60,
        native_step=10,
        entity_category=EntityCategory.CONFIG,
        value_fn=attrgetter("exercise_duration"),
        update_fn=lambda envoy, value: envoy.update_generator_schedule(
            {"exercise_duration": value}, refresh=True
        ),
    ),
    EnvoyGeneratorScheduleNumberEntityDescription(
        key="generator_exercise_interval",
        translation_key="generator_exercise_interval",
        native_unit_of_measurement=UnitOfTime.WEEKS,
        native_min_value=1,
        native_max_value=4,
        native_step=1,
        entity_category=EntityCategory.CONFIG,
        value_fn=attrgetter("exercise_freq_in_weeks"),
        update_fn=lambda envoy, value: envoy.update_generator_schedule(
            {"exercise_freq_in_weeks": value}, refresh=True
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EnphaseConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Enphase Envoy number platform."""
    coordinator = config_entry.runtime_data
    envoy_data = coordinator.envoy.data
    assert envoy_data is not None
    entities: list[NumberEntity] = []
    if envoy_data.dry_contact_settings:
        entities.extend(
            EnvoyRelayNumberEntity(coordinator, entity, relay)
            for entity in RELAY_ENTITIES
            for relay in envoy_data.dry_contact_settings
        )
    if (
        envoy_data.tariff
        and envoy_data.tariff.storage_settings
        and coordinator.envoy.supported_features & SupportedFeatures.ENCHARGE
    ):
        entities.append(
            EnvoyStorageSettingsNumberEntity(coordinator, STORAGE_RESERVE_SOC_ENTITY)
        )
    if envoy_data.generator_schedule:
        entities.extend(
            EnvoyGeneratorScheduleNumberEntity(coordinator, description)
            for description in GENERATOR_SCHEDULE_ENTITIES
        )

    async_add_entities(entities)


class EnvoyRelayNumberEntity(EnvoyBaseEntity, NumberEntity):
    """Representation of an Enphase Enpower number entity."""

    entity_description: EnvoyRelayNumberEntityDescription

    def __init__(
        self,
        coordinator: EnphaseUpdateCoordinator,
        description: EnvoyRelayNumberEntityDescription,
        relay_id: str,
    ) -> None:
        """Initialize the Enphase relay number entity."""
        super().__init__(coordinator, description)
        self.envoy = coordinator.envoy
        enpower = self.data.enpower
        assert enpower is not None
        serial_number = enpower.serial_number
        self._relay_id = relay_id
        self._attr_unique_id = f"{serial_number}_relay_{relay_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, relay_id)},
            manufacturer="Enphase",
            model="Dry contact relay",
            name=self.data.dry_contact_settings[relay_id].load_name,
            sw_version=str(enpower.firmware_version),
            via_device_id=dr.async_get_device_id_by_identifier(
                coordinator.hass,
                (DOMAIN, serial_number),
                config_entry_id=coordinator.config_entry.entry_id,
            ),
        )

    @property
    @override
    def native_value(self) -> float:
        """Return the state of the relay entity."""
        return self.entity_description.value_fn(
            self.data.dry_contact_settings[self._relay_id]
        )

    @exception_handler
    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the relay."""
        await self.envoy.update_dry_contact(
            {"id": self._relay_id, self.entity_description.key: int(value)}
        )
        await self.coordinator.async_request_refresh()


class EnvoyStorageSettingsNumberEntity(EnvoyBaseEntity, NumberEntity):
    """Representation of an Enphase storage settings number entity."""

    entity_description: EnvoyStorageSettingsNumberEntityDescription

    def __init__(
        self,
        coordinator: EnphaseUpdateCoordinator,
        description: EnvoyStorageSettingsNumberEntityDescription,
    ) -> None:
        """Initialize the Enphase relay number entity."""
        super().__init__(coordinator, description)
        self.envoy = coordinator.envoy
        assert self.data is not None
        if enpower := self.data.enpower:
            self._serial_number = enpower.serial_number
            self._attr_unique_id = f"{self._serial_number}_{description.key}"
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, self._serial_number)},
                manufacturer="Enphase",
                model="Enpower",
                name=f"Enpower {self._serial_number}",
                sw_version=str(enpower.firmware_version),
                via_device_id=dr.async_get_device_id_by_identifier(
                    coordinator.hass,
                    (DOMAIN, self.envoy_serial_num),
                    config_entry_id=coordinator.config_entry.entry_id,
                ),
                serial_number=self._serial_number,
            )
        else:
            # If no enpower device assign numbers to Envoy itself
            self._attr_unique_id = f"{self.envoy_serial_num}_{description.key}"
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, self.envoy_serial_num)},
                manufacturer="Enphase",
                model=coordinator.envoy.envoy_model,
                name=coordinator.name,
                sw_version=str(coordinator.envoy.firmware),
                hw_version=coordinator.envoy.part_number,
                serial_number=self.envoy_serial_num,
            )

    @property
    @override
    def native_value(self) -> float:
        """Return the state of the storage setting entity."""
        assert self.data.tariff is not None
        assert self.data.tariff.storage_settings is not None
        return self.entity_description.value_fn(self.data.tariff.storage_settings)

    @exception_handler
    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the storage setting."""
        await self.entity_description.update_fn(self.envoy, value)
        await self.coordinator.async_request_refresh()


class EnvoyGeneratorScheduleNumberEntity(EnvoyGeneratorScheduleEntity, NumberEntity):
    """Representation of a standby generator exercise schedule number entity."""

    entity_description: EnvoyGeneratorScheduleNumberEntityDescription

    def __init__(
        self,
        coordinator: EnphaseUpdateCoordinator,
        description: EnvoyGeneratorScheduleNumberEntityDescription,
    ) -> None:
        """Initialize the generator exercise schedule number entity."""
        super().__init__(coordinator, description)
        self.envoy = coordinator.envoy

    @property
    @override
    def native_value(self) -> float | None:
        """Return the state of the exercise schedule entity."""
        assert self.data.generator_schedule is not None
        return self.entity_description.value_fn(self.data.generator_schedule)

    @exception_handler
    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the schedule setting, keeping the rest of the schedule."""
        minimum = 0 if (_m := self.entity_description.native_min_value) is None else _m
        step = 1 if (_s := self.entity_description.native_step) is None else _s
        # normalize to stepsize from minimum value
        target = int(step * round((value - minimum) / step) + minimum)
        if abs(value - target) > 0.1:
            # if new value is outside tolerance to a multiple
            # of step size from minimum raise validation error
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_step_size",
                translation_placeholders={
                    "number": self.entity_id,
                    "minimum": f"{minimum}",
                    "value": f"{value}",
                    "step_size": f"{step}",
                },
            )
        async with self.coordinator.generator_schedule_semaphore:
            # serialize between time, number and select platforms
            await self.entity_description.update_fn(self.envoy, target)
            await self.coordinator.async_request_refresh()
