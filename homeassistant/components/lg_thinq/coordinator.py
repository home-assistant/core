"""DataUpdateCoordinator for the LG ThinQ device."""

from collections.abc import Mapping
from datetime import datetime, time, timedelta
import logging
from typing import TYPE_CHECKING, Any, override

from thinqconnect import DeviceDeletedError, ThinQAPIException
from thinqconnect.integration import HABridge, NotConnectedDeviceError

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.util import dt as dt_util

from .const import DOMAIN, REVERSE_DEVICE_UNIT_TO_HA

if TYPE_CHECKING:
    from . import ThinqConfigEntry

_LOGGER = logging.getLogger(__name__)

# The fastest periodic deleted-device detection is the hourly energy
# fetch, so a shorter cooldown would still reload on every detection if
# the cloud keeps listing the deleted device. Six hours bounds that to a
# few reloads a day, while a device deleted later is still rediscovered
# the same day. A manual reload is not affected by the cooldown.
DELETED_DEVICE_RELOAD_COOLDOWN = timedelta(hours=6)

# hass.data key holding {entry_id: last deleted-device reload time}. It
# lives outside runtime_data so the cooldown survives the reload itself.
DATA_DELETED_DEVICE_RELOAD = f"{DOMAIN}_deleted_device_reload"


class DeviceDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """LG Device's Data Update Coordinator."""

    config_entry: ThinqConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: ThinqConfigEntry, ha_bridge: HABridge
    ) -> None:
        """Initialize data coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{ha_bridge.device.device_id}",
        )

        self.data = ha_bridge.update_status(None)
        self.api = ha_bridge
        self.device_id = ha_bridge.device.device_id
        self.sub_id = ha_bridge.sub_id

        alias = ha_bridge.device.alias

        # The device name is usually set to 'alias'.
        # But, if the sub_id exists, it will be set to 'alias {sub_id}'.
        # e.g. alias='MyWashTower', sub_id='dryer' then 'MyWashTower dryer'.
        self.device_name = f"{alias} {self.sub_id}" if self.sub_id else alias

        # The unique id is usually set to 'device_id'.
        # But, if the sub_id exists, it will be set to 'device_id_{sub_id}'.
        # e.g. device_id='TQSXXXX', sub_id='dryer' then 'TQSXXXX_dryer'.
        self.unique_id = (
            f"{self.device_id}_{self.sub_id}" if self.sub_id else self.device_id
        )

        # Set your preferred temperature unit. This will allow us to retrieve
        # temperature values from the API in a converted value corresponding to
        # preferred unit.
        self._update_preferred_temperature_unit()

        # Add a callback to handle core config update.
        self.unit_system: str | None = None
        self.config_entry.async_on_unload(
            self.hass.bus.async_listen(
                event_type=EVENT_CORE_CONFIG_UPDATE,
                listener=self._handle_update_config,
                event_filter=self.async_config_update_filter,
            )
        )
        # Time of day for fetching the device's energy usage
        # (randomly assigned when device is first created in Home Assistant)
        self.update_energy_at_time_of_day: time | None = None

        # Set when the cloud reports the device was deleted from the
        # account, cleared when the cloud proves it exists again. Energy
        # sensors check this because they otherwise stay available with
        # their last fetched value.
        self.device_deleted = False

    async def _handle_update_config(self, _: Event) -> None:
        """Handle update core config."""
        self._update_preferred_temperature_unit()

        await self.async_refresh()

    @callback
    def async_config_update_filter(self, event_data: Mapping[str, Any]) -> bool:
        """Filter out unwanted events."""
        if (unit_system := event_data.get("unit_system")) != self.unit_system:
            self.unit_system = unit_system
            return True

        return False

    def _update_preferred_temperature_unit(self) -> None:
        """Update preferred temperature unit."""
        self.api.set_preferred_temperature_unit(
            REVERSE_DEVICE_UNIT_TO_HA.get(self.hass.config.units.temperature_unit)
        )

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Request to the server to update the status from full response data."""
        try:
            data = await self.api.fetch_data()
        except NotConnectedDeviceError as e:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="device_not_connected",
            ) from e
        except DeviceDeletedError as e:
            self._async_mark_device_deleted()
            self._async_schedule_reload()
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="device_deleted",
            ) from e
        except ThinQAPIException as e:
            raise UpdateFailed(e) from e
        # The coordinator notifies listeners with the new data itself.
        self.async_clear_device_deleted(notify_self=False)
        return data

    def _is_current_coordinator(self) -> bool:
        """Return True if this coordinator belongs to the current setup."""
        coordinators = self.config_entry.runtime_data.coordinators
        return coordinators.get(self.unique_id) is self

    @callback
    def async_handle_device_deleted(self) -> None:
        """Mark the device unavailable and reload the entry to rediscover devices."""
        if not self._is_current_coordinator():
            # Coordinator from a previous setup: its detection must not
            # mark the current generation unavailable or reload the entry.
            self.device_deleted = True
            return
        was_deleted = self.device_deleted
        self._async_mark_device_deleted()
        if not was_deleted:
            self.async_set_update_error(
                UpdateFailedUnreachable(
                    translation_domain=DOMAIN,
                    translation_key="device_deleted",
                )
            )
        self._async_schedule_reload()

    @callback
    def _async_mark_device_deleted(self) -> None:
        """Flag the device as deleted and mark WashTower siblings unavailable.

        The caller marks this coordinator unavailable itself, either by
        raising UpdateFailedUnreachable or via async_set_update_error.
        """
        self.device_deleted = True
        if not self._is_current_coordinator():
            return
        # WashTower sub-devices share one device_id, so deleting the
        # device deletes every sibling coordinator as well.
        for coordinator in list(self.config_entry.runtime_data.coordinators.values()):
            if (
                coordinator is not self
                and coordinator.device_id == self.device_id
                and not coordinator.device_deleted
            ):
                coordinator.device_deleted = True
                coordinator.async_set_update_error(
                    UpdateFailedUnreachable(
                        translation_domain=DOMAIN,
                        translation_key="device_deleted",
                    )
                )

    @callback
    def async_clear_device_deleted(self, *, notify_self: bool = True) -> None:
        """Clear the deleted flag after the cloud proves the device exists.

        Callers invoke this on a successful fetch, subscription, command,
        energy fetch or MQTT message, so a device that comes back becomes
        available again without waiting for a reload. Set notify_self to
        False when the caller is about to notify listeners itself.
        """
        if not self.device_deleted:
            return
        self.device_deleted = False
        if not self._is_current_coordinator():
            return
        # WashTower siblings were marked together, so clear them together.
        for coordinator in list(self.config_entry.runtime_data.coordinators.values()):
            if (
                coordinator is not self
                and coordinator.device_id == self.device_id
                and coordinator.device_deleted
            ):
                coordinator.device_deleted = False
                coordinator.async_set_updated_data(coordinator.data)
        if notify_self:
            self.async_set_updated_data(self.data)

    @callback
    def _async_schedule_reload(self) -> None:
        """Schedule a reload to re-fetch the device list, once per cooldown."""
        if not self._is_current_coordinator():
            return
        # Setup just fetched the device list, so reloading then could loop
        # if the cloud still returns the deleted device. The cooldown is
        # not consumed, so the next detection after setup still reloads.
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return
        now = dt_util.utcnow()
        last_reload: dict[str, datetime] = self.hass.data.setdefault(
            DATA_DELETED_DEVICE_RELOAD, {}
        )
        # The cooldown survives reloads, so a cloud that keeps listing the
        # deleted device cannot turn periodic detection into a reload loop.
        if (previous := last_reload.get(self.config_entry.entry_id)) is not None and (
            now - previous < DELETED_DEVICE_RELOAD_COOLDOWN
        ):
            _LOGGER.debug(
                "Skipping reload for deleted device %s: last reload at %s",
                self.device_name,
                previous,
            )
            return
        last_reload[self.config_entry.entry_id] = now
        _LOGGER.info(
            "A device was deleted from the LG ThinQ account, "
            "reloading the integration to rediscover devices"
        )
        _LOGGER.debug("Deleted device: %s", self.device_name)
        self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    def refresh_status(self) -> None:
        """Refresh current status."""
        self.async_set_updated_data(self.data)

    def handle_update_status(self, status: dict[str, Any]) -> None:
        """Handle the status received from the mqtt connection."""
        if (data := self.api.update_status(status)) is not None:
            self.async_clear_device_deleted(notify_self=False)
            self.async_set_updated_data(data)

    def handle_notification_message(self, message: str | None) -> None:
        """Handle the status received from the mqtt connection."""
        data = self.api.update_notification(message)
        if data is not None:
            self.async_clear_device_deleted(notify_self=False)
            self.async_set_updated_data(data)
        else:
            self.async_clear_device_deleted()
