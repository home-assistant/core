"""Models for the HomeKit component."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import (
    CONF_HOMEKIT_MODE,
    DEFAULT_HOMEKIT_MODE,
    HOMEKIT_MODE_ACCESSORY,
    STATUS_RUNNING,
)

if TYPE_CHECKING:
    from . import HomeKit

type HomeKitConfigEntry = ConfigEntry[HomeKitEntryData]


def entry_config(entry: HomeKitConfigEntry) -> dict[str, Any]:
    """Return the data and options of an entry in one dict."""
    return {**entry.data, **entry.options}


def entry_is_accessory(entry: HomeKitConfigEntry) -> bool:
    """Return if an entry pairs a single entity."""
    mode: str = entry_config(entry).get(CONF_HOMEKIT_MODE, DEFAULT_HOMEKIT_MODE)
    return mode == HOMEKIT_MODE_ACCESSORY


class _ReasonError(HomeAssistantError):
    """An error the Apple Home page shows by its reason."""

    def __init__(self, reason: str) -> None:
        """Keep why, as an error code for the Apple Home page."""
        super().__init__(reason)
        self.reason = reason


class EntryNotCreated(_ReasonError):
    """The bridge or accessory entry an action needs could not be created."""


class ChangeNotApplied(_ReasonError):
    """A change the user confirmed was not applied, as what it does changed."""


@dataclass
class HomeKitEntryData:
    """Class to hold HomeKit data."""

    homekit: HomeKit
    pairing_qr: bytes | None = None
    pairing_qr_secret: str | None = None
    # The entry's settings as the bridge runs them, to tell what an update changed
    saved_config: dict[str, Any] = field(default_factory=dict)

    def setup_code(self) -> str | None:
        """Return the code to pair with, once the bridge has started."""
        if (driver := self.homekit.driver) is None:
            return None
        pincode: bytes = driver.state.pincode
        return pincode.decode()

    def pairing_qr_url(self, entry_id: str) -> str | None:
        """Return the URL of the pairing QR code, once the bridge made one."""
        if self.pairing_qr_secret is None:
            return None
        return f"/api/homekit/pairingqr?{entry_id}-{self.pairing_qr_secret}"


def loaded_entry_data(hass: HomeAssistant, entry_id: str) -> HomeKitEntryData | None:
    """Return the runtime data of a bridge or accessory that is loaded."""
    entry: HomeKitConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        return None
    return entry.runtime_data


def entry_homekit_data(hass: HomeAssistant, entry_id: str) -> HomeKitEntryData | None:
    """Return the runtime data of a bridge or accessory that is set up.

    Its HomeKit can start before its entry counts as loaded, and tells
    its status itself.
    """
    entry = hass.config_entries.async_get_entry(entry_id)
    return getattr(entry, "runtime_data", None)


def entry_is_paired(hass: HomeAssistant, entry_id: str) -> bool:
    """Return if a set up bridge or accessory is paired."""
    return bool(
        (entry_data := entry_homekit_data(hass, entry_id))
        and (driver := entry_data.homekit.driver)
        and driver.state.paired
    )


def running_entry_data(hass: HomeAssistant, entry_id: str) -> HomeKitEntryData | None:
    """Return the runtime data of a bridge or accessory that runs."""
    if (
        entry_data := entry_homekit_data(hass, entry_id)
    ) and entry_data.homekit.status == STATUS_RUNNING:
        return entry_data
    return None
