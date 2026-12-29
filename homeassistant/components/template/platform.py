"""Platform loading for YAML templates."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import discovery
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import DATA_RELOADING_LINKS, DOMAIN, TemplateSetup


async def async_load_template_platform(
    hass: HomeAssistant,
    domain: str,
    info: DiscoveryInfoType,
    config: ConfigType,
) -> None:
    """Wait for replacement setup on platforms with pending YAML links."""
    setup = info["template_setup"] = hass.data.setdefault(
        DATA_RELOADING_LINKS, TemplateSetup()
    )
    if (
        any(platform == domain for platform, _ in setup.pending)
        and (component := hass.data[DATA_INSTANCES].get(domain)) is not None
    ):
        # Discovery only dispatches setup, so it cannot signal when validation ends.
        await component.async_setup_platform(DOMAIN, {}, info)
        return

    hass.async_create_task(
        discovery.async_load_platform(hass, domain, DOMAIN, info, config),
        eager_start=True,
    )
