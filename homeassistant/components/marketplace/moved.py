"""Built-in integrations that moved to a custom integration in the Marketplace.

The custom integration has the same domain, so after a restart the loader
loads it instead of the built-in one, with the same config entries.
"""

from typing import TYPE_CHECKING

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.loader import (
    MOVED_INTEGRATIONS,
    IntegrationNotFound,
    async_get_integration,
)

from .base import MarketplaceConfigEntry
from .const import DOMAIN, SIGNAL_REPOSITORY_INSTALLED

if TYPE_CHECKING:
    from .repositories.base import Repository

MOVED_ISSUE_PREFIX = "moved_integration_"


async def async_update_moved_integration_issues(
    hass: HomeAssistant, entry_id: str
) -> None:
    """Offer the move for each moved integration that still runs built-in."""
    for domain in MOVED_INTEGRATIONS:
        await _async_update_issue(hass, entry_id, domain)


@callback
def async_track_moved_integration_entries(
    hass: HomeAssistant, entry_id: str
) -> CALLBACK_TYPE:
    """Stop offering the move once it is no longer needed.

    That is when the last config entry of a domain is removed, or when the
    custom integration is installed.
    """

    @callback
    # The entries of every integration, not only the one of the Marketplace
    # pylint: disable-next=home-assistant-use-typed-config-entry
    def _async_entry_changed(change: ConfigEntryChange, entry: ConfigEntry) -> None:
        if change is ConfigEntryChange.REMOVED and entry.domain in MOVED_INTEGRATIONS:
            hass.async_create_task(
                _async_update_issue(hass, entry_id, entry.domain), eager_start=True
            )

    @callback
    def _async_repository_installed(repository: Repository) -> None:
        full_name = repository.data.full_name.lower()
        for domain, moved in MOVED_INTEGRATIONS.items():
            if moved.repository.lower() == full_name:
                hass.async_create_task(
                    _async_update_issue(hass, entry_id, domain), eager_start=True
                )

    unsubscribes = (
        async_dispatcher_connect(
            hass, SIGNAL_CONFIG_ENTRY_CHANGED, _async_entry_changed
        ),
        async_dispatcher_connect(
            hass, SIGNAL_REPOSITORY_INSTALLED, _async_repository_installed
        ),
    )

    @callback
    def _async_unsubscribe() -> None:
        for unsubscribe in unsubscribes:
            unsubscribe()

    return _async_unsubscribe


async def _async_update_issue(hass: HomeAssistant, entry_id: str, domain: str) -> None:
    """Create or delete the issue of one moved integration."""
    issue_id = f"{MOVED_ISSUE_PREFIX}{domain}"
    # Checked first, resolving the integration keeps the built-in one cached
    if not hass.config_entries.async_has_entries(domain, include_ignore=False):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return

    # Installed but not loaded yet, before a restart or in safe mode
    entry: MarketplaceConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    if TYPE_CHECKING:
        assert entry is not None
    repository = entry.runtime_data.repositories.get_by_full_name(
        MOVED_INTEGRATIONS[domain].repository
    )
    if repository is not None and repository.data.installed:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return

    try:
        integration = await async_get_integration(hass, domain)
    except IntegrationNotFound:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return

    if not integration.is_built_in:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return

    # Linked to the Marketplace entry, the issue goes when it is removed
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry_id,
        is_fixable=True,
        issue_domain=domain,
        severity=ir.IssueSeverity.WARNING,
        translation_key="moved_integration",
        translation_placeholders={"name": integration.name},
    )
