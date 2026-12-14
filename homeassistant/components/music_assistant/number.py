"""Music Assistant Number platform."""

from typing import TYPE_CHECKING, Final, override

from music_assistant_client.client import MusicAssistantClient
from music_assistant_models.enums import EventType, MediaType
from music_assistant_models.event import MassEvent
from music_assistant_models.player import PlayerOption, PlayerOptionType
from music_assistant_models.player_queue import PlayerQueue

from homeassistant.components.number import NumberEntity, NumberEntityDescription
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MusicAssistantConfigEntry, PlatformHandlers
from .const import PLAYER_SETTINGS_SCHEMA_VERSION
from .entity import MusicAssistantEntity, MusicAssistantPlayerOptionEntity
from .helpers import catch_musicassistant_error

PLAYER_OPTIONS_NUMBER: Final[dict[str, bool]] = {
    # translation_key: enabled_by_default
    "audio_delay": False,
    "balance": False,
    "bass": True,
    "dialogue_level": False,
    "dialogue_lift": False,
    "dts_dialogue_control": False,
    "equalizer_high": False,
    "equalizer_low": False,
    "equalizer_mid": False,
    "music_surround_level": False,
    "sub_crossover": False,
    "subwoofer_volume": True,
    "surround_level": False,
    "treble": True,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MusicAssistantConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Music Assistant Number Entities (Player Options) from Config Entry."""
    mass = entry.runtime_data.mass
    # player_id -> keys of the player options that got an entity
    added_option_keys_by_player: dict[str, set[str]] = {}

    def add_player(player_id: str) -> None:
        """Handle add player."""
        if mass.players.get(player_id) is None:
            return
        if TYPE_CHECKING:
            assert mass.server_info is not None
        # the client refuses the command on older servers
        # the queue itself may still be missing, the server adds it after the player
        if mass.server_info.schema_version >= PLAYER_SETTINGS_SCHEMA_VERSION:
            async_add_entities([MusicAssistantQueuePlaybackSpeed(mass, player_id)])
        add_player_options(player_id)

    def add_player_options(player_id: str) -> None:
        """Add entities for the player options that do not have one yet."""
        player = mass.players.get(player_id)
        if player is None:
            return
        entities: list[MusicAssistantPlayerConfigNumber] = []
        added_option_keys = added_option_keys_by_player.setdefault(player_id, set())
        for player_option in player.options:
            if (
                not player_option.read_only
                and player_option.type
                in (
                    PlayerOptionType.INTEGER,
                    PlayerOptionType.FLOAT,
                )
                and not player_option.options  # these we map to select
            ):
                # we ignore entities with unknown translation keys.
                if (
                    player_option.translation_key not in PLAYER_OPTIONS_NUMBER
                    or player_option.key in added_option_keys
                ):
                    continue
                added_option_keys.add(player_option.key)

                entities.append(
                    MusicAssistantPlayerConfigNumber(
                        mass,
                        player_id,
                        player_option=player_option,
                        entity_description=NumberEntityDescription(
                            key=player_option.key,
                            translation_key=player_option.translation_key,
                            entity_registry_enabled_default=PLAYER_OPTIONS_NUMBER[
                                player_option.translation_key
                            ],
                        ),
                    )
                )
        async_add_entities(entities)

    def remove_player(player_id: str) -> None:
        """Forget the option keys of a removed player."""
        added_option_keys_by_player.pop(player_id, None)

    entry.runtime_data.platform_handlers.setdefault(
        Platform.NUMBER,
        PlatformHandlers(
            add_player=add_player,
            remove_player=remove_player,
            update_player_options=add_player_options,
        ),
    )


class MusicAssistantPlayerConfigNumber(MusicAssistantPlayerOptionEntity, NumberEntity):
    """Representation of a Number entity to control player settings."""

    def __init__(
        self,
        mass: MusicAssistantClient,
        player_id: str,
        player_option: PlayerOption,
        entity_description: NumberEntityDescription,
    ) -> None:
        """Initialize MusicAssistantPlayerConfigNumber."""
        super().__init__(mass, player_id, player_option)

        self.entity_description = entity_description

    @catch_musicassistant_error
    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set a new value."""
        _value = round(value) if self.mass_type == PlayerOptionType.INTEGER else value
        await self.mass.players.set_option(
            self.player_id,
            self.mass_option_key,
            _value,
        )

    @override
    def on_player_option_update(self, player_option: PlayerOption) -> None:
        """Update on player option update."""
        if player_option.min_value is not None:
            self._attr_native_min_value = player_option.min_value
        if player_option.max_value is not None:
            self._attr_native_max_value = player_option.max_value
        if player_option.step is not None:
            self._attr_native_step = player_option.step

        self._attr_native_value = (
            player_option.value
            if isinstance(player_option.value, (int, float))
            else None
        )


class MusicAssistantQueuePlaybackSpeed(MusicAssistantEntity, NumberEntity):
    """Playback speed of the item playing in the player's active queue."""

    entity_description = NumberEntityDescription(
        key="queue_playback_speed",
        translation_key="queue_playback_speed",
        entity_category=EntityCategory.CONFIG,
        native_min_value=0.5,
        native_max_value=3.0,
        native_step=0.05,
        entity_registry_enabled_default=False,
    )

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks, also for the queue the server adds after the player."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.mass.subscribe(self._on_queue_added, EventType.QUEUE_ADDED)
        )

    def _on_queue_added(self, event: MassEvent) -> None:
        # the queue it plays from may be another player's, added after this player
        if event.object_id in (self.player.active_source, self.player_id):
            self.async_write_ha_state()

    @property
    def _queue_id(self) -> str:
        # a player playing along with another one plays from that player's queue
        if (active_source := self.player.active_source) is None:
            return self.player_id
        return active_source

    @property
    def _queue(self) -> PlayerQueue | None:
        return self.mass.player_queues.get(self._queue_id)

    @property
    @override
    def available(self) -> bool:
        """Return if the current item is one whose speed can change."""
        if not super().available:
            return False
        queue = self._queue
        if queue is None or (current_item := queue.current_item) is None:
            return False
        # the server only changes the speed of audiobooks and podcast episodes
        return current_item.media_type in (
            MediaType.AUDIOBOOK,
            MediaType.PODCAST_EPISODE,
        )

    @property
    @override
    def native_value(self) -> float | None:
        """Return the playback speed of the current item."""
        queue = self._queue
        if queue is None or (current_item := queue.current_item) is None:
            return None
        # the item holds its speed, the queue only updates its copy while it plays
        return float(current_item.extra_attributes.get("playback_speed") or 1.0)

    @catch_musicassistant_error
    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set the playback speed of the playing item."""
        await self.mass.player_queues.set_playback_speed(self._queue_id, value)
