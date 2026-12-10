"""HTTP views to interact with the entity registry."""

from collections.abc import Iterable
import logging
from typing import Any

import probatio

from homeassistant import config_entries
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api import ERR_NOT_FOUND, require_admin
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.helpers.entityfilter import (
    INCLUDE_EXCLUDE_BASE_FILTER_SCHEMA,
    convert_include_exclude_filter,
)
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.typing import Undefined

_LOGGER = logging.getLogger(__name__)


@callback
def async_setup(hass: HomeAssistant) -> bool:
    """Enable the Entity Registry views."""

    websocket_api.async_register_command(hass, websocket_get_automatic_entity_ids)
    websocket_api.async_register_command(hass, websocket_get_entities)
    websocket_api.async_register_command(hass, websocket_get_entity)
    websocket_api.async_register_command(hass, websocket_list_entities_for_display)
    websocket_api.async_register_command(hass, websocket_list_entities)
    websocket_api.async_register_command(hass, websocket_remove_entity)
    websocket_api.async_register_command(hass, websocket_subscribe_entities)
    websocket_api.async_register_command(hass, websocket_update_entity)
    websocket_api.async_register_command(hass, websocket_get_settings)
    websocket_api.async_register_command(hass, websocket_update_settings)
    return True


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/entity_registry/list",
        probatio.Optional("entity_ids"): cv.entity_ids,
        probatio.Optional("device_ids"): [str],
        probatio.Optional("config_entry_ids"): [str],
        **INCLUDE_EXCLUDE_BASE_FILTER_SCHEMA.schema,
    }
)
@callback
def websocket_list_entities(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle list registry entries command."""
    registry = er.async_get(hass)
    entity_ids = set(msg.get("entity_ids", [])) or None
    device_ids = set(msg.get("device_ids", [])) or None
    config_entry_ids = set(msg.get("config_entry_ids", [])) or None
    _filter = convert_include_exclude_filter(msg)
    entity_filter = None if _filter.empty_filter else _filter.get_filter()
    # Build start of response message
    msg_json_prefix = (
        f'{{"id":{msg["id"]},"type": "{websocket_api.TYPE_RESULT}",'
        '"success":true,"result": ['
    ).encode()
    # Concatenate cached entity registry item JSON serializations
    if entity_ids or device_ids or config_entry_ids or entity_filter:
        # Filter first, so entries that are left out are not serialized
        inner = b",".join(
            [
                entry.partial_json_repr
                for entry in registry.entities.values()
                if (not entity_ids or entry.entity_id in entity_ids)
                and (not device_ids or entry.device_id in device_ids)
                and (not config_entry_ids or entry.config_entry_id in config_entry_ids)
                and (not entity_filter or entity_filter(entry.entity_id))
                and entry.partial_json_repr is not None
            ]
        )
    else:
        # Fast path when not filtering
        inner = b",".join(
            [
                entry.partial_json_repr
                for entry in registry.entities.values()
                if entry.partial_json_repr is not None
            ]
        )
    msg_json = b"".join((msg_json_prefix, inner, b"]}"))
    connection.send_message(msg_json)


_ENTITY_CATEGORIES_JSON = json_dumps(er.ENTITY_CATEGORY_INDEX_TO_VALUE)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/entity_registry/list_for_display",
        probatio.Optional("entity_ids"): cv.entity_ids,
        **INCLUDE_EXCLUDE_BASE_FILTER_SCHEMA.schema,
    }
)
@callback
def websocket_list_entities_for_display(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle list registry entries command."""
    registry = er.async_get(hass)
    entity_ids = set(msg.get("entity_ids", [])) or None
    _filter = convert_include_exclude_filter(msg)
    entity_filter = None if _filter.empty_filter else _filter.get_filter()
    # Build start of response message
    msg_json_prefix = (
        f'{{"id":{msg["id"]},"type":"{websocket_api.TYPE_RESULT}","success":true,'
        f'"result":{{"entity_categories":{_ENTITY_CATEGORIES_JSON},"entities":['
    ).encode()
    # Concatenate cached entity registry item JSON serializations
    if entity_ids or entity_filter:
        inner = b",".join(
            [
                entry.display_json_repr
                for entry in registry.entities.values()
                if entry.disabled_by is None
                and entry.display_json_repr is not None
                and (not entity_ids or entry.entity_id in entity_ids)
                and (not entity_filter or entity_filter(entry.entity_id))
            ]
        )
    else:
        # Fast path when not filtering
        inner = b",".join(
            [
                entry.display_json_repr
                for entry in registry.entities.values()
                if entry.disabled_by is None and entry.display_json_repr is not None
            ]
        )
    msg_json = b"".join((msg_json_prefix, inner, b"]}}"))
    connection.send_message(msg_json)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/entity_registry/get",
        probatio.Required("entity_id"): cv.entity_id,
    }
)
@callback
def websocket_get_entity(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle get entity registry entry command.

    Async friendly.
    """
    registry = er.async_get(hass)

    if (entry := registry.entities.get(msg["entity_id"])) is None:
        connection.send_message(
            websocket_api.error_message(msg["id"], ERR_NOT_FOUND, "Entity not found")
        )
        return

    connection.send_message(
        websocket_api.result_message(msg["id"], entry.extended_dict)
    )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/entity_registry/get_entries",
        probatio.Required("entity_ids"): cv.entity_ids,
    }
)
@callback
def websocket_get_entities(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle get entity registry entries command.

    Async friendly.
    """
    registry = er.async_get(hass)

    entity_ids = msg["entity_ids"]
    entries: dict[str, dict[str, Any] | None] = {}
    for entity_id in entity_ids:
        entry = registry.entities.get(entity_id)
        entries[entity_id] = entry.extended_dict if entry else None

    connection.send_message(websocket_api.result_message(msg["id"], entries))


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/entity_registry/subscribe_entries",
        # Plain strings: an invalid or unknown ID reads as null instead of
        # failing the whole command.
        probatio.Required("entity_ids"): [str],
    }
)
@callback
def websocket_subscribe_entities(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle subscribe to entity registry entries command.

    Sends the entries of the given entity IDs, then only the ones that change.
    An entity that is not in the registry is sent as None.
    """
    registry = er.async_get(hass)
    msg_id = msg["id"]
    entity_ids = set(msg["entity_ids"])

    @callback
    def _entries(ids: Iterable[str]) -> dict[str, dict[str, Any] | None]:
        return {
            entity_id: entry.extended_dict
            if (entry := registry.entities.get(entity_id))
            else None
            for entity_id in ids
        }

    @callback
    def _is_watched(data: er.EventEntityRegistryUpdatedData) -> bool:
        return (
            data["entity_id"] in entity_ids or data.get("old_entity_id") in entity_ids
        )

    @callback
    def _forward_changes(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        # On a rename the old ID is gone, so it reads as None
        ids = entity_ids.intersection(
            (event.data["entity_id"], event.data.get("old_entity_id"))
        )
        connection.send_event(msg_id, _entries(ids))

    # Never await between the first event and listening, or changes are missed
    connection.subscriptions[msg_id] = hass.bus.async_listen(
        er.EVENT_ENTITY_REGISTRY_UPDATED, _forward_changes, event_filter=_is_watched
    )
    connection.send_result(msg_id)
    connection.send_event(msg_id, _entries(entity_ids))


@require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/entity_registry/update",
        probatio.Required("entity_id"): cv.entity_id,
        probatio.Optional("aliases"): [probatio.Any(str, None)],
        # If passed in, we update value. Passing None will remove old value.
        probatio.Optional("area_id"): probatio.Any(str, None),
        # Categories is a mapping of key/value (scope/category_id) pairs.
        # If passed in, we update/adjust only the provided scope(s).
        # Other category scopes in the entity, are left as is.
        #
        # Categorized items such as entities
        # can only be in 1 category ID per scope at a time.
        # Therefore, passing in a category ID will either add or move
        # the entity to that specific category. Passing in None will
        # remove the entity from the category.
        probatio.Optional("categories"): cv.schema_with_slug_keys(
            probatio.Any(str, None)
        ),
        probatio.Optional("device_class"): probatio.Any(str, None),
        probatio.Optional("icon"): probatio.Any(str, None),
        probatio.Optional("labels"): [str],
        probatio.Optional("name"): probatio.Any(str, None),
        probatio.Optional("new_entity_id"): str,
        # We only allow setting disabled_by user via API.
        probatio.Optional("disabled_by"): probatio.Any(
            None,
            probatio.All(
                probatio.Coerce(er.RegistryEntryDisabler),
                er.RegistryEntryDisabler.USER.value,
            ),
        ),
        # We only allow setting hidden_by user via API.
        probatio.Optional("hidden_by"): probatio.Any(
            None,
            probatio.All(
                probatio.Coerce(er.RegistryEntryHider),
                er.RegistryEntryHider.USER.value,
            ),
        ),
        probatio.Inclusive("options_domain", "entity_option"): str,
        probatio.Inclusive("options", "entity_option"): probatio.Any(None, dict),
    }
)
@callback
def websocket_update_entity(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle update entity websocket command.

    Async friendly.
    """
    registry = er.async_get(hass)

    entity_id = msg["entity_id"]
    if not (entity_entry := registry.async_get(entity_id)):
        connection.send_message(
            websocket_api.error_message(msg["id"], ERR_NOT_FOUND, "Entity not found")
        )
        return

    changes: dict[str, Any] = {}

    for key in (
        "area_id",
        "device_class",
        "disabled_by",
        "hidden_by",
        "icon",
        "name",
        "new_entity_id",
    ):
        if key in msg:
            changes[key] = msg[key]

    if "aliases" in msg:
        # Sanitize aliases by removing:
        #   - Trailing and leading whitespace characters in the individual aliases
        #   - Empty strings
        changes["aliases"] = aliases = []
        for alias in msg["aliases"]:
            if alias is None:
                aliases.append(er.COMPUTED_NAME)
            elif alias := alias.strip():
                aliases.append(alias)

    if "labels" in msg:
        labels = set(msg["labels"])
        changes["labels"] = labels - lr.async_get_missing_label_ids(hass, labels)

    # Update the categories if provided
    if "categories" in msg:
        categories = entity_entry.categories.copy()
        for scope, category_id in msg["categories"].items():
            if scope in categories and category_id is None:
                # Remove the category from the scope as it was unset
                del categories[scope]
            elif category_id is not None:
                # Add or update the category for the given scope
                categories[scope] = category_id
        changes["categories"] = categories

    was_disabled = entity_entry.disabled_by is not None

    try:
        if changes:
            entity_entry = registry.async_update_entity(entity_id, **changes)
    except ValueError as err:
        connection.send_message(
            websocket_api.error_message(msg["id"], "invalid_info", str(err))
        )
        return

    if "new_entity_id" in msg:
        entity_id = msg["new_entity_id"]

    try:
        if "options_domain" in msg:
            entity_entry = registry.async_update_entity_options(
                entity_id, msg["options_domain"], msg["options"]
            )
    except ValueError as err:
        connection.send_message(
            websocket_api.error_message(msg["id"], "invalid_info", str(err))
        )
        return

    result: dict[str, Any] = {"entity_entry": entity_entry.extended_dict}
    if was_disabled and entity_entry.disabled_by is None:
        # Enabling an entity requires a config entry reload, or HA restart
        if not (config_entry_id := entity_entry.config_entry_id) or (
            (config_entry := hass.config_entries.async_get_entry(config_entry_id))
            and not config_entry.supports_unload
        ):
            result["require_restart"] = True
        else:
            result["reload_delay"] = config_entries.RELOAD_AFTER_UPDATE_DELAY
    connection.send_result(msg["id"], result)


@require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/entity_registry/remove",
        probatio.Required("entity_id"): cv.entity_id,
    }
)
@callback
def websocket_remove_entity(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle remove entity websocket command.

    Async friendly.
    """
    registry = er.async_get(hass)

    if msg["entity_id"] not in registry.entities:
        connection.send_message(
            websocket_api.error_message(msg["id"], ERR_NOT_FOUND, "Entity not found")
        )
        return

    registry.async_remove(msg["entity_id"])
    connection.send_message(websocket_api.result_message(msg["id"]))


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/entity_registry/get_automatic_entity_ids",
        probatio.Required("entity_ids"): cv.entity_ids,
        # Unsaved changes to use instead of the stored values, for example
        # while the user is editing the entity
        probatio.Optional("overrides"): {
            cv.entity_id: {
                probatio.Optional("area_id"): probatio.Any(str, None),
                probatio.Optional("name"): probatio.Any(str, None),
            }
        },
    }
)
@callback
def websocket_get_automatic_entity_ids(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the automatic entity IDs for the given entity IDs.

    This is used to help user reset entity IDs which have been customized by the user.
    """
    registry = er.async_get(hass)

    entity_ids = msg["entity_ids"]
    overrides: dict[str, dict[str, str | None]] = msg.get("overrides", {})
    automatic_entity_ids: dict[str, str | None] = {}
    reserved_entity_ids: set[str] = set()
    for entity_id in entity_ids:
        if not (entry := registry.entities.get(entity_id)):
            automatic_entity_ids[entity_id] = None
            continue
        entity_overrides = overrides.get(entity_id, {})
        new_entity_id = registry.async_regenerate_entity_id(
            entry,
            area_id=entity_overrides.get("area_id", Undefined),
            name=entity_overrides.get("name", Undefined),
            reserved_entity_ids=reserved_entity_ids,
        )
        automatic_entity_ids[entity_id] = new_entity_id
        reserved_entity_ids.add(new_entity_id)

    connection.send_message(
        websocket_api.result_message(msg["id"], automatic_entity_ids)
    )


@websocket_api.websocket_command(
    {probatio.Required("type"): "config/entity_registry/settings/get"}
)
@callback
def websocket_get_settings(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle get entity registry settings command."""
    registry = er.async_get(hass)
    connection.send_result(
        msg["id"], {"entity_id_parts": registry.settings.entity_id_parts}
    )


@require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/entity_registry/settings/update",
        probatio.Optional("entity_id_parts"): probatio.Any(
            None,
            probatio.All(
                [probatio.Coerce(er.EntityNamePart)],
                probatio.Unique(),
                probatio.Contains(er.EntityNamePart.ENTITY),
                probatio.Contains(er.EntityNamePart.DEVICE),
            ),
        ),
    }
)
@callback
def websocket_update_settings(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle update entity registry settings command."""
    registry = er.async_get(hass)
    changes: dict[str, Any] = {}
    if "entity_id_parts" in msg:
        changes["entity_id_parts"] = msg["entity_id_parts"]
    settings = registry.async_update_settings(**changes)
    connection.send_result(msg["id"], {"entity_id_parts": settings.entity_id_parts})
