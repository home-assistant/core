"""Consolidation of the ubus entries onto one hub entry.

Legacy installs tracked one router per config entry; the hub-and-subentry
model polls every router from a single entry, so each entry but the hub
merges into it and is removed. Several setups can start at the same time
(a re-enabled entry, an import joining a late-created hub, a hub reload
racing a re-enable), so the hub's identity is reserved before the hub is
set up and is kept through its reloads: a setup which finds the hub
already reserved merges into it instead of starting a second coordinator,
which would track the same clients under a second set of ids.

The identity is an entry id, never an entry object or a loaded state, so
it survives a reload and dies only with the hub entry. Entrants wait on
the hub's setup lock to reload it with their routers, and the hub never
waits on an entrant's lock: the hub's own merges skip the entries marked
merging below, which are exactly the ones waiting on the hub, so no two
setups can ever wait on each other.
"""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback


@callback
class HubConsolidator:
    """Own the identity of the one ubus hub entry.

    All state changes are synchronous, so the event loop makes them
    atomic: a setup either reserves the hub or finds it reserved, and
    two setups can never both reserve it.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the consolidator."""
        self._hass = hass
        self._hub_entry_id: str | None = None
        self._merging: set[str] = set()

    @property
    def merging(self) -> frozenset[str]:
        """The entrants which transferred into the hub and await its reload.

        A hub merging entries of its own skips them: they wait on the
        hub's setup lock, so the hub must not wait on theirs.
        """
        return frozenset(self._merging)

    @callback
    def elect(self, entry: ConfigEntry) -> None:
        """Reserve the hub chosen by the startup consolidation.

        The startup consolidation chooses the hub by install state before
        any entry is set up; recording the choice here keeps the setups
        which follow from reserving a second hub.
        """
        self._hub_entry_id = entry.entry_id

    @callback
    def enter(self, entry: ConfigEntry) -> ConfigEntry | None:
        """Reserve the hub for this entry, or return the hub to merge into.

        The first entry to reserve the hub keeps it; the reservation is
        sticky through the hub's reloads, so an entry set up while the
        hub reloads still merges into it. A hub which was removed, or is
        disabled and so polls nothing, no longer is the hub: this entry
        takes the hub instead, and merges the old one in as any other
        entry.
        """
        if self._hub_entry_id not in (None, entry.entry_id):
            hub = self._hass.config_entries.async_get_entry(self._hub_entry_id)
            if hub is not None and hub.disabled_by is None:
                self._merging.add(entry.entry_id)
                return hub
        self._hub_entry_id = entry.entry_id
        return None

    @callback
    def release(self, entry: ConfigEntry) -> None:
        """Unmark an entrant once its merge finished and it was removed."""
        self._merging.discard(entry.entry_id)

    @callback
    def clear_hub(self, entry: ConfigEntry) -> None:
        """Drop the hub identity when the hub entry is removed.

        The next entry to set up then reserves the hub itself, so an
        install which removes its hub starts polling under a new one.
        """
        if self._hub_entry_id == entry.entry_id:
            self._hub_entry_id = None
