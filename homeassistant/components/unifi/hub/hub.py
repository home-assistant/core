"""UniFi Network abstraction."""

import asyncio
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import datetime, tzinfo
import re
from typing import TYPE_CHECKING, Any

import aiounifi
from aiounifi.interfaces.api_handlers import APIHandler
from aiounifi.interfaces.sites import Sites
from aiounifi.models.firewall_policy import FirewallPolicySchedule

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import (
    DeviceEntry,
    DeviceEntryType,
    DeviceInfo,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from ..const import ATTR_MANUFACTURER, CONF_SITE_ID, DOMAIN, LOGGER, PLATFORMS
from .adoption import UnifiDeviceAdoption
from .config import UnifiConfig
from .connection import UnifiConnectionManager
from .entity_helper import UnifiEntityHelper
from .entity_loader import UnifiEntityLoader
from .websocket import UnifiWebsocket

if TYPE_CHECKING:
    from .. import UnifiConfigEntry

OBJECT_ID = re.compile(r"[0-9a-f]{24}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@callback
def update_site_unique_id(
    hass: HomeAssistant,
    config_entry: UnifiConfigEntry,
    old_id: str,
    site_name: str,
    sites: Sites,
) -> str:
    """Move an entry from the ObjectId to the UUID UniFi Network 11 gives sites.

    The site name remains stable and is unique per controller.
    """
    if not OBJECT_ID.fullmatch(old_id):
        return old_id
    site_ids = {site.name: site.site_id for site in sites.values()}
    new_id = site_ids.get(site_name)
    if new_id is None or not UUID.fullmatch(new_id):
        return old_id
    if hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, new_id):
        return old_id

    LOGGER.info("UniFi site %s changed ID from %s to %s", site_name, old_id, new_id)
    device_registry = dr.async_get(hass)
    for domain in (DOMAIN, SWITCH_DOMAIN):
        device = device_registry.async_get_device_by_identifier(
            (domain, old_id), config_entry.entry_id
        )
        if device:
            device_registry.async_update_device(
                device.id, new_identifiers={(domain, new_id)}
            )
    hass.config_entries.async_update_entry(config_entry, unique_id=new_id)
    return new_id


class UnifiHub:
    """Manages a single UniFi Network instance."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: UnifiConfigEntry,
        api: aiounifi.Controller,
    ) -> None:
        """Initialize the system."""
        self.hass = hass
        self.api = api
        self.config = UnifiConfig.from_config_entry(config_entry)
        self.entry_data = config_entry.data
        self.connection = UnifiConnectionManager(
            hass,
            config_entry,
            api,
            self.signal_reachable,
            self._async_connection_recovered,
        )
        config_entry.async_on_unload(self.connection.stop)
        self.websocket = UnifiWebsocket(self.connection)
        self.entity_loader = UnifiEntityLoader(self)
        self.adoption = UnifiDeviceAdoption(self)
        self._entity_helper = UnifiEntityHelper(hass, api, self._write_lock)

        self.site = config_entry.data[CONF_SITE_ID]
        self.is_admin = False
        self.application_version: str | None = None
        self.time_zone: tzinfo | None = None
        """The controller's time zone. None means use Home Assistant's."""

    @property
    def available(self) -> bool:
        """Shared UniFi session state."""
        return self.connection.available

    async def _async_connection_recovered(self) -> None:
        """Resync data before push updates resume after app recovery."""
        await self.entity_loader.async_resync()
        if self.available and self.websocket.running:
            self.websocket.start_websocket()

    @property
    def signal_heartbeat_missed(self) -> str:
        """Event to signal new heartbeat missed."""
        return self._entity_helper.signal_heartbeat

    @callback
    def update_heartbeat(self, unique_id: str, heartbeat_expire_time: datetime) -> None:
        """Update device time in heartbeat monitor."""
        self._entity_helper.update_heartbeat(unique_id, heartbeat_expire_time)

    @callback
    def remove_heartbeat(self, unique_id: str) -> None:
        """Update device time in heartbeat monitor."""
        self._entity_helper.remove_heartbeat(unique_id)

    @callback
    def queue_poe_port_command(
        self, device_id: str, port_idx: int, poe_mode: str
    ) -> None:
        """Queue commands to execute them together per device."""
        self._entity_helper.queue_poe_port_command(device_id, port_idx, poe_mode)

    @callback
    def _write_lock(self, handler: APIHandler[Any]) -> asyncio.Lock:
        """Return the lock a handler's fetches hold, for writes to its objects."""
        return self.entity_loader.get_data_update_coordinator(handler).update_lock

    async def async_save_firewall_policy(
        self,
        obj_id: str,
        *,
        enabled: bool | None = None,
        schedule_fn: Callable[[Mapping[str, Any]], FirewallPolicySchedule | None]
        | None = None,
    ) -> None:
        """Save a change to a firewall policy, one write at a time."""
        await self._entity_helper.save_firewall_policy(
            obj_id, enabled=enabled, schedule_fn=schedule_fn
        )

    @property
    def signal_reachable(self) -> str:
        """Integration specific event to signal a change in connection status."""
        return f"unifi-reachable-{self.config.entry.entry_id}"

    @property
    def signal_options_update(self) -> str:
        """Event specific per UniFi entry to signal new options."""
        return f"unifi-options-{self.config.entry.entry_id}"

    async def initialize(self) -> None:
        """Set up a UniFi Network instance."""
        if self.config.uses_api_key:
            await self.entity_loader.async_initialize_network_api()
            self.is_admin = True
        else:
            await self._async_initialize_local_user()

        self.config.entry.async_on_unload(
            self.config.entry.add_update_listener(self.async_config_entry_updated)
        )

    async def _async_initialize_local_user(self) -> None:
        """Load the local user's site and classic API data."""
        await self.entity_loader.async_load_sites()
        # Requests for a site that is gone get 401, check it before using it
        unique_id = self.config.entry.unique_id
        assert unique_id is not None
        if unique_id not in self.api.sites:
            unique_id = update_site_unique_id(
                self.hass,
                self.config.entry,
                unique_id,
                self.site,
                self.api.sites,
            )
        if (site := self.api.sites.get(unique_id)) is None:
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="site_not_found"
            )
        self.is_admin = site.role == "admin"

        await self.entity_loader.initialize()
        await self._async_load_time_zone()
        self._entity_helper.initialize()
        self.config.entry.async_on_unload(self._entity_helper.reset)

    async def _async_load_time_zone(self) -> None:
        """Use the time zone from the controller's system information."""
        if (sysinfo := next(iter(self.api.system_information.values()), None)) and (
            time_zone := sysinfo.timezone
        ):
            # Anything that isn't a loadable zone name falls back to
            # Home Assistant's time zone.
            with suppress(TypeError, ValueError):
                self.time_zone = await dt_util.async_get_time_zone(time_zone)

    @property
    def device_info(self) -> DeviceInfo:
        """UniFi Network device info."""
        assert self.config.entry.unique_id is not None

        version = self.application_version
        if sysinfo := next(iter(self.api.system_information.values()), None):
            version = sysinfo.version

        return DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, self.config.entry.unique_id)},
            manufacturer=ATTR_MANUFACTURER,
            model="UniFi Network Application",
            name="UniFi Network",
            sw_version=version,
        )

    @callback
    def async_update_device_registry(self) -> DeviceEntry:
        """Update device registry."""
        device_registry = dr.async_get(self.hass)
        return device_registry.async_get_or_create_from_info(
            config_entry_id=self.config.entry.entry_id, device_info=self.device_info
        )

    @staticmethod
    async def async_config_entry_updated(
        hass: HomeAssistant, config_entry: UnifiConfigEntry
    ) -> None:
        """Reload when the data changed, otherwise apply updated options."""
        hub = config_entry.runtime_data
        if config_entry.data != hub.entry_data:
            # Updates arriving before the reload replaces the hub are handled
            hub.entry_data = config_entry.data
            hass.config_entries.async_schedule_reload(config_entry.entry_id)
            return
        hub.config = UnifiConfig.from_config_entry(config_entry)
        async_dispatcher_send(hass, hub.signal_options_update)

    @callback
    def shutdown(self, event: Event) -> None:
        """Wrap the call to unifi.close.

        Used as an argument to EventBus.async_listen_once.
        """
        self.connection.stop()
        self.websocket.stop()

    async def async_reset(self) -> bool:
        """Reset this hub to default state.

        Will cancel any scheduled setup retry and will unload
        the config entry.
        """
        await self.connection.stop_and_wait()
        await self.websocket.stop_and_wait()

        return await self.hass.config_entries.async_unload_platforms(
            self.config.entry, PLATFORMS
        )
