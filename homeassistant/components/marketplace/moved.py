"""Built-in integrations that moved to a custom integration in the Marketplace.

The custom integration has the same domain, so after a restart the loader
loads it instead of the built-in one, with the same config entries.
"""

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.loader import (
    MOVED_INTEGRATIONS,
    IntegrationNotFound,
    async_get_integration,
)

from .const import DOMAIN

MOVED_ISSUE_PREFIX = "moved_integration_"


@callback
def async_remove_moved_integration_issues(hass: HomeAssistant) -> None:
    """Remove the issues, only a loaded Marketplace offers the move."""
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id.startswith(MOVED_ISSUE_PREFIX):
            ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_update_moved_integration_issues(hass: HomeAssistant) -> None:
    """Offer the move for each moved integration that still runs built-in."""
    for domain in MOVED_INTEGRATIONS:
        issue_id = f"{MOVED_ISSUE_PREFIX}{domain}"
        try:
            integration = await async_get_integration(hass, domain)
        except IntegrationNotFound:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            continue

        if integration.is_built_in and hass.config_entries.async_entries(domain):
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                is_fixable=True,
                issue_domain=domain,
                severity=ir.IssueSeverity.WARNING,
                translation_key="moved_integration",
                translation_placeholders={"name": integration.name},
            )
        else:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
