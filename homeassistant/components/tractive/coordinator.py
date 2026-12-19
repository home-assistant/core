"""Coordinator for the Tractive integration."""

from datetime import datetime, timedelta
import logging
from typing import override

from aiotractive import Trackable, Tractive, TractiveStatus
from aiotractive.exceptions import TractiveError, UnauthorizedError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

NEW_TRACKABLES_COOLDOWN = 300
TRACKABLES_RECHECK_INTERVAL = timedelta(hours=6)

type TractiveConfigEntry = ConfigEntry[TractiveCoordinator]


class TractiveCoordinator(DataUpdateCoordinator[TractiveStatus]):
    """Coordinator for Tractive data."""

    config_entry: TractiveConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TractiveConfigEntry,
        client: Tractive,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="Tractive",
            update_interval=None,
        )
        self.client = client
        self.trackables: list[Trackable] = []
        self._checked_tracker_ids: set[str] = set()
        self._new_trackables_debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=NEW_TRACKABLES_COOLDOWN,
            immediate=True,
            function=self._async_add_new_trackables,
            background=True,
        )

    @override
    async def _async_setup(self) -> None:
        """Fetch the trackables and subscribe to push updates."""
        try:
            self.trackables = await self.client.async_fetch_trackables()
        except UnauthorizedError as error:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="authentication_error",
            ) from error
        except TractiveError as error:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="communication_error",
                translation_placeholders={"error": str(error)},
            ) from error
        self._async_remove_stale_devices()
        self._async_register_devices(self.trackables)
        self._checked_tracker_ids = {t.tracker_id for t in self.trackables}
        self.client.subscribe_updates(self._async_handle_update)
        self.config_entry.async_on_unload(
            async_track_time_interval(
                self.hass,
                self._async_recheck_trackables,
                TRACKABLES_RECHECK_INTERVAL,
            )
        )

    @override
    async def _async_update_data(self) -> TractiveStatus:
        """Fetch the current status via REST."""
        try:
            return await self.client.async_fetch_status()
        except UnauthorizedError as error:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="authentication_error",
            ) from error
        except TractiveError as error:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="communication_error",
                translation_placeholders={"error": str(error)},
            ) from error

    @callback
    def _async_handle_update(self, error: Exception | None) -> None:
        """Handle a push update or a channel error from the Tractive API."""
        if error is None:
            if not self.last_update_success:
                _LOGGER.info("Fetching %s data recovered", self.name)
            self.async_set_updated_data(self.client.status)
            self._async_check_new_trackers()
            return
        if isinstance(error, UnauthorizedError):
            self.config_entry.async_start_reauth(self.hass)
        self.async_set_update_error(error)

    @callback
    def _async_register_devices(self, trackables: list[Trackable]) -> None:
        """Register the tracker devices before the entities linking to them."""
        device_registry = dr.async_get(self.hass)
        for trackable in trackables:
            device_registry.async_get_or_create(
                config_entry_id=self.config_entry.entry_id,
                configuration_url="https://my.tractive.com/",
                identifiers={(DOMAIN, trackable.tracker_id)},
                translation_key="tracker",
                translation_placeholders={"id": trackable.tracker_id},
                manufacturer="Tractive GmbH",
                sw_version=trackable.tracker_details["fw_version"],
                model_id=trackable.tracker_details["model_number"],
            )

    @callback
    def _async_remove_stale_devices(self) -> None:
        """Remove the devices of pets and trackers that are gone from the account."""
        device_registry = dr.async_get(self.hass)
        current_identifiers = {
            (DOMAIN, device_id)
            for trackable in self.trackables
            for device_id in (trackable.pet_id, trackable.tracker_id)
        }
        for device in dr.async_entries_for_config_entry(
            device_registry, self.config_entry.entry_id
        ):
            if not device.identifiers & current_identifiers:
                device_registry.async_remove_device(device.id)

    @callback
    def _async_recheck_trackables(self, now: datetime) -> None:
        """Recheck the pet to tracker assignments."""
        self._new_trackables_debouncer.async_schedule_call()

    @callback
    def _async_check_new_trackers(self) -> None:
        """Fetch the trackables when a push update reports an unknown tracker."""
        if not (
            new_ids := self.client.status.trackers.keys() - self._checked_tracker_ids
        ):
            return
        # Reassignments of known trackers are caught by the periodic recheck.
        self._checked_tracker_ids.update(new_ids)
        self._new_trackables_debouncer.async_schedule_call()

    async def _async_add_new_trackables(self) -> None:
        """Fetch the trackables, add new pets and reload when assignments changed."""
        try:
            trackables = await self.client.async_fetch_trackables()
        except UnauthorizedError:
            if not self._shutdown_requested:
                self.config_entry.async_start_reauth(self.hass)
            return
        except TractiveError as error:
            if self._shutdown_requested:
                return
            _LOGGER.debug("Failed to fetch new Tractive trackables: %s", error)
            # Retry on a later push update, rate limited by the debouncer
            self._checked_tracker_ids = {t.tracker_id for t in self.trackables}
            return
        if self._shutdown_requested:
            return
        known_trackers = {t.pet_id: t.tracker_id for t in self.trackables}
        self.trackables = trackables
        current_trackers = {t.pet_id: t.tracker_id for t in trackables}
        if any(
            current_trackers.get(pet_id) != tracker_id
            for pet_id, tracker_id in known_trackers.items()
        ):
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
            return
        if new_trackables := [t for t in trackables if t.pet_id not in known_trackers]:
            self._async_register_devices(new_trackables)
            self.async_update_listeners()

    @override
    async def async_shutdown(self) -> None:
        """Cancel the pending fetch of new trackables."""
        await super().async_shutdown()
        self._new_trackables_debouncer.async_shutdown()
