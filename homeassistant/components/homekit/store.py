"""Storage of how Apple Home shares entities across bridges."""

from dataclasses import dataclass, field
from typing import Any, TypedDict

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN, MANAGEMENT_AUTO
from .rules import Rules

STORAGE_KEY = f"{DOMAIN}.apple_home"
STORAGE_VERSION = 1
SAVE_DELAY = 1


class StoredData(TypedDict):
    """Stored data of Apple Home."""

    management: str
    rules: dict[str, Any]
    main_bridge: str | None
    bridges: dict[str, list[str]]
    entity_config: dict[str, dict[str, Any]]
    entity_config_overrides: dict[str, dict[str, dict[str, Any]]]
    paused: bool
    dismissed_suggestions: list[str]
    known_suggestions: list[str] | None
    new_accessories: list[str]
    pending_moves: list[str]
    imported_yaml: list[str]


@dataclass(slots=True)
class AppleHomeData:
    """How Apple Home shares entities.

    The rules of a bridge live in its config entry, used while the user
    manages the bridges; this holds what spans the bridges.
    """

    management: str = MANAGEMENT_AUTO
    # The rules of Apple Home while Home Assistant manages the bridges
    rules: Rules = field(default_factory=Rules)
    main_bridge: str | None = None
    # The entities each bridge shares, in the order they were added, which
    # is how they fill the bridge
    bridges: dict[str, list[str]] = field(default_factory=dict)
    # The HomeKit options of each entity, wherever it is shared
    entity_config: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Options of an entity a bridge or accessory had of its own before Apple
    # Home, kept until the user picks one set in a repair
    entity_config_overrides: dict[str, dict[str, dict[str, Any]]] = field(
        default_factory=dict
    )
    # Whether Apple Home is switched off, which stops every bridge and accessory
    paused: bool = False
    dismissed_suggestions: set[str] = field(default_factory=set)
    # TVs, cameras and locks seen before; None until Apple Home first looked
    known_suggestions: set[str] | None = None
    # New ones that wait for the user in a repair
    new_accessories: list[str] = field(default_factory=list)
    # Accessories whose entity leaves its bridges once they run
    pending_moves: set[str] = field(default_factory=set)
    # The YAML bridges imported once, by name and port, also after their
    # entry is deleted
    imported_yaml: set[str] = field(default_factory=set)

    @classmethod
    def from_stored(cls, data: StoredData) -> AppleHomeData:
        """Create the data from storage."""
        return cls(
            management=data["management"],
            rules=Rules.from_dict(data["rules"]),
            main_bridge=data["main_bridge"],
            bridges={
                entry_id: list(entities)
                for entry_id, entities in data["bridges"].items()
            },
            entity_config=data["entity_config"],
            entity_config_overrides=data["entity_config_overrides"],
            paused=data["paused"],
            dismissed_suggestions=set(data["dismissed_suggestions"]),
            known_suggestions=set(known)
            if (known := data["known_suggestions"]) is not None
            else None,
            new_accessories=list(data["new_accessories"]),
            pending_moves=set(data["pending_moves"]),
            imported_yaml=set(data["imported_yaml"]),
        )

    def as_stored(self) -> StoredData:
        """Return the data for storage."""
        return {
            "management": self.management,
            "rules": self.rules.as_dict(),
            "main_bridge": self.main_bridge,
            "bridges": {
                entry_id: list(entities) for entry_id, entities in self.bridges.items()
            },
            "entity_config": self.entity_config,
            "entity_config_overrides": self.entity_config_overrides,
            "paused": self.paused,
            "dismissed_suggestions": sorted(self.dismissed_suggestions),
            "known_suggestions": sorted(self.known_suggestions)
            if self.known_suggestions is not None
            else None,
            "new_accessories": list(self.new_accessories),
            "pending_moves": sorted(self.pending_moves),
            "imported_yaml": sorted(self.imported_yaml),
        }


class AppleHomeStore:
    """Load and save the Apple Home data."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the store."""
        # Entity options can hold lock codes and camera credentials
        self._store: Store[StoredData] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY, private=True
        )
        self.data = AppleHomeData()
        self.loaded_from_disk = False

    async def async_load(self) -> None:
        """Load the data, if it was saved before."""
        if (stored := await self._store.async_load()) is not None:
            self.data = AppleHomeData.from_stored(stored)
            self.loaded_from_disk = True

    async def async_save(self) -> None:
        """Save the data now."""
        await self._store.async_save(self.data.as_stored())

    def async_schedule_save(self) -> None:
        """Save the data soon."""
        self._store.async_delay_save(self.data.as_stored, SAVE_DELAY)
