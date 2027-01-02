"""Control which entities are exposed to voice assistants."""

import asyncio
from collections.abc import Callable, Mapping
import dataclasses
from datetime import datetime, timedelta
from itertools import chain
import time
from typing import Any, NotRequired, TypedDict

import probatio

from homeassistant.components import websocket_api
from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN, SensorDeviceClass
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, MATCH_ALL
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
    split_entity_id,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import get_device_class
from homeassistant.helpers.event import (
    async_track_state_added_domain,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util.read_only_dict import ReadOnlyDict

from .const import DATA_EXPOSED_ENTITIES, DOMAIN

KNOWN_ASSISTANTS = (
    "cloud.alexa",
    "cloud.google_assistant",
    "conversation",
    "google_assistant",
)

STORAGE_KEY = f"{DOMAIN}.exposed_entities"
STORAGE_VERSION = 1

SAVE_DELAY = 10

# Legacy records are purged once their entity has been missing for the whole
# purge interval, mirroring the entity registry's orphan cleanup.
LEGACY_ENTITY_SWEEP_INTERVAL = timedelta(hours=24)
LEGACY_ENTITY_PURGE_INTERVAL = timedelta(days=30)
# Entities processed per sweep chunk before yielding to the event loop.
LEGACY_ENTITY_SWEEP_CHUNK_SIZE = 1000

DEFAULT_EXPOSED_DOMAINS = {
    "climate",
    "cover",
    "fan",
    "humidifier",
    "light",
    "media_player",
    "scene",
    "switch",
    "todo",
    "vacuum",
    "water_heater",
}

DEFAULT_EXPOSED_BINARY_SENSOR_DEVICE_CLASSES = {
    BinarySensorDeviceClass.DOOR,
    BinarySensorDeviceClass.GARAGE_DOOR,
    BinarySensorDeviceClass.LOCK,
    BinarySensorDeviceClass.MOTION,
    BinarySensorDeviceClass.OPENING,
    BinarySensorDeviceClass.PRESENCE,
    BinarySensorDeviceClass.WINDOW,
}

DEFAULT_EXPOSED_SENSOR_DEVICE_CLASSES = {
    SensorDeviceClass.AQI,
    SensorDeviceClass.CO,
    SensorDeviceClass.CO2,
    SensorDeviceClass.HUMIDITY,
    SensorDeviceClass.PM10,
    SensorDeviceClass.PM25,
    SensorDeviceClass.TEMPERATURE,
    SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS,
}

DEFAULT_EXPOSED_ASSISTANT = {
    "conversation": True,
}


@dataclasses.dataclass(frozen=True)
class AssistantPreferences:
    """Preferences for an assistant."""

    expose_new: bool

    def to_json(self) -> dict[str, Any]:
        """Return a JSON serializable representation for storage."""
        return {"expose_new": self.expose_new}


@dataclasses.dataclass(frozen=True)
class ExposedEntity:
    """An exposed entity without a unique_id."""

    assistants: dict[str, dict[str, Any]]
    # Unix time the entity's state was first seen missing; None while it has one.
    orphaned_since: int | None = None

    def to_json(self) -> dict[str, Any]:
        """Return a JSON serializable representation for storage."""
        # orphaned_since is stored in the top-level "orphaned" map, since older
        # cores fail on unknown record keys after a downgrade.
        return {"assistants": self.assistants}


class SerializedExposedEntities(TypedDict):
    """Serialized exposed entities storage storage collection."""

    assistants: dict[str, dict[str, Any]]
    exposed_entities: dict[str, dict[str, Any]]
    # Optional, to avoid a version bump that rewrites the store at load.
    orphaned: NotRequired[dict[str, int]]


class ExposedEntities:
    """Control assistant settings.

    Settings for entities without a unique_id are stored in the store.
    Settings for entities with a unique_id are stored in the entity registry.
    """

    _assistants: dict[str, AssistantPreferences]
    entities: dict[str, ExposedEntity]

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize."""
        self._hass = hass
        self._listeners: dict[str, list[Callable[[], None]]] = {}
        self.locked_entities: dict[str, dict[str, bool]] = {}
        self._store: Store[SerializedExposedEntities] = Store(
            hass,
            STORAGE_VERSION,
            STORAGE_KEY,
            serialize_in_event_loop=False,
            owner=DOMAIN,
        )

    async def async_initialize(self) -> None:
        """Finish initializing."""
        websocket_api.async_register_command(self._hass, ws_expose_entity)
        websocket_api.async_register_command(self._hass, ws_expose_new_entities_get)
        websocket_api.async_register_command(self._hass, ws_expose_new_entities_set)
        websocket_api.async_register_command(self._hass, ws_list_exposed_entities)
        await self._async_load_data()

        async_track_state_added_domain(
            self._hass, MATCH_ALL, self._async_state_added_listener
        )

        # Most entities are missing in these modes, so a sweep would orphan them.
        if self._hass.config.recovery_mode or self._hass.config.safe_mode:
            return

        # Sweep once at startup too: the interval timer first fires a full
        # interval after setup, so installs restarted more often would never sweep.
        @callback
        def _on_homeassistant_started(_event: Event) -> None:
            """Run one sweep at startup."""
            self._hass.async_create_background_task(
                self._async_purge_stale_legacy_entities(),
                "exposed_entities_startup_sweep",
            )

        self._hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STARTED, _on_homeassistant_started
        )

        async_track_time_interval(
            self._hass,
            self._async_purge_stale_legacy_entities,
            LEGACY_ENTITY_SWEEP_INTERVAL,
            cancel_on_shutdown=True,
        )

    @callback
    def async_listen_entity_updates(
        self, assistant: str, listener: Callable[[], None]
    ) -> CALLBACK_TYPE:
        """Listen for updates to entity expose settings."""

        def unsubscribe() -> None:
            """Stop listening to entity updates."""
            self._listeners[assistant].remove(listener)

        self._listeners.setdefault(assistant, []).append(listener)

        return unsubscribe

    @callback
    def async_set_entity_locked(
        self, assistant: str, entity_id: str, should_expose: bool | None
    ) -> None:
        """Set an entity's exposure from an external source, such as YAML.

        The value is kept in memory only, never persisted: it disappears,
        handing control back to the UI-driven store, as soon as the source
        stops providing it, including across a restart. Changes made
        through the websocket API are rejected while an entity is locked.

        Pass should_expose=None to release the entity back to the UI.
        """
        locked = self.locked_entities.get(entity_id, {})
        if locked.get(assistant) == should_expose:
            return

        if should_expose is None:
            del locked[assistant]
            if not locked:
                del self.locked_entities[entity_id]
        else:
            locked[assistant] = should_expose
            self.locked_entities[entity_id] = locked

        for listener in self._listeners.get(assistant, []):
            listener()

    @callback
    def async_get_entity_locked(self, assistant: str, entity_id: str) -> bool | None:
        """Return the locked exposure value for an entity, or None if unlocked."""
        return self.locked_entities.get(entity_id, {}).get(assistant)

    @callback
    def async_set_assistant_option(
        self, assistant: str, entity_id: str, key: str, value: Any
    ) -> None:
        """Set an option for an assistant.

        Notify listeners if expose flag was changed.
        """
        entity_registry = er.async_get(self._hass)
        if not (registry_entry := entity_registry.async_get(entity_id)):
            self._async_set_legacy_assistant_option(assistant, entity_id, key, value)
            return

        assistant_options: ReadOnlyDict[str, Any] | dict[str, Any]
        if (
            assistant_options := registry_entry.options.get(assistant, {})
        ) and assistant_options.get(key) == value:
            return

        assistant_options = assistant_options | {key: value}
        entity_registry.async_update_entity_options(
            entity_id, assistant, assistant_options
        )
        for listener in self._listeners.get(assistant, []):
            listener()

    def _async_set_legacy_assistant_option(
        self, assistant: str, entity_id: str, key: str, value: Any
    ) -> None:
        """Set an option for an assistant.

        Notify listeners if expose flag was changed.
        """
        if (
            (exposed_entity := self.entities.get(entity_id))
            and (assistant_options := exposed_entity.assistants.get(assistant, {}))
            and assistant_options.get(key) == value
        ):
            return

        if exposed_entity:
            new_exposed_entity = self._update_exposed_entity(
                assistant, entity_id, key, value
            )
        else:
            new_exposed_entity = self._new_exposed_entity(assistant, key, value)
        self.entities[entity_id] = new_exposed_entity
        self._async_schedule_save()
        for listener in self._listeners.get(assistant, []):
            listener()

    @callback
    def _async_state_added_listener(self, event: Event[EventStateChangedData]) -> None:
        """Clear orphan tracking when a legacy entity's state reappears."""
        # Done in real time: a sweep alone can't tell "missing the whole time"
        # from "came back and went missing again" between two passes.
        entity_id = event.data["entity_id"]
        if (
            exposed_entity := self.entities.get(entity_id)
        ) is not None and exposed_entity.orphaned_since is not None:
            self.entities[entity_id] = dataclasses.replace(
                exposed_entity, orphaned_since=None
            )
            self._async_schedule_save()

    async def _async_purge_stale_legacy_entities(
        self, _now: datetime | None = None
    ) -> None:
        """Purge legacy entries that are long-orphaned or shadowed by the registry."""
        entity_registry = er.async_get(self._hass)
        now = int(time.time())
        purge_after = LEGACY_ENTITY_PURGE_INTERVAL.total_seconds()
        entity_ids = list(self.entities)
        purged_assistants: set[str] = set()

        for i in range(0, len(entity_ids), LEGACY_ENTITY_SWEEP_CHUNK_SIZE):
            changed = False
            for entity_id in entity_ids[i : i + LEGACY_ENTITY_SWEEP_CHUNK_SIZE]:
                if (exposed_entity := self.entities.get(entity_id)) is None:
                    continue

                # Registry options take precedence, so the legacy record is dead.
                if entity_registry.async_is_registered(entity_id):
                    del self.entities[entity_id]
                    purged_assistants.update(exposed_entity.assistants)
                    changed = True
                    continue

                if self._hass.states.get(entity_id) is not None:
                    if exposed_entity.orphaned_since is not None:
                        self.entities[entity_id] = dataclasses.replace(
                            exposed_entity, orphaned_since=None
                        )
                        changed = True
                    continue

                if exposed_entity.orphaned_since is None:
                    self.entities[entity_id] = dataclasses.replace(
                        exposed_entity, orphaned_since=now
                    )
                    changed = True
                elif now - exposed_entity.orphaned_since >= purge_after:
                    del self.entities[entity_id]
                    purged_assistants.update(exposed_entity.assistants)
                    changed = True

            # Save per chunk so a sweep cancelled at shutdown keeps its progress;
            # async_delay_save debounces, so this is one write per pass in practice.
            if changed:
                self._async_schedule_save()

            await asyncio.sleep(0)

        # Notify once per pass, since listeners resync on every call. A sweep
        # cancelled at shutdown drops the notification.
        for assistant in purged_assistants:
            for listener in self._listeners.get(assistant, []):
                listener()

    @callback
    def async_get_expose_new_entities(self, assistant: str) -> bool:
        """Check if new entities are exposed to an assistant."""
        if prefs := self._assistants.get(assistant):
            return prefs.expose_new
        return DEFAULT_EXPOSED_ASSISTANT.get(assistant, False)

    @callback
    def async_set_expose_new_entities(self, assistant: str, expose_new: bool) -> None:
        """Enable an assistant to expose new entities."""
        self._assistants[assistant] = AssistantPreferences(expose_new=expose_new)
        self._async_schedule_save()

    @callback
    def async_get_assistant_settings(
        self, assistant: str
    ) -> dict[str, Mapping[str, Any]]:
        """Get all entity expose settings for an assistant."""
        entity_registry = er.async_get(self._hass)
        result: dict[str, Mapping[str, Any]] = {}

        options: Mapping | None
        for entity_id, exposed_entity in self.entities.items():
            if options := exposed_entity.assistants.get(assistant):
                result[entity_id] = options

        for entity_id, entry in entity_registry.entities.items():
            if options := entry.options.get(assistant):
                result[entity_id] = options

        return result

    @callback
    def async_get_entity_settings(self, entity_id: str) -> dict[str, Mapping[str, Any]]:
        """Get assistant expose settings for an entity."""
        entity_registry = er.async_get(self._hass)
        result: dict[str, Mapping[str, Any]] = {}

        assistant_settings: Mapping
        if registry_entry := entity_registry.async_get(entity_id):
            assistant_settings = registry_entry.options
        elif exposed_entity := self.entities.get(entity_id):
            assistant_settings = exposed_entity.assistants
        else:
            raise HomeAssistantError("Unknown entity")

        for assistant in KNOWN_ASSISTANTS:
            if options := assistant_settings.get(assistant):
                result[assistant] = options

        return result

    @callback
    def async_should_expose(self, assistant: str, entity_id: str) -> bool:
        """Return True if an entity should be exposed to an assistant."""
        should_expose: bool

        locked = self.async_get_entity_locked(assistant, entity_id)
        if locked is not None:
            return locked

        entity_registry = er.async_get(self._hass)
        if not (registry_entry := entity_registry.async_get(entity_id)):
            return self._async_should_expose_legacy_entity(assistant, entity_id)
        if assistant in registry_entry.options:
            if "should_expose" in registry_entry.options[assistant]:
                should_expose = registry_entry.options[assistant]["should_expose"]
                return should_expose  # type: ignore[no-any-return]

        should_expose = self._default_should_expose(
            assistant, entity_id, registry_entry
        )

        assistant_options: ReadOnlyDict[str, Any] | dict[str, Any]
        assistant_options = registry_entry.options.get(assistant, {})
        assistant_options = assistant_options | {"should_expose": should_expose}
        entity_registry.async_update_entity_options(
            entity_id, assistant, assistant_options
        )

        return should_expose

    def _async_should_expose_legacy_entity(
        self, assistant: str, entity_id: str
    ) -> bool:
        """Return True if an entity should be exposed to an assistant."""
        should_expose: bool

        if (
            exposed_entity := self.entities.get(entity_id)
        ) and assistant in exposed_entity.assistants:
            if "should_expose" in exposed_entity.assistants[assistant]:
                should_expose = exposed_entity.assistants[assistant]["should_expose"]
                return should_expose  # type: ignore[no-any-return]

        should_expose = self._default_should_expose(assistant, entity_id, None)

        if exposed_entity:
            new_exposed_entity = self._update_exposed_entity(
                assistant, entity_id, "should_expose", should_expose
            )
        else:
            new_exposed_entity = self._new_exposed_entity(
                assistant, "should_expose", should_expose
            )
        self.entities[entity_id] = new_exposed_entity
        self._async_schedule_save()

        return should_expose

    @callback
    def async_get_should_expose(self, assistant: str, entity_id: str) -> bool:
        """Return True if an entity is exposed to an assistant.

        Unlike async_should_expose, this does not store the default value.
        """
        registry_entry = er.async_get(self._hass).async_get(entity_id)
        if registry_entry:
            assistant_settings: Mapping[str, Any] = registry_entry.options
        elif exposed_entity := self.entities.get(entity_id):
            assistant_settings = exposed_entity.assistants
        else:
            assistant_settings = {}

        should_expose: bool | None = assistant_settings.get(assistant, {}).get(
            "should_expose"
        )
        if should_expose is not None:
            return should_expose
        return self._default_should_expose(assistant, entity_id, registry_entry)

    def _default_should_expose(
        self, assistant: str, entity_id: str, registry_entry: er.RegistryEntry | None
    ) -> bool:
        """Return True if an entity without a stored setting should be exposed."""
        if self.async_get_expose_new_entities(assistant):
            return self._is_default_exposed(entity_id, registry_entry)
        return False

    def _is_default_exposed(
        self, entity_id: str, registry_entry: er.RegistryEntry | None
    ) -> bool:
        """Return True if an entity is exposed by default."""
        if registry_entry and (
            registry_entry.entity_category is not None
            or registry_entry.hidden_by is not None
        ):
            return False

        domain = split_entity_id(entity_id)[0]
        if domain in DEFAULT_EXPOSED_DOMAINS:
            return True

        try:
            device_class = get_device_class(self._hass, entity_id)
        except HomeAssistantError:
            # The entity no longer exists
            return False
        if (
            domain == BINARY_SENSOR_DOMAIN
            and device_class in DEFAULT_EXPOSED_BINARY_SENSOR_DEVICE_CLASSES
        ):
            return True

        if (
            domain == SENSOR_DOMAIN
            and device_class in DEFAULT_EXPOSED_SENSOR_DEVICE_CLASSES
        ):
            return True

        return False

    def _update_exposed_entity(
        self, assistant: str, entity_id: str, key: str, value: Any
    ) -> ExposedEntity:
        """Update an exposed entity."""
        entity = self.entities[entity_id]
        assistants = dict(entity.assistants)
        old_settings = assistants.get(assistant, {})
        assistants[assistant] = old_settings | {key: value}
        return dataclasses.replace(entity, assistants=assistants)

    def _new_exposed_entity(
        self, assistant: str, key: str, value: Any
    ) -> ExposedEntity:
        """Create a new exposed entity."""
        return ExposedEntity(
            assistants={assistant: {key: value}},
        )

    async def _async_load_data(self) -> SerializedExposedEntities | None:
        """Load from the store."""
        data = await self._store.async_load()

        assistants: dict[str, AssistantPreferences] = {}
        exposed_entities: dict[str, ExposedEntity] = {}

        if data:
            for domain, preferences in data["assistants"].items():
                assistants[domain] = AssistantPreferences(**preferences)

        if data and "exposed_entities" in data:
            orphaned = data.get("orphaned") or {}
            for entity_id, preferences in data["exposed_entities"].items():
                exposed_entities[entity_id] = ExposedEntity(
                    **preferences, orphaned_since=orphaned.get(entity_id)
                )

        self._assistants = assistants
        self.entities = exposed_entities

        return data

    @callback
    def _async_schedule_save(self) -> None:
        """Schedule saving the preferences."""
        self._store.async_delay_save(self._data_to_save, SAVE_DELAY)

    def _data_to_save(self) -> SerializedExposedEntities:
        """Return JSON-compatible date for storing to file."""
        # Intermediate lists: Store calls this from an executor thread.
        assistants = list(self._assistants.items())
        entities = list(self.entities.items())
        data: SerializedExposedEntities = {
            "assistants": {
                domain: preferences.to_json() for domain, preferences in assistants
            },
            "exposed_entities": {
                entity_id: entity.to_json() for entity_id, entity in entities
            },
        }
        if orphaned := {
            entity_id: entity.orphaned_since
            for entity_id, entity in entities
            if entity.orphaned_since is not None
        }:
            data["orphaned"] = orphaned
        return data


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homeassistant/expose_entity",
        probatio.Required("assistants"): [probatio.In(KNOWN_ASSISTANTS)],
        probatio.Required("entity_ids"): [str],
        probatio.Required("should_expose"): bool,
    }
)
def ws_expose_entity(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Expose an entity to an assistant."""
    entity_ids: list[str] = msg["entity_ids"]
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    should_expose: bool = msg["should_expose"]
    changed_entity_ids: list[str] = []

    for entity_id in entity_ids:
        for assistant in msg["assistants"]:
            locked = exposed_entities.async_get_entity_locked(assistant, entity_id)
            if locked is not None:
                connection.send_error(
                    msg["id"],
                    websocket_api.ERR_NOT_ALLOWED,
                    f"{entity_id} exposure to {assistant} is controlled outside "
                    "the UI and cannot be changed here",
                )
                return

    for entity_id in entity_ids:
        changed = False
        for assistant in msg["assistants"]:
            if (
                exposed_entities.async_get_should_expose(assistant, entity_id)
                != should_expose
            ):
                changed = True
            async_expose_entity(hass, assistant, entity_id, should_expose)
        if changed:
            changed_entity_ids.append(entity_id)
    connection.send_result(msg["id"], {"changed_entity_ids": changed_entity_ids})


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homeassistant/expose_entity/list",
    }
)
def ws_list_exposed_entities(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """List entities which are exposed to assistants."""
    result: dict[str, Any] = {}
    locked_entities: dict[str, Any] = {}

    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    entity_registry = er.async_get(hass)
    for entity_id in chain(exposed_entities.entities, entity_registry.entities):
        exposed_to = {}
        entity_settings = async_get_entity_settings(hass, entity_id)
        for assistant, settings in entity_settings.items():
            if "should_expose" not in settings or not settings["should_expose"]:
                continue
            exposed_to[assistant] = True
        if not exposed_to:
            continue
        result[entity_id] = exposed_to

    # Locked (YAML-controlled) entities override
    for entity_id, locked in exposed_entities.locked_entities.items():
        exposed_to = result.setdefault(entity_id, {})
        for assistant, should_expose in locked.items():
            if should_expose:
                exposed_to[assistant] = True
            else:
                exposed_to.pop(assistant, None)
        if not exposed_to:
            del result[entity_id]

        locked_entities[entity_id] = dict.fromkeys(locked, True)

    connection.send_result(
        msg["id"], {"exposed_entities": result, "locked_entities": locked_entities}
    )


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homeassistant/expose_new_entities/get",
        probatio.Required("assistant"): probatio.In(KNOWN_ASSISTANTS),
    }
)
def ws_expose_new_entities_get(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Check if new entities are exposed to an assistant."""
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    expose_new = exposed_entities.async_get_expose_new_entities(msg["assistant"])
    connection.send_result(msg["id"], {"expose_new": expose_new})


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homeassistant/expose_new_entities/set",
        probatio.Required("assistant"): probatio.In(KNOWN_ASSISTANTS),
        probatio.Required("expose_new"): bool,
    }
)
def ws_expose_new_entities_set(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Expose new entities to an assistant."""
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    exposed_entities.async_set_expose_new_entities(msg["assistant"], msg["expose_new"])
    connection.send_result(msg["id"])


@callback
def async_listen_entity_updates(
    hass: HomeAssistant, assistant: str, listener: Callable[[], None]
) -> CALLBACK_TYPE:
    """Listen for updates to entity expose settings."""
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    return exposed_entities.async_listen_entity_updates(assistant, listener)


@callback
def async_set_entity_locked(
    hass: HomeAssistant, assistant: str, entity_id: str, should_expose: bool | None
) -> None:
    """Set an entity's exposure from an external source, such as YAML."""
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    exposed_entities.async_set_entity_locked(assistant, entity_id, should_expose)


@callback
def async_get_locked_entity_ids(hass: HomeAssistant, assistant: str) -> set[str]:
    """Return the IDs of entities with locked exposure for an assistant."""
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    return {
        entity_id
        for entity_id, locked in exposed_entities.locked_entities.items()
        if assistant in locked
    }


@callback
def async_get_assistant_settings(
    hass: HomeAssistant, assistant: str
) -> dict[str, Mapping[str, Any]]:
    """Get all entity expose settings for an assistant."""
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    return exposed_entities.async_get_assistant_settings(assistant)


@callback
def async_get_entity_settings(
    hass: HomeAssistant, entity_id: str
) -> dict[str, Mapping[str, Any]]:
    """Get assistant expose settings for an entity."""
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    return exposed_entities.async_get_entity_settings(entity_id)


@callback
def async_expose_entity(
    hass: HomeAssistant,
    assistant: str,
    entity_id: str,
    should_expose: bool,
) -> None:
    """Get assistant expose settings for an entity."""
    async_set_assistant_option(
        hass, assistant, entity_id, "should_expose", should_expose
    )


@callback
def async_should_expose(hass: HomeAssistant, assistant: str, entity_id: str) -> bool:
    """Return True if an entity should be exposed to an assistant."""
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    return exposed_entities.async_should_expose(assistant, entity_id)


@callback
def async_set_assistant_option(
    hass: HomeAssistant, assistant: str, entity_id: str, option: str, value: Any
) -> None:
    """Set an option for an assistant.

    Notify listeners if expose flag was changed.
    """
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    exposed_entities.async_set_assistant_option(assistant, entity_id, option, value)
