"""Base entities for HTML5 integration."""

from typing import NotRequired, TypedDict, override

from aiohttp import ClientSession

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DATA_REGISTRATIONS,
    DOMAIN,
    REGISTRATIONS_FILE,
    SIGNAL_REGISTRATION_UPDATED,
)


class Keys(TypedDict):
    """Types for keys."""

    p256dh: str
    auth: str


class Subscription(TypedDict):
    """Types for subscription."""

    endpoint: str
    expirationTime: int | None
    keys: Keys


class Registration(TypedDict):
    """Types for registration."""

    subscription: Subscription
    browser: str
    name: NotRequired[str]


class HTML5Entity(Entity):
    """Base entity for HTML5 integration."""

    _attr_has_entity_name = True
    _attr_name = None
    _key: str

    def __init__(
        self,
        config_entry: ConfigEntry,
        target: str,
        registrations: dict[str, Registration],
        session: ClientSession,
        json_path: str,
    ) -> None:
        """Initialize the entity."""
        self.config_entry = config_entry
        self.target = target
        self.registrations = registrations
        self.session = session
        self.json_path = json_path

        self._attr_unique_id = f"{config_entry.entry_id}_{target}_{self._key}"
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            name=target,
            model=self.registration["browser"].capitalize(),
            identifiers={(DOMAIN, f"{config_entry.entry_id}_{target}")},
        )

    @property
    def registration(self) -> Registration:
        """Return the current registration for this target."""
        return self.registrations[self.target]

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        return super().available and self.target in self.registrations

    @override
    async def async_added_to_hass(self) -> None:
        """Follow changes to the registration."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_REGISTRATION_UPDATED,
                self._async_registration_updated,
            )
        )

    @callback
    def _async_registration_updated(self, target: str) -> None:
        """Update availability when this target's registration changes."""
        if target == self.target:
            self.async_write_ha_state()


@callback
def async_setup_html5_entities(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    entity_class: type[HTML5Entity],
) -> None:
    """Add entities for each registration, including those made later."""
    registrations = hass.data[DATA_REGISTRATIONS]
    json_path = hass.config.path(REGISTRATIONS_FILE)
    session = async_get_clientsession(hass)
    added: set[str] = set()

    @callback
    def async_add_new(*targets: str) -> None:
        if config_entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS:
            # The platforms are already reset. The next setup finds the new
            # registration in the file.
            return
        new = [t for t in targets if t in registrations and t not in added]
        added.update(new)
        async_add_entities(
            entity_class(config_entry, target, registrations, session, json_path)
            for target in new
        )

    async_add_new(*registrations)
    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_REGISTRATION_UPDATED, async_add_new)
    )
