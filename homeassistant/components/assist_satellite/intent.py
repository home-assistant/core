"""Assist Satellite intents."""

import asyncio
from typing import Final, override

import probatio

from homeassistant.const import TargetKey
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, intent

from .const import (
    DOMAIN,
    AssistSatelliteEntityFeature,
    AssistSatelliteService,
    AssistSatelliteServiceArgument,
)

EXCLUDED_DOMAINS: Final[set[str]] = {"voip"}

# Long enough to report errors that happen before playback starts, such as a
# busy satellite. The rest of the broadcast runs in the background.
ANNOUNCE_ERROR_TIMEOUT = 0.1


async def async_setup_intents(hass: HomeAssistant) -> None:
    """Set up the intents."""
    intent.async_register(hass, BroadcastIntentHandler())


@callback
def async_get_broadcast_entity_ids(
    hass: HomeAssistant, exclude_device_id: str | None
) -> list[str]:
    """Return the satellites a broadcast announces on."""
    ent_reg = er.async_get(hass)
    entity_ids: list[str] = []
    for entity_id in hass.states.async_entity_ids(DOMAIN):
        entry = ent_reg.async_get(entity_id)
        if (
            (entry is None)
            or not (entry.supported_features & AssistSatelliteEntityFeature.ANNOUNCE)
            or (exclude_device_id and (entry.device_id == exclude_device_id))
        ):
            continue

        if (
            entry.config_entry_id
            and (
                config_entry := hass.config_entries.async_get_entry(
                    entry.config_entry_id
                )
            )
            and (config_entry.domain in EXCLUDED_DOMAINS)
        ):
            continue

        entity_ids.append(entity_id)

    return entity_ids


async def async_broadcast(
    hass: HomeAssistant,
    message: str,
    entity_ids: list[str],
    context: Context | None,
) -> None:
    """Announce a message on the satellites without waiting for playback."""
    if not entity_ids:
        return

    # One call for all satellites reports an error only when the last satellite
    # finishes playback
    announce_tasks = [
        hass.async_create_task(
            hass.services.async_call(
                DOMAIN,
                AssistSatelliteService.ANNOUNCE,
                {AssistSatelliteServiceArgument.MESSAGE: message},
                blocking=True,
                context=context,
                target={TargetKey.ENTITY_ID: entity_id},
            ),
            f"{DOMAIN}_broadcast_{entity_id}",
        )
        for entity_id in entity_ids
    ]
    await asyncio.wait(announce_tasks, timeout=ANNOUNCE_ERROR_TIMEOUT)
    for announce_task in announce_tasks:
        if announce_task.done():
            announce_task.result()


class BroadcastIntentHandler(intent.IntentHandler):
    """Broadcast a message."""

    intent_type = intent.INTENT_BROADCAST
    description = "Broadcast a message through the home"

    @property
    @override
    def slot_schema(self) -> dict | None:
        """Return a slot schema."""
        return {probatio.Required("message"): str}

    @override
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Broadcast a message."""
        hass = intent_obj.hass
        entity_ids = async_get_broadcast_entity_ids(hass, intent_obj.device_id)

        await async_broadcast(
            hass, intent_obj.slots["message"]["value"], entity_ids, intent_obj.context
        )

        response = intent_obj.create_response()
        response.async_set_results(
            success_results=[
                intent.IntentResponseTarget(
                    type=intent.IntentResponseTargetType.ENTITY,
                    id=entity,
                    name=state.name if (state := hass.states.get(entity)) else entity,
                )
                for entity in entity_ids
            ]
        )
        return response
