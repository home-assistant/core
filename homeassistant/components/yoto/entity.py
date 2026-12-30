"""Base entity for the Yoto integration."""

from collections.abc import Callable
from dataclasses import replace
import re
from typing import Any, override

from yoto_api import Alarm, YotoError, YotoPlayer

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import YotoConfigEntry, YotoDataUpdateCoordinator


class YotoEntity(CoordinatorEntity[YotoDataUpdateCoordinator]):
    """Base class for Yoto entities tied to a single player."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: YotoDataUpdateCoordinator,
        player: YotoPlayer,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._player_id = player.id
        device = player.device
        mac = player.info.mac
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, player.id)},
            connections={(CONNECTION_NETWORK_MAC, mac)} if mac else set(),
            manufacturer=MANUFACTURER,
            model=player.model,
            model_id=device.device_type,
            hw_version=device.generation,
            name=player.name,
            sw_version=player.info.firmware_version,
        )

    @property
    def player(self) -> YotoPlayer:
        """Return the live player record from the client."""
        return self.coordinator.data[self._player_id]

    @property
    @override
    def available(self) -> bool:
        """Return if the entity is available."""
        return super().available and self._player_id in self.coordinator.data


class YotoPlayerEntity(YotoEntity):
    """Base class for entities reflecting live player state over MQTT."""

    @property
    @override
    def available(self) -> bool:
        """Return if the entity is available."""
        return super().available and bool(self.player.is_online)


class YotoConfigEntity(YotoEntity):
    """Base class for entities that write player settings over REST."""

    async def _async_set_config(self, **fields: Any) -> None:
        """Write player config fields and refresh the local copy."""
        client = self.coordinator.client
        async with self.coordinator.config_locks[self._player_id]:
            try:
                await client.set_player_config(self._player_id, **fields)
                await client.update_player_info(self._player_id)
            except YotoError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="config_update_failed",
                ) from err
        self.coordinator.async_set_updated_data(client.players)


def _alarm_unique_id(player_id: str, index: int, key: str) -> str:
    """Return the unique ID of an alarm entity."""
    return f"{player_id}_alarm_{index}_{key}"


class YotoAlarmEntity(YotoEntity):
    """Base class for entities editing one alarm slot of a player.

    Yoto alarms have no stable ID, so entities are keyed by list position.
    """

    def __init__(
        self,
        coordinator: YotoDataUpdateCoordinator,
        player: YotoPlayer,
        index: int,
        key: str,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, player)
        self._index = index
        self._attr_unique_id = _alarm_unique_id(player.id, index, key)
        self._attr_translation_placeholders = {"number": str(index + 1)}

    @property
    def alarm(self) -> Alarm:
        """Return the alarm this entity represents."""
        return self.player.info.config.alarms[self._index]

    @property
    @override
    def available(self) -> bool:
        """Return if the entity is available."""
        return super().available and self._index < len(self.player.info.config.alarms)

    async def _async_update_alarm(self, **changes: Any) -> None:
        """Change fields of this alarm, keeping every other alarm intact."""
        client = self.coordinator.client
        async with self.coordinator.config_locks[self._player_id]:
            try:
                # The whole list is written back, so start from the latest copy
                # to avoid dropping alarms changed in the Yoto app since the last poll.
                await client.update_player_info(self._player_id)
            except YotoError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="config_update_failed",
                ) from err
            alarms = list(client.players[self._player_id].info.config.alarms)
            if self._index >= len(alarms):
                self.coordinator.async_set_updated_data(client.players)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="alarm_not_found",
                    translation_placeholders={"number": str(self._index + 1)},
                )
            alarms[self._index] = replace(alarms[self._index], **changes)
            try:
                await client.set_alarms(self._player_id, alarms)
                # Yoto sorts alarms by time, so read back the stored order.
                await client.update_player_info(self._player_id)
            except YotoError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="config_update_failed",
                ) from err
        self.coordinator.async_set_updated_data(client.players)


@callback
def async_setup_alarm_entities(
    hass: HomeAssistant,
    entry: YotoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    domain: str,
    key: str,
    entity_factory: Callable[
        [YotoDataUpdateCoordinator, YotoPlayer, int], YotoAlarmEntity
    ],
) -> None:
    """Keep one entity per alarm slot in sync with the players' alarm lists."""
    coordinator = entry.runtime_data
    entity_registry = er.async_get(hass)
    unique_id_pattern = re.compile(rf".+_alarm_\d+_{re.escape(key)}")
    known: set[str] = set()

    @callback
    def _sync_alarms() -> None:
        current = {
            _alarm_unique_id(player_id, index, key): (player_id, index)
            for player_id, player in coordinator.data.items()
            for index in range(len(player.info.config.alarms))
        }
        if new := current.keys() - known:
            async_add_entities(
                entity_factory(
                    coordinator,
                    coordinator.data[current[unique_id][0]],
                    current[unique_id][1],
                )
                for unique_id in sorted(new)
            )
        known.clear()
        known.update(current)
        # Also covers slots removed while Home Assistant was not running.
        for registry_entry in er.async_entries_for_config_entry(
            entity_registry, entry.entry_id
        ):
            if (
                registry_entry.domain == domain
                and registry_entry.unique_id not in current
                and unique_id_pattern.fullmatch(registry_entry.unique_id)
            ):
                entity_registry.async_remove(registry_entry.entity_id)

    entry.async_on_unload(coordinator.async_add_listener(_sync_alarms))
    _sync_alarms()
