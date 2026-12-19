"""Base entity for the Yoto integration."""

from dataclasses import replace
from datetime import time
from typing import Any, ClassVar, override

from yoto_api import Alarm, AuthenticationError, YotoError, YotoPlayer

from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import YotoConfigEntry, YotoDataUpdateCoordinator


def _alarm_unique_id(player_id: str, index: int, suffix: str) -> str:
    """Build the unique_id for a 0-based alarm index."""
    return f"{player_id}_alarm_{index + 1}{suffix}"


def _parse_alarm_unique_id(unique_id: str, suffix: str) -> tuple[str, int] | None:
    """Extract (player_id, 0-based index) from an alarm unique_id, or None."""
    if suffix and not unique_id.endswith(suffix):
        return None
    base_id = unique_id.removesuffix(suffix)
    if "_alarm_" not in base_id:
        return None
    player_id, index_str = base_id.rsplit("_alarm_", 1)
    if not player_id or not index_str.isascii() or not index_str.isdigit():
        return None
    index = int(index_str) - 1
    return (player_id, index) if index >= 0 else None


def _alarm_fingerprint(
    alarm: Alarm,
) -> tuple[str, str, int, time | None, bool | None]:
    """Return a stateless fingerprint for detecting shifted alarm deletions."""
    return (
        alarm.days_enabled or "",
        alarm.sound_id or "",
        alarm.volume if alarm.volume is not None else -1,
        alarm.time,
        alarm.enabled,
    )


def _ordered_alarm_indices(alarms: list[Alarm]) -> list[int]:
    """Return raw indices into `alarms` ordered by time-independent fields."""
    return sorted(
        range(len(alarms)),
        key=lambda idx: (
            alarms[idx].days_enabled or "",
            alarms[idx].sound_id or "",
            alarms[idx].volume if alarms[idx].volume is not None else -1,
        ),
    )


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
        async with self.coordinator.config_lock(self._player_id):
            client = self.coordinator.client
            try:
                await client.set_player_config(self._player_id, **fields)
                await client.update_player_info(self._player_id)
            except YotoError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="config_update_failed",
                ) from err
            self.coordinator.async_update_listeners()


class YotoAlarmEntity(YotoEntity):
    """Base class for entities tied to an indexed Yoto player alarm."""

    _attr_entity_category = EntityCategory.CONFIG
    unique_id_suffix: ClassVar[str] = ""

    def __init__(
        self,
        coordinator: YotoDataUpdateCoordinator,
        player: YotoPlayer,
        index: int,
    ) -> None:
        """Initialize the alarm entity."""
        super().__init__(coordinator, player)
        self._index = index
        self._attr_unique_id = _alarm_unique_id(player.id, index, self.unique_id_suffix)
        self._attr_translation_placeholders = {"index": str(index + 1)}

    @property
    def raw_alarm_index(self) -> int | None:
        """Return the live index in player.info.config.alarms for this slot."""
        if (player := self.coordinator.data.get(self._player_id)) is None:
            return None
        indices = _ordered_alarm_indices(player.info.config.alarms)
        return indices[self._index] if self._index < len(indices) else None

    @property
    def alarm(self) -> Alarm | None:
        """Return the live alarm record from the player config, if present."""
        if (raw_index := self.raw_alarm_index) is None:
            return None
        return self.coordinator.data[self._player_id].info.config.alarms[raw_index]

    @property
    @override
    def available(self) -> bool:
        """Return if the entity is available."""
        return (
            super().available
            and (alarm := self.alarm) is not None
            and alarm.time is not None
        )

    async def _async_update_alarm(self, **changes: Any) -> None:
        """Refresh alarms, apply changes to this slot, and write them back."""
        async with self.coordinator.config_lock(self._player_id):
            if (before_alarm := self.alarm) is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="alarm_not_found",
                )
            before_count = len(
                self.coordinator.data[self._player_id].info.config.alarms
            )

            client = self.coordinator.client
            try:
                await client.update_player_info(self._player_id)
            except AuthenticationError as err:
                self.coordinator.config_entry.async_start_reauth(self.hass)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="authentication_failed",
                ) from err
            except YotoError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="config_update_failed",
                ) from err

            try:
                player = self.coordinator.data.get(self._player_id)
                raw_index = self.raw_alarm_index
                after_alarms = player.info.config.alarms if player is not None else []
                if raw_index is None or (
                    len(after_alarms) != before_count
                    and _alarm_fingerprint(after_alarms[raw_index])
                    != _alarm_fingerprint(before_alarm)
                ):
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="alarm_not_found",
                    )

                alarms = list(after_alarms)
                alarms[raw_index] = replace(alarms[raw_index], **changes)
                if any(alarm.time is None for alarm in alarms):
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="alarm_invalid_time",
                    )

                try:
                    await client.set_alarms(self._player_id, alarms)
                except AuthenticationError as err:
                    self.coordinator.config_entry.async_start_reauth(self.hass)
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="authentication_failed",
                    ) from err
                except YotoError as err:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="config_update_failed",
                    ) from err
            finally:
                self.coordinator.async_update_listeners()


def setup_alarm_entities(
    hass: HomeAssistant,
    entry: YotoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    platform_domain: str,
    entity_cls: type[YotoAlarmEntity],
) -> None:
    """Register dynamic addition and stale registry cleanup for alarm entities."""
    coordinator = entry.runtime_data
    unique_id_suffix = entity_cls.unique_id_suffix
    known_alarms: set[tuple[str, int]] = set()
    reconciled_players: set[str] = set()

    @callback
    def _sync_alarms() -> None:
        nonlocal known_alarms
        reconciled_players.intersection_update(coordinator.data)
        desired_alarms = {
            (player_id, idx)
            for player_id, player in coordinator.data.items()
            for idx in range(len(player.info.config.alarms))
        }

        newly_refreshed = {
            player_id
            for player_id, player in coordinator.data.items()
            if player.info_refreshed_at is not None
        } - reconciled_players
        if newly_refreshed:
            entity_registry = er.async_get(hass)
            for reg_entry in er.async_entries_for_config_entry(
                entity_registry, entry.entry_id
            ):
                if reg_entry.domain != platform_domain:
                    continue
                parsed = _parse_alarm_unique_id(reg_entry.unique_id, unique_id_suffix)
                if (
                    parsed is not None
                    and parsed[0] in newly_refreshed
                    and parsed not in desired_alarms
                ):
                    entity_registry.async_remove(reg_entry.entity_id)
            reconciled_players.update(newly_refreshed)

        if removed_alarms := known_alarms - desired_alarms:
            entity_registry = er.async_get(hass)
            for player_id, idx in removed_alarms:
                if entity_id := entity_registry.async_get_entity_id(
                    platform_domain,
                    DOMAIN,
                    _alarm_unique_id(player_id, idx, unique_id_suffix),
                ):
                    entity_registry.async_remove(entity_id)

        if new_alarms := sorted(desired_alarms - known_alarms):
            async_add_entities(
                entity_cls(coordinator, coordinator.data[player_id], idx)
                for player_id, idx in new_alarms
            )

        known_alarms = desired_alarms

    entry.async_on_unload(coordinator.async_add_listener(_sync_alarms))
    _sync_alarms()
