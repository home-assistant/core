"""Sensor platform for Nintendo parental controls."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import override

from pynintendoparental.device import Device
from pynintendoparental.player import Player

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import NintendoParentalControlsConfigEntry, NintendoUpdateCoordinator
from .entity import NintendoDevice

# Coordinator is used to centralize the data updates
PARALLEL_UPDATES = 0


class NintendoParentalControlsSensor(StrEnum):
    """Store keys for Nintendo parental controls sensors."""

    PLAYING_TIME = "playing_time"
    PLAYER_PLAYING_TIME = "player_playing_time"
    TIME_REMAINING = "time_remaining"
    TIME_EXTENDED = "time_extended"
    LAST_SYNC = "last_sync"


@dataclass(kw_only=True, frozen=True)
class NintendoParentalControlsDeviceSensorEntityDescription(SensorEntityDescription):
    """Description for Nintendo parental controls device sensor entities."""

    value_fn: Callable[[Device], datetime | int | float | None]
    available_fn: Callable[[Device], bool] = lambda device: True


@dataclass(kw_only=True, frozen=True)
class NintendoParentalControlsPlayerSensorEntityDescription(SensorEntityDescription):
    """Description for Nintendo parental controls player sensor entities."""

    value_fn: Callable[[Player], int | float | None]


DEVICE_SENSOR_DESCRIPTIONS: tuple[
    NintendoParentalControlsDeviceSensorEntityDescription, ...
] = (
    NintendoParentalControlsDeviceSensorEntityDescription(
        key=NintendoParentalControlsSensor.PLAYING_TIME,
        translation_key=NintendoParentalControlsSensor.PLAYING_TIME,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda device: device.today_playing_time,
    ),
    NintendoParentalControlsDeviceSensorEntityDescription(
        key=NintendoParentalControlsSensor.TIME_REMAINING,
        translation_key=NintendoParentalControlsSensor.TIME_REMAINING,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda device: device.today_time_remaining,
    ),
    NintendoParentalControlsDeviceSensorEntityDescription(
        key=NintendoParentalControlsSensor.TIME_EXTENDED,
        translation_key=NintendoParentalControlsSensor.TIME_EXTENDED,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda device: device.extra_playing_time,
        available_fn=lambda device: device.extra_playing_time is not None,
    ),
    NintendoParentalControlsDeviceSensorEntityDescription(
        key=NintendoParentalControlsSensor.LAST_SYNC,
        translation_key=NintendoParentalControlsSensor.LAST_SYNC,
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: (
            dt_util.utc_from_timestamp(device.last_sync)
            if device.last_sync is not None
            else None
        ),
    ),
)

PLAYER_SENSOR_DESCRIPTIONS: tuple[
    NintendoParentalControlsPlayerSensorEntityDescription, ...
] = (
    NintendoParentalControlsPlayerSensorEntityDescription(
        key=NintendoParentalControlsSensor.PLAYER_PLAYING_TIME,
        translation_key=NintendoParentalControlsSensor.PLAYER_PLAYING_TIME,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda player: player.playing_time,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NintendoParentalControlsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensor platform."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()
    known_players: set[tuple[str, str]] = set()

    @callback
    def _check_devices_and_players() -> None:
        """Add sensors for devices and players not seen before.

        A console whose first update failed has no players yet, so its player
        sensors are added once an update succeeds.
        """
        entities: list[NintendoDevice] = []
        for device in coordinator.api.devices.values():
            if device.device_id not in known_devices:
                known_devices.add(device.device_id)
                entities.extend(
                    NintendoParentalControlsDeviceSensorEntity(
                        coordinator, device, sensor
                    )
                    for sensor in DEVICE_SENSOR_DESCRIPTIONS
                )
            for player in device.players:
                if (device.device_id, player.player_id) in known_players:
                    continue
                known_players.add((device.device_id, player.player_id))
                entities.extend(
                    NintendoParentalControlsPlayerSensorEntity(
                        coordinator, device, player, sensor
                    )
                    for sensor in PLAYER_SENSOR_DESCRIPTIONS
                )
        if entities:
            async_add_entities(entities)

    _check_devices_and_players()
    entry.async_on_unload(coordinator.async_add_listener(_check_devices_and_players))


class NintendoParentalControlsDeviceSensorEntity(NintendoDevice, SensorEntity):
    """Represent a single sensor."""

    entity_description: NintendoParentalControlsDeviceSensorEntityDescription

    def __init__(
        self,
        coordinator: NintendoUpdateCoordinator,
        device: Device,
        description: NintendoParentalControlsDeviceSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator=coordinator, device=device, key=description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> datetime | int | float | None:
        """Return the native value."""
        return self.entity_description.value_fn(self._device)

    @property
    @override
    def available(self) -> bool:
        """Return if the sensor is available."""
        return super().available and self.entity_description.available_fn(self._device)


class NintendoParentalControlsPlayerSensorEntity(NintendoDevice, SensorEntity):
    """Represent a single player sensor."""

    entity_description: NintendoParentalControlsPlayerSensorEntityDescription

    def __init__(
        self,
        coordinator: NintendoUpdateCoordinator,
        device: Device,
        player: Player,
        description: NintendoParentalControlsPlayerSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator=coordinator, device=device, key=description.key)
        self.entity_description = description
        self.player_id = player.player_id
        nickname = player.nickname or ""
        self._attr_translation_placeholders = {"nickname": nickname}
        self._attr_unique_id = (
            f"{device.device_id}_{player.player_id}_{description.key}"
        )

    @property
    @override
    def entity_picture(self) -> str | None:
        """Return the entity picture."""
        if self.player_id not in self._device.players:
            return None
        return self._device.get_player(self.player_id).player_image

    @property
    @override
    def native_value(self) -> int | float | None:
        """Return the native value."""
        if self.player_id not in self._device.players:
            return None
        return self.entity_description.value_fn(self._device.get_player(self.player_id))
