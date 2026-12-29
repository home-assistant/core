"""Services for the template integration."""

from homeassistant import config as conf_util
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.reload import async_reload_integration_platforms
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.loader import async_get_integration

from .const import DATA_LINKED_ENTITIES, DOMAIN, PLATFORMS, TemplateService
from .helpers import async_get_blueprints, process_config
from .repairs import async_update_deprecated_template_options_issues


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
    if linked := hass.data.get(DATA_LINKED_ENTITIES):
        previous = list(linked.values())
        linked.clear()
        # Removing entities have already left the platform's entity map.
        for tracked in previous:
            await tracked.async_wait_for_removal()
    await async_reload_integration_platforms(hass, DOMAIN, PLATFORMS)

    if DOMAIN in conf:
        await process_config(hass, conf)

    hass.bus.async_fire(f"event_{DOMAIN}_reloaded", context=call.context)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the template services."""
    async_register_admin_service(
        hass, DOMAIN, TemplateService.RELOAD, _async_reload_config
    )
