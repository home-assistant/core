"""Music Assistant sensor platform."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import override

from music_assistant_client import MusicAssistantClient
from music_assistant_models.enums import EventType, SleepTimerMode
from music_assistant_models.event import MassEvent
from music_assistant_models.player import Player

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.dt import utc_from_timestamp

from . import MusicAssistantConfigEntry, PlatformHandlers
from .entity import MusicAssistantEntity

SLEEP_TIMER_OFF = "off"


@dataclass(frozen=True, kw_only=True)
class MusicAssistantSleepTimerSensorDescription(SensorEntityDescription):
    """Describes a sensor of the sleep timer of a player."""

    value_fn: Callable[[Player], datetime | str | None]


def _sleep_timer_mode(player: Player) -> str | None:
    """Return when the sleep timer of the player stops playback."""
    if (mode := player.sleep_timer_mode) is None:
        # servers before schema 105 only report when a duration timer ends
        if player.sleep_timer_expires_at is not None:
            return SleepTimerMode.DURATION
        return SLEEP_TIMER_OFF
    if mode is SleepTimerMode.UNKNOWN:
        # a mode of a newer server
        return None
    return mode


SENSOR_DESCRIPTIONS = (
    MusicAssistantSleepTimerSensorDescription(
        key="sleep_timer",
        translation_key="sleep_timer",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_registry_enabled_default=False,
        value_fn=lambda player: (
            utc_from_timestamp(player.sleep_timer_expires_at)
            if player.sleep_timer_expires_at is not None
            else None
        ),
    ),
    MusicAssistantSleepTimerSensorDescription(
        key="sleep_timer_mode",
        translation_key="sleep_timer_mode",
        device_class=SensorDeviceClass.ENUM,
        options=[
            SLEEP_TIMER_OFF,
            SleepTimerMode.DURATION,
            SleepTimerMode.END_OF_ITEM,
            SleepTimerMode.END_OF_CHAPTER,
        ],
        entity_registry_enabled_default=False,
        value_fn=_sleep_timer_mode,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MusicAssistantConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Music Assistant sensors from Config Entry."""
    mass = entry.runtime_data.mass

    def add_player(player_id: str) -> None:
        """Handle add player."""
        async_add_entities(
            MusicAssistantSleepTimerSensor(mass, player_id, description)
            for description in SENSOR_DESCRIPTIONS
        )

    entry.runtime_data.platform_handlers.setdefault(
        Platform.SENSOR, PlatformHandlers(add_player=add_player)
    )


class MusicAssistantSleepTimerSensor(MusicAssistantEntity, SensorEntity):
    """A sensor of the sleep timer of the player that owns the playback."""

    entity_description: MusicAssistantSleepTimerSensorDescription

    def __init__(
        self,
        mass: MusicAssistantClient,
        player_id: str,
        entity_description: MusicAssistantSleepTimerSensorDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = entity_description
        super().__init__(mass, player_id)

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks, also for the player it plays along with."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.mass.subscribe(
                self._on_sleep_timer_updated, EventType.PLAYER_SLEEP_TIMER_UPDATED
            )
        )

    async def _on_sleep_timer_updated(self, event: MassEvent) -> None:
        # the player can leave the client before its entity is removed
        if self.mass.players.get(self.player_id) is None:
            return
        # the server updates the player before it signals its sleep timer
        if event.object_id in (self.player_id, self._timer_player.player_id):
            await self.async_on_update()
            self.async_write_ha_state()

    @property
    def _timer_player(self) -> Player:
        # the server keeps the sleep timer on the player that owns the playback:
        # the sync leader, or the group that holds that leader or the player
        owner = self.player
        if owner.synced_to and (leader := self.mass.players.get(owner.synced_to)):
            owner = leader
        if (group_id := owner.active_group or self.player.active_group) and (
            group := self.mass.players.get(group_id)
        ):
            owner = group
        return owner

    @override
    async def async_on_update(self) -> None:
        """Handle player updates."""
        self._attr_native_value = self.entity_description.value_fn(self._timer_player)
