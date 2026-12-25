"""Base entity model."""

from typing import TYPE_CHECKING, override

from music_assistant_models.enums import EventType
from music_assistant_models.event import MassEvent
from music_assistant_models.player import Player, PlayerOption

from homeassistant.const import EntityCategory
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import Entity

from .const import DASHBOARD_DEVICE_MODEL, DOMAIN
from .helpers import dashboard_identifier

if TYPE_CHECKING:
    from music_assistant_client import MusicAssistantClient


class MusicAssistantEntity(Entity):
    """Base Entity from Music Assistant Player."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, mass: MusicAssistantClient, player_id: str) -> None:
        """Initialize MediaPlayer entity."""
        self.mass = mass
        self.player_id = player_id
        provider = self.mass.get_provider(self.player.provider)
        if TYPE_CHECKING:
            assert provider is not None
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, player_id)},
            manufacturer=self.player.device_info.manufacturer or provider.name,
            model=self.player.device_info.model or self.player.name,
            name=self.player.name,
            configuration_url=f"{mass.server_url}/#/settings/editplayer/{player_id}",
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        await self.async_on_update()
        self.async_on_remove(
            self.mass.subscribe(
                self.__on_mass_update, EventType.PLAYER_UPDATED, self.player_id
            )
        )
        self.async_on_remove(
            self.mass.subscribe(
                self.__on_mass_update,
                EventType.QUEUE_UPDATED,
            )
        )

    @property
    def player(self) -> Player:
        """Return the Mass Player attached to this HA entity."""
        return self.mass.players[self.player_id]

    @property
    @override
    def unique_id(self) -> str | None:
        """Return unique id for entity."""
        _base = self.player_id
        if hasattr(self, "entity_description"):
            return f"{_base}_{self.entity_description.key}"
        return _base

    @property
    @override
    def available(self) -> bool:
        """Return availability of entity."""
        return (
            (player := self.mass.players.get(self.player_id)) is not None
            and player.available
            and bool(self.mass.connection.connected)
        )

    async def __on_mass_update(self, event: MassEvent) -> None:
        """Call when we receive an event from MusicAssistant."""
        # the client drops a removed player before its last queue update gets here
        if (player := self.mass.players.get(self.player_id)) is None:
            return
        if event.event == EventType.QUEUE_UPDATED and event.object_id not in (
            player.active_source,
            player.active_group,
            player.player_id,
        ):
            return
        if event.event == EventType.PLAYER_UPDATED:
            self._update_device_name()
        await self.async_on_update()
        self.async_write_ha_state()

    def _update_device_name(self) -> None:
        """Update the device name if the player was renamed on the server."""
        if self.device_entry is not None and self.device_entry.name != self.player.name:
            dr.async_get(self.hass).async_update_device(
                self.device_entry.id, name=self.player.name
            )

    async def async_on_update(self) -> None:
        """Handle player updates."""


class MusicAssistantPlayerOptionEntity(MusicAssistantEntity):
    """Base entity for Music Assistant Player Options."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, mass: MusicAssistantClient, player_id: str, player_option: PlayerOption
    ) -> None:
        """Initialize MusicAssistantPlayerOptionEntity."""
        super().__init__(mass, player_id)

        self.mass_option_key = player_option.key
        self.mass_type = player_option.type

        self.on_player_option_update(player_option)

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        # need callbacks of parent to catch availability
        await super().async_added_to_hass()

        # main callback for player options
        self.async_on_remove(
            self.mass.subscribe(
                self.__on_mass_player_options_update,
                EventType.PLAYER_OPTIONS_UPDATED,
                self.player_id,
            )
        )

    def __on_mass_player_options_update(self, event: MassEvent) -> None:
        """Call when we receive an event from MusicAssistant."""
        for option in self.player.options:
            if option.key == self.mass_option_key:
                self.on_player_option_update(option)
                self.async_write_ha_state()
                break

    def on_player_option_update(self, player_option: PlayerOption) -> None:
        """Callback for player option updates."""


class MusicAssistantDashboardEntity(Entity):
    """Base entity for a Music Assistant dashboard display device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, mass: MusicAssistantClient, dashboard_id: str) -> None:
        """Initialize MusicAssistantDashboardEntity."""
        self.mass = mass
        self.dashboard_id = dashboard_id
        # this is only ever constructed for a dashboard_id known to the cache
        dashboard = mass.dashboard.get(dashboard_id)
        if TYPE_CHECKING:
            assert dashboard is not None
        self._attr_unique_id = dashboard_identifier(dashboard_id)
        # namespaced: Fully Kiosk registers dashboard_id == player_id, and a bare
        # id here would merge this device into the player's own device
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            name=dashboard.name,
            manufacturer="Music Assistant",
            model=DASHBOARD_DEVICE_MODEL,
        )

    @property
    @override
    def available(self) -> bool:
        """Return availability of entity."""
        return self.mass.dashboard.get(self.dashboard_id) is not None and bool(
            self.mass.connection.connected
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        self.async_on_remove(
            self.mass.subscribe(
                self.__on_dashboards_updated, EventType.DASHBOARDS_UPDATED
            )
        )

    async def __on_dashboards_updated(self, event: MassEvent) -> None:
        """Refresh availability, and the device name if it was re-registered."""
        if (
            (dashboard := self.mass.dashboard.get(self.dashboard_id)) is not None
            and self.device_entry is not None
            and self.device_entry.name != dashboard.name
        ):
            dr.async_get(self.hass).async_update_device(
                self.device_entry.id, name=dashboard.name
            )
        self.async_write_ha_state()
