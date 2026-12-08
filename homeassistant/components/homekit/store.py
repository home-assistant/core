"""Storage of how Apple Home shares entities across bridges."""

from dataclasses import dataclass, field
from typing import TypedDict

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN, MANAGEMENT_AUTO

STORAGE_KEY = f"{DOMAIN}.apple_home"
STORAGE_VERSION = 1
SAVE_DELAY = 1


class StoredData(TypedDict):
    """Stored data of Apple Home."""

    management: str
    main_bridge: str | None
    bridges: dict[str, list[str]]
    imported_yaml: list[str]


@dataclass(slots=True)
class AppleHomeData:
    """How Apple Home shares entities.

    The rules of a bridge live in its config entry; this holds what spans
    the bridges.
    """

    management: str = MANAGEMENT_AUTO
    main_bridge: str | None = None
    # The entities each bridge shares, in the order they were added, which
    # is how they fill the bridge
    bridges: dict[str, list[str]] = field(default_factory=dict)
    # The YAML bridges imported once, by name and port, also after their
    # entry is deleted
    imported_yaml: set[str] = field(default_factory=set)

    @classmethod
    def from_stored(cls, data: StoredData) -> AppleHomeData:
        """Create the data from storage."""
        return cls(
            management=data["management"],
            main_bridge=data["main_bridge"],
            bridges={
                entry_id: list(entities)
                for entry_id, entities in data["bridges"].items()
            },
            imported_yaml=set(data["imported_yaml"]),
        )

    def as_stored(self) -> StoredData:
        """Return the data for storage."""
        return {
            "management": self.management,
            "main_bridge": self.main_bridge,
            "bridges": {
                entry_id: list(entities) for entry_id, entities in self.bridges.items()
            },
            "imported_yaml": sorted(self.imported_yaml),
        }


class AppleHomeStore:
    """Load and save the Apple Home data."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the store."""
        self._store: Store[StoredData] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.data = AppleHomeData()
        self.loaded_from_disk = False

    async def async_load(self) -> None:
        """Load the data, if it was saved before."""
        if (stored := await self._store.async_load()) is not None:
            self.data = AppleHomeData.from_stored(stored)
            self.loaded_from_disk = True

    def async_schedule_save(self) -> None:
        """Save the data soon."""
        self._store.async_delay_save(self.data.as_stored, SAVE_DELAY)
