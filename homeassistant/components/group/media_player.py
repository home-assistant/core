"""Platform allowing several media players to be grouped into one media player."""

from collections.abc import Callable, Mapping
from contextlib import suppress
from typing import Any, override

import probatio

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    PLATFORM_SCHEMA as MEDIA_PLAYER_PLATFORM_SCHEMA,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
    MediaType,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_ENTITIES,
    CONF_MODE,
    CONF_NAME,
    CONF_UNIQUE_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import GroupEntityStateAttribute, MediaPlayerGroupMode

ATTR_FIRST_AVAILABLE_ENTITY_ID = "first_available_entity_id"

KEY_ANNOUNCE = "announce"
KEY_CLEAR_PLAYLIST = "clear_playlist"
KEY_ENQUEUE = "enqueue"
KEY_ON_OFF = "on_off"
KEY_PAUSE_PLAY_STOP = "play"
KEY_PLAY_MEDIA = "play_media"
KEY_SHUFFLE = "shuffle"
KEY_SEEK = "seek"
KEY_TRACKS = "tracks"
KEY_VOLUME = "volume"

DEFAULT_NAME = "Media Group"

PLATFORM_SCHEMA = MEDIA_PLAYER_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_ENTITIES): cv.entities_domain(MEDIA_PLAYER_DOMAIN),
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
        probatio.Optional(CONF_UNIQUE_ID): cv.string,
        probatio.Optional(CONF_MODE, default=MediaPlayerGroupMode.ALL): probatio.All(
            cv.string, probatio.Coerce(MediaPlayerGroupMode)
        ),
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the MediaPlayer Group platform."""
    async_add_entities(
        [
            MediaPlayerGroup(
                config.get(CONF_UNIQUE_ID),
                config[CONF_NAME],
                config[CONF_ENTITIES],
                config[CONF_MODE],
            )
        ]
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Initialize MediaPlayer Group config entry."""
    registry = er.async_get(hass)
    entities = er.async_validate_entity_ids(
        registry, config_entry.options[CONF_ENTITIES]
    )

    async_add_entities(
        [
            MediaPlayerGroup(
                config_entry.entry_id,
                config_entry.title,
                entities,
                MediaPlayerGroupMode(
                    config_entry.options.get(CONF_MODE, MediaPlayerGroupMode.ALL)
                ),
            )
        ]
    )


@callback
def async_create_preview_media_player(
    hass: HomeAssistant, name: str, validated_config: dict[str, Any]
) -> MediaPlayerGroup:
    """Create a preview sensor."""
    return MediaPlayerGroup(
        None,
        name,
        validated_config[CONF_ENTITIES],
        MediaPlayerGroupMode(validated_config.get(CONF_MODE, MediaPlayerGroupMode.ALL)),
    )


class MediaPlayerGroup(MediaPlayerEntity):
    """Representation of a Media Group."""

    _unrecorded_attributes = frozenset({GroupEntityStateAttribute.ENTITY_ID})

    _attr_available: bool = False
    _attr_should_poll = False

    def __init__(
        self,
        unique_id: str | None,
        name: str,
        entities: list[str],
        mode: MediaPlayerGroupMode = MediaPlayerGroupMode.ALL,
    ) -> None:
        """Initialize a Media Group entity."""
        self._name = name
        self._attr_unique_id = unique_id

        self._entities = entities
        self._first_available = mode is MediaPlayerGroupMode.FIRST_AVAILABLE
        self._first_available_entity_id: str | None = None
        self._features: dict[str, set[str]] = {
            KEY_ANNOUNCE: set(),
            KEY_CLEAR_PLAYLIST: set(),
            KEY_ENQUEUE: set(),
            KEY_ON_OFF: set(),
            KEY_PAUSE_PLAY_STOP: set(),
            KEY_PLAY_MEDIA: set(),
            KEY_SHUFFLE: set(),
            KEY_SEEK: set(),
            KEY_TRACKS: set(),
            KEY_VOLUME: set(),
        }

    @callback
    def async_on_state_change(self, event: Event[EventStateChangedData]) -> None:
        """Update supported features and state when a new state is received."""
        self.async_set_context(event.context)
        self.async_update_supported_features(
            event.data["entity_id"], event.data["new_state"]
        )
        self.async_update_group_state()
        self.async_write_ha_state()

    @callback
    def async_update_supported_features(
        self,
        entity_id: str,
        new_state: State | None,
    ) -> None:
        """Update dictionaries with supported features."""
        if not new_state:
            for players in self._features.values():
                players.discard(entity_id)
            return

        new_features = new_state.attributes.get(
            EntityStateAttribute.SUPPORTED_FEATURES, 0
        )
        if new_features & MediaPlayerEntityFeature.CLEAR_PLAYLIST:
            self._features[KEY_CLEAR_PLAYLIST].add(entity_id)
        else:
            self._features[KEY_CLEAR_PLAYLIST].discard(entity_id)
        if new_features & (
            MediaPlayerEntityFeature.NEXT_TRACK
            | MediaPlayerEntityFeature.PREVIOUS_TRACK
        ):
            self._features[KEY_TRACKS].add(entity_id)
        else:
            self._features[KEY_TRACKS].discard(entity_id)
        if new_features & (
            MediaPlayerEntityFeature.PAUSE
            | MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.STOP
        ):
            self._features[KEY_PAUSE_PLAY_STOP].add(entity_id)
        else:
            self._features[KEY_PAUSE_PLAY_STOP].discard(entity_id)
        if new_features & MediaPlayerEntityFeature.PLAY_MEDIA:
            self._features[KEY_PLAY_MEDIA].add(entity_id)
        else:
            self._features[KEY_PLAY_MEDIA].discard(entity_id)
        if new_features & MediaPlayerEntityFeature.SEEK:
            self._features[KEY_SEEK].add(entity_id)
        else:
            self._features[KEY_SEEK].discard(entity_id)
        if new_features & MediaPlayerEntityFeature.SHUFFLE_SET:
            self._features[KEY_SHUFFLE].add(entity_id)
        else:
            self._features[KEY_SHUFFLE].discard(entity_id)
        if new_features & (
            MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.TURN_OFF
        ):
            self._features[KEY_ON_OFF].add(entity_id)
        else:
            self._features[KEY_ON_OFF].discard(entity_id)
        if new_features & (
            MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.VOLUME_SET
            | MediaPlayerEntityFeature.VOLUME_STEP
        ):
            self._features[KEY_VOLUME].add(entity_id)
        else:
            self._features[KEY_VOLUME].discard(entity_id)
        if new_features & MediaPlayerEntityFeature.MEDIA_ANNOUNCE:
            self._features[KEY_ANNOUNCE].add(entity_id)
        else:
            self._features[KEY_ANNOUNCE].discard(entity_id)
        if new_features & MediaPlayerEntityFeature.MEDIA_ENQUEUE:
            self._features[KEY_ENQUEUE].add(entity_id)
        else:
            self._features[KEY_ENQUEUE].discard(entity_id)

    @callback
    def async_start_preview(
        self,
        preview_callback: Callable[[str, Mapping[str, Any]], None],
    ) -> CALLBACK_TYPE:
        """Render a preview."""

        @callback
        def async_state_changed_listener(
            event: Event[EventStateChangedData] | None,
        ) -> None:
            """Handle child updates."""
            self.async_update_group_state()
            calculated_state = self._async_calculate_state()
            preview_callback(calculated_state.state, calculated_state.attributes)

        async_state_changed_listener(None)
        return async_track_state_change_event(
            self.hass, self._entities, async_state_changed_listener
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register listeners."""
        for entity_id in self._entities:
            new_state = self.hass.states.get(entity_id)
            self.async_update_supported_features(entity_id, new_state)
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, self._entities, self.async_on_state_change
            )
        )
        self.async_update_group_state()
        self.async_write_ha_state()

    @property
    @override
    def name(self) -> str:
        """Return the name of the entity."""
        return self._name

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Return the state attributes for the media group."""
        attributes: dict[str, Any] = {
            GroupEntityStateAttribute.ENTITY_ID: self._entities
        }
        if self._first_available:
            attributes[ATTR_FIRST_AVAILABLE_ENTITY_ID] = self._first_available_entity_id
        return attributes

    def _targets(self, key: str) -> set[str]:
        """Return the members a service call for the given feature is sent to.

        In first available mode, only the first available member is targeted.
        """
        if not self._first_available:
            return self._features[key]
        if self._first_available_entity_id in self._features[key]:
            return {self._first_available_entity_id}
        return set()

    @override
    async def async_clear_playlist(self) -> None:
        """Clear players playlist."""
        data: dict[str, Any] = {TargetKey.ENTITY_ID: self._targets(KEY_CLEAR_PLAYLIST)}
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.CLEAR_PLAYLIST,
            data,
            context=self._context,
        )

    @override
    async def async_media_next_track(self) -> None:
        """Send next track command."""
        data: dict[str, Any] = {TargetKey.ENTITY_ID: self._targets(KEY_TRACKS)}
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_NEXT_TRACK,
            data,
            context=self._context,
        )

    @override
    async def async_media_pause(self) -> None:
        """Send pause command."""
        data: dict[str, Any] = {TargetKey.ENTITY_ID: self._targets(KEY_PAUSE_PLAY_STOP)}
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PAUSE,
            data,
            context=self._context,
        )

    @override
    async def async_media_play(self) -> None:
        """Send play command."""
        data: dict[str, Any] = {TargetKey.ENTITY_ID: self._targets(KEY_PAUSE_PLAY_STOP)}
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PLAY,
            data,
            context=self._context,
        )

    @override
    async def async_media_previous_track(self) -> None:
        """Send previous track command."""
        data: dict[str, Any] = {TargetKey.ENTITY_ID: self._targets(KEY_TRACKS)}
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            data,
            context=self._context,
        )

    @override
    async def async_media_seek(self, position: float) -> None:
        """Send seek command."""
        data: dict[str, Any] = {
            TargetKey.ENTITY_ID: self._targets(KEY_SEEK),
            MediaPlayerServiceArgument.SEEK_POSITION: position,
        }
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_SEEK,
            data,
            context=self._context,
        )

    @override
    async def async_media_stop(self) -> None:
        """Send stop command."""
        data: dict[str, Any] = {TargetKey.ENTITY_ID: self._targets(KEY_PAUSE_PLAY_STOP)}
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_STOP,
            data,
            context=self._context,
        )

    @override
    async def async_mute_volume(self, mute: bool) -> None:
        """Mute the volume."""
        data: dict[str, Any] = {
            TargetKey.ENTITY_ID: self._targets(KEY_VOLUME),
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: mute,
        }
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.VOLUME_MUTE,
            data,
            context=self._context,
        )

    @override
    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Play a piece of media."""
        data: dict[str, Any] = {
            TargetKey.ENTITY_ID: self._targets(KEY_PLAY_MEDIA),
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_id,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: media_type,
        }
        if kwargs:
            data.update(kwargs)
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            data,
            context=self._context,
        )

    @override
    async def async_set_shuffle(self, shuffle: bool) -> None:
        """Enable/disable shuffle mode."""
        data: dict[str, Any] = {
            TargetKey.ENTITY_ID: self._targets(KEY_SHUFFLE),
            MediaPlayerServiceArgument.SHUFFLE: shuffle,
        }
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SHUFFLE_SET,
            data,
            context=self._context,
        )

    @override
    async def async_turn_on(self) -> None:
        """Forward the turn_on command to all media in the media group."""
        data: dict[str, Any] = {TargetKey.ENTITY_ID: self._targets(KEY_ON_OFF)}
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.TURN_ON,
            data,
            context=self._context,
        )

    @override
    async def async_set_volume_level(self, volume: float) -> None:
        """Set volume level(s)."""
        data: dict[str, Any] = {
            TargetKey.ENTITY_ID: self._targets(KEY_VOLUME),
            MediaPlayerServiceArgument.VOLUME_LEVEL: volume,
        }
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.VOLUME_SET,
            data,
            context=self._context,
        )

    @override
    async def async_turn_off(self) -> None:
        """Forward the turn_off command to all media in the media group."""
        data: dict[str, Any] = {TargetKey.ENTITY_ID: self._targets(KEY_ON_OFF)}
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.TURN_OFF,
            data,
            context=self._context,
        )

    @override
    async def async_volume_up(self) -> None:
        """Turn volume up for media player(s)."""
        if self._first_available:
            await self._async_forward_volume_step(MediaPlayerService.VOLUME_UP)
            return
        for entity in self._targets(KEY_VOLUME):
            volume_level = self.hass.states.get(entity).attributes[  # type: ignore[union-attr]
                MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
            ]
            if volume_level < 1:
                await self.async_set_volume_level(min(1, volume_level + 0.1))

    @override
    async def async_volume_down(self) -> None:
        """Turn volume down for media player(s)."""
        if self._first_available:
            await self._async_forward_volume_step(MediaPlayerService.VOLUME_DOWN)
            return
        for entity in self._targets(KEY_VOLUME):
            volume_level = self.hass.states.get(entity).attributes[  # type: ignore[union-attr]
                MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
            ]
            if volume_level > 0:
                await self.async_set_volume_level(max(0, volume_level - 0.1))

    async def _async_forward_volume_step(self, service: MediaPlayerService) -> None:
        """Forward a volume step to the first available member.

        The member applies its own volume step, which also works for members
        that only support stepping the volume.
        """
        data: dict[str, Any] = {TargetKey.ENTITY_ID: self._targets(KEY_VOLUME)}
        await self.hass.services.async_call(
            MEDIA_PLAYER_DOMAIN, service, data, context=self._context
        )

    @callback
    def async_update_group_state(self) -> None:
        """Query all members and determine the media group state."""
        if self._first_available:
            self._async_update_first_available_state()
        else:
            self._async_update_all_members_state()
        self._async_update_supported_features_from_targets()

    @callback
    def _async_update_first_available_state(self) -> None:
        """Mirror the state of the first available member."""
        self._first_available_entity_id = None
        self._attr_state = None
        any_member_reachable = False
        for entity_id in self._entities:
            if (state := self.hass.states.get(entity_id)) is None:
                continue
            if state.state == STATE_UNAVAILABLE:
                continue
            any_member_reachable = True
            if state.state == STATE_UNKNOWN:
                continue
            self._first_available_entity_id = entity_id
            with suppress(ValueError):
                self._attr_state = MediaPlayerState(state.state)
            break

        # Set group as unavailable if all members are unavailable or missing
        self._attr_available = any_member_reachable

    @callback
    def _async_update_all_members_state(self) -> None:
        """Determine the group state from the states of all members."""
        states = [
            state.state
            for entity_id in self._entities
            if (state := self.hass.states.get(entity_id)) is not None
        ]

        # Set group as unavailable if all members are unavailable or missing
        self._attr_available = any(state != STATE_UNAVAILABLE for state in states)

        valid_state = any(
            state not in (STATE_UNKNOWN, STATE_UNAVAILABLE) for state in states
        )
        if not valid_state:
            # Set as unknown if all members are unknown or unavailable
            self._attr_state = None
        else:
            off_values = {MediaPlayerState.OFF, STATE_UNAVAILABLE, STATE_UNKNOWN}
            if states.count(single_state := states[0]) == len(states):
                self._attr_state = None
                with suppress(ValueError):
                    self._attr_state = MediaPlayerState(single_state)
            elif any(state for state in states if state not in off_values):
                self._attr_state = MediaPlayerState.ON
            else:
                self._attr_state = MediaPlayerState.OFF

    @callback
    def _async_update_supported_features_from_targets(self) -> None:
        """Derive the supported features from the members commands go to."""
        supported_features = MediaPlayerEntityFeature(0)
        if self._targets(KEY_CLEAR_PLAYLIST):
            supported_features |= MediaPlayerEntityFeature.CLEAR_PLAYLIST
        if self._targets(KEY_TRACKS):
            supported_features |= (
                MediaPlayerEntityFeature.NEXT_TRACK
                | MediaPlayerEntityFeature.PREVIOUS_TRACK
            )
        if self._targets(KEY_PAUSE_PLAY_STOP):
            supported_features |= (
                MediaPlayerEntityFeature.PAUSE
                | MediaPlayerEntityFeature.PLAY
                | MediaPlayerEntityFeature.STOP
            )
        if self._targets(KEY_PLAY_MEDIA):
            supported_features |= MediaPlayerEntityFeature.PLAY_MEDIA
        if self._targets(KEY_SEEK):
            supported_features |= MediaPlayerEntityFeature.SEEK
        if self._targets(KEY_SHUFFLE):
            supported_features |= MediaPlayerEntityFeature.SHUFFLE_SET
        if self._targets(KEY_ON_OFF):
            supported_features |= (
                MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.TURN_OFF
            )
        if self._targets(KEY_VOLUME):
            supported_features |= (
                MediaPlayerEntityFeature.VOLUME_MUTE
                | MediaPlayerEntityFeature.VOLUME_SET
                | MediaPlayerEntityFeature.VOLUME_STEP
            )
        if self._targets(KEY_ANNOUNCE):
            supported_features |= MediaPlayerEntityFeature.MEDIA_ANNOUNCE
        if self._targets(KEY_ENQUEUE):
            supported_features |= MediaPlayerEntityFeature.MEDIA_ENQUEUE

        if self._first_available:
            # Only offer what the selected member supports itself, as the
            # feature groups above combine several features each.
            member_features = 0
            if self._first_available_entity_id is not None and (
                state := self.hass.states.get(self._first_available_entity_id)
            ):
                member_features = state.attributes.get(
                    EntityStateAttribute.SUPPORTED_FEATURES, 0
                )
            supported_features &= member_features

        self._attr_supported_features = supported_features
