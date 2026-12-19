"""The Infrared websocket API."""

from typing import Any

import probatio

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback, split_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.loader import async_get_integrations

from .const import DOMAIN


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Set up the infrared websocket API."""
    websocket_api.async_register_command(hass, ws_list_consumers)


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "infrared/list_consumers"})
@websocket_api.async_response
async def ws_list_consumers(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the config entries that use infrared entities.

    An entry uses an infrared entity when its integration depends on infrared
    and a top-level value of its data or options is the entity's id or UUID.
    """
    entries = hass.config_entries.async_entries(include_ignore=False)
    integrations = await async_get_integrations(
        hass, {entry.domain for entry in entries}
    )
    ent_reg = er.async_get(hass)

    consumers: list[dict[str, Any]] = []
    for entry in entries:
        integration = integrations[entry.domain]
        if isinstance(integration, Exception) or DOMAIN not in (
            *integration.dependencies,
            *integration.after_dependencies,
        ):
            continue

        entity_ids: list[str] = []
        for value in (*entry.data.values(), *entry.options.values()):
            if (
                isinstance(value, str)
                and (entity_id := er.async_resolve_entity_id(ent_reg, value))
                and split_entity_id(entity_id)[0] == DOMAIN
                and entity_id not in entity_ids
            ):
                entity_ids.append(entity_id)

        if entity_ids:
            consumers.append(
                {"config_entry_id": entry.entry_id, "entity_ids": entity_ids}
            )

    connection.send_result(msg["id"], {"consumers": consumers})
