"""Services for the template integration."""

import asyncio
import logging

from homeassistant import config as conf_util
from homeassistant.const import CONF_UNIQUE_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.reload import async_reload_integration_platforms
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.loader import async_get_integration

from .const import (
    DATA_LINKED_ENTITIES,
    DATA_RELOADING_LINKS,
    DOMAIN,
    PLATFORMS,
    TemplateService,
    TemplateSetup,
)
from .helpers import async_get_blueprints, process_config
from .repairs import async_update_deprecated_template_options_issues

_LOGGER = logging.getLogger(__name__)


async def _async_reload_config(call: ServiceCall) -> None:
    """Reload top-level + platforms."""
    hass = call.hass

    await async_get_blueprints(hass).async_reset_cache()
    try:
        unprocessed_conf = await conf_util.async_hass_config_yaml(hass)
    except HomeAssistantError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="failed_to_reload_template_entities",
            translation_placeholders={"error": str(err)},
        ) from err

    integration = await async_get_integration(hass, DOMAIN)
    conf = await conf_util.async_process_component_and_handle_errors(
        hass, unprocessed_conf, integration
    )

    if conf is None:
        return

    async_update_deprecated_template_options_issues(hass, conf.get(DOMAIN))
    previous_setup = hass.data.get(DATA_RELOADING_LINKS)
    setup = hass.data[DATA_RELOADING_LINKS] = TemplateSetup()
    linked = hass.data.get(DATA_LINKED_ENTITIES, {})
    if linked or (previous_setup and previous_setup.validating):
        pending: set[tuple[str, str]] = set()
        for section in conf.get(DOMAIN, ()):
            prefix = section.get(CONF_UNIQUE_ID)
            for domain in PLATFORMS:
                for definition in section.get(domain, ()):
                    if unique_id := definition.get(CONF_UNIQUE_ID):
                        pending.add(
                            (domain, f"{prefix}-{unique_id}" if prefix else unique_id)
                        )
        setup.pending = pending.intersection(linked)
        if previous_setup:
            setup.pending.update(pending.intersection(previous_setup.validating))
    previous = linked.copy()
    linked.clear()
    # A shielded setup can add unregistered siblings even if the link was invalid.
    if previous_setup and previous_setup.adding:
        await asyncio.gather(*(event.wait() for event in previous_setup.adding))
    if previous:
        # Include entities already removed from the platform's entity map.
        for (entity_domain, unique_id), tracked in previous.items():
            try:
                await tracked.async_remove()
            except Exception:
                _LOGGER.exception(
                    "Error removing linked %s template %s", entity_domain, unique_id
                )
    await async_reload_integration_platforms(hass, DOMAIN, PLATFORMS)

    if DOMAIN in conf:
        await process_config(hass, conf)

    hass.bus.async_fire(f"event_{DOMAIN}_reloaded", context=call.context)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the template services."""
    reload_lock = asyncio.Lock()

    async def async_run_reload(call: ServiceCall) -> None:
        """Release the lock only after the active reload finishes."""
        try:
            await _async_reload_config(call)
        finally:
            if setup := hass.data.get(DATA_RELOADING_LINKS):
                setup.pending.clear()
            reload_lock.release()

    async def async_reload(call: ServiceCall) -> None:
        """Allow cancellation in the queue, then protect active teardown."""
        await reload_lock.acquire()
        await asyncio.shield(
            hass.async_create_task(async_run_reload(call), eager_start=True)
        )

    async_register_admin_service(hass, DOMAIN, TemplateService.RELOAD, async_reload)
