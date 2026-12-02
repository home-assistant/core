"""Services for the 1-Wire integration."""

import asyncio
from enum import StrEnum

import probatio

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CommonServiceArgument
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, service

from .const import DOMAIN
from .onewirehub import OneWireConfigEntry


class OneWireService(StrEnum):
    """Store keys for 1-Wire services."""

    POLL_SIMULTANEOUS = "poll_simultaneous"


class OneWireServiceArgument(StrEnum):
    """Store keys for 1-Wire service arguments."""

    CONVERSION_WAIT = "conversion_wait"
    INCLUDE_PARASITIC = "include_parasitic"


_POLL_SIMULTANEOUS_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CommonServiceArgument.CONFIG_ENTRY_ID): cv.string,
        probatio.Optional(CommonServiceArgument.ENTITY_ID): cv.entity_ids,
        probatio.Optional(OneWireServiceArgument.CONVERSION_WAIT): probatio.All(
            probatio.Coerce(float), probatio.Range(min=0.1, max=2.0)
        ),
        probatio.Optional(
            OneWireServiceArgument.INCLUDE_PARASITIC, default=True
        ): cv.boolean,
    }
)


@service.verify_domain_control(DOMAIN)
async def _handle_poll_simultaneous(call: ServiceCall) -> ServiceResponse:
    """Trigger a simultaneous temperature poll on matching 1-Wire hubs."""
    target_entry_id: str | None = call.data.get(CommonServiceArgument.CONFIG_ENTRY_ID)
    entity_ids_raw: list[str] | None = call.data.get(CommonServiceArgument.ENTITY_ID)
    entity_ids = set(entity_ids_raw) if entity_ids_raw is not None else None
    conversion_wait: float | None = call.data.get(
        OneWireServiceArgument.CONVERSION_WAIT
    )
    include_parasitic: bool = call.data[OneWireServiceArgument.INCLUDE_PARASITIC]

    entries: list[OneWireConfigEntry]
    if target_entry_id is not None:
        entries = [service.async_get_config_entry(call.hass, DOMAIN, target_entry_id)]
    else:
        entries = [
            entry
            for entry in call.hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ]
        if not entries:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_loaded_entries",
            )

    if entity_ids:
        supported_entity_ids: set[str] = set()
        for entry in entries:
            supported_entity_ids.update(
                entry.runtime_data.supported_simultaneous_entity_ids
            )
        if unsupported := entity_ids - supported_entity_ids:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unsupported_entities",
                translation_placeholders={"entity_ids": ", ".join(sorted(unsupported))},
            )

    results = await asyncio.gather(
        *(
            entry.runtime_data.async_poll_simultaneous(
                conversion_wait=conversion_wait,
                include_parasitic=include_parasitic,
                entity_ids=entity_ids,
            )
            for entry in entries
        )
    )

    return {
        "powered": sum(result["powered"] for result in results),
        "parasitic": sum(result["parasitic"] for result in results),
    }


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register 1-Wire domain services."""
    hass.services.async_register(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        _handle_poll_simultaneous,
        schema=_POLL_SIMULTANEOUS_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
