"""The units the Electra Smart integration has seen report the Shabat flag."""

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .coordinator import ElectraSmartConfigEntry

# The key the units seen to report the flag are kept under.
ATTR_MACS = "macs"
STORAGE_VERSION = 1
# The record changes once per unit, so the write is not worth doing on the spot.
SAVE_DELAY = 5


class ElectraShabatStore:
    """The units that have been seen to report the Shabat flag.

    A unit does not lose the flag it reported, so it is kept rather than learned
    again from one poll. Neither of Home Assistant's own records can hold it:
    the entity registry cannot tell a unit that reports the flag from one that
    was merely advertised it - the version before this one offered the preset to
    every unit - and stored restore state is dropped for an entity that has not
    been added for a week.
    """

    def __init__(self, hass: HomeAssistant, entry: ElectraSmartConfigEntry) -> None:
        """Initialize the record kept for one config entry."""
        self._store = Store[dict[str, list[str]]](
            hass, STORAGE_VERSION, f"{DOMAIN}.shabat.{entry.entry_id}", owner=entry
        )
        self._macs: set[str] = set()

    async def async_load(self) -> None:
        """Load the units that have been seen to report the flag."""
        if (data := await self._store.async_load()) is not None:
            self._macs = set(data[ATTR_MACS])

    async def async_remove(self) -> None:
        """Remove the record of an entry that is being deleted."""
        self._macs.clear()
        await self._store.async_remove()

    @callback
    def reports(self, mac: str) -> bool:
        """Return whether the unit has been seen to report the flag."""
        return mac in self._macs

    @callback
    def remember(self, mac: str) -> None:
        """Remember that the unit reported the flag."""
        if mac in self._macs:
            return
        self._macs.add(mac)
        self._store.async_delay_save(self._as_dict, SAVE_DELAY)

    @callback
    def _as_dict(self) -> dict[str, list[str]]:
        """Return what is kept on disk."""
        return {ATTR_MACS: sorted(self._macs)}
