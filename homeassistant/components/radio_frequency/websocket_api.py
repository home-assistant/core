"""The Radio Frequency websocket API."""

from typing import Any

import probatio
from rf_protocols import ModulationType

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback, split_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.loader import async_get_integrations

from .const import DATA_COMPONENT, DOMAIN
from .entity import RadioFrequencyTransmitterEntity


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Set up the radio frequency websocket API."""
    websocket_api.async_register_command(hass, ws_list_entities)
    websocket_api.async_register_command(hass, ws_list_consumers)


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "radio_frequency/list"})
@callback
def ws_list_entities(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the available radio frequency transmitters and receivers.

    Each entity is described by its entity id, the device and config
    entry it belongs to (when registered), the frequency ranges it can
    operate on and the modulation types it supports.
    """
    component = hass.data[DATA_COMPONENT]
    ent_reg = er.async_get(hass)

    transmitters: list[dict[str, Any]] = []
    receivers: list[dict[str, Any]] = []
    for entity in component.entities:
        entry = ent_reg.async_get(entity.entity_id)
        entity_info = {
            "entity_id": entity.entity_id,
            "device_id": entry.device_id if entry else None,
            "config_entry_id": entry.config_entry_id if entry else None,
            "supported_frequency_ranges": [
                [low, high] for low, high in entity.supported_frequency_ranges
            ],
            "supported_modulations": [
                modulation.value
                for modulation in ModulationType
                if entity.supports_modulation(modulation)
            ],
        }
        if isinstance(entity, RadioFrequencyTransmitterEntity):
            transmitters.append(entity_info)
        else:
            receivers.append(entity_info)

    connection.send_result(
        msg["id"], {"transmitters": transmitters, "receivers": receivers}
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {probatio.Required("type"): "radio_frequency/list_consumers"}
)
@websocket_api.async_response
async def ws_list_consumers(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the config entries that use radio frequency entities.

    An entry uses a radio frequency entity when its integration depends on
    radio_frequency and a top-level value of its data or options is the
    entity's id or UUID.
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
