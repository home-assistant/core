"""Repairs platform for the Marketplace."""

from typing import Any

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.loader import MOVED_INTEGRATIONS

from .base import async_get_marketplace
from .const import (
    CONF_PROFILE,
    DOMAIN,
    MOVED_ISSUE_PREFIX,
    RESTART_ISSUE_PREFIX,
    SIGNAL_REPOSITORY_INSTALLED,
)
from .critical import CRITICAL_ISSUE_PREFIX, async_acknowledge_critical_repository
from .enums import RepositoryCategory
from .exceptions import GitHubAnonymousRateLimitError, MarketplaceError
from .profiles import PROFILE_ISSUE_PREFIX, async_create_profile_suggestion, get_profile
from .repositories.base import Repository
from .utils.logger import LOGGER


class RestartRequiredFixFlow(RepairsFlow):
    """Handler for an issue fixing flow."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""

        return await self.async_step_confirm_restart()

    async def async_step_confirm_restart(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        # The issue carries the name, the Marketplace itself may not be loaded
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id)
        name = ""
        if issue is not None and issue.translation_placeholders:
            name = issue.translation_placeholders.get("name", "")

        if user_input is not None:
            await self.hass.services.async_call("homeassistant", "restart")
            return self.async_create_entry(
                title="", data={}, description_placeholders={"name": name}
            )

        return self.async_show_form(
            step_id="confirm_restart",
            data_schema=probatio.Schema({}),
            description_placeholders={"name": name},
        )


class CriticalRepositoryFixFlow(RepairsFlow):
    """Confirm the removal of a repository the catalog marks as critical."""

    def __init__(self, repository: str, reason: str) -> None:
        """Initialize the fix flow."""
        self.repository = repository
        self.reason = reason

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Show why the repository was removed, until the user confirms."""
        if user_input is not None:
            await async_acknowledge_critical_repository(self.hass, self.repository)
            return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
            description_placeholders={
                "repository": self.repository,
                "reason": self.reason,
            },
        )


class DownloadProfileFixFlow(RepairsFlow):
    """Switch to the download profile the issue suggests."""

    def __init__(self, entry_id: str, profile_id: str) -> None:
        """Initialize the fix flow."""
        self.entry_id = entry_id
        self.profile = get_profile(profile_id)

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Name who runs the endpoints, the same as the options do."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["use_profile", "ignore"],
            description_placeholders={"operator": self.profile.operator},
        )

    async def async_step_use_profile(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Switch to the profile, the reload puts it to use."""
        if (entry := self.hass.config_entries.async_get_entry(self.entry_id)) is None:
            return self.async_abort(reason="entry_removed")
        self.hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_PROFILE: self.profile.id}
        )
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_create_entry(title="", data={})

    async def async_step_ignore(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Keep the profile and stop suggesting the other one.

        Aborting keeps the issue, a completed fix flow would delete it and
        the ignore with it. The issue can be gone by now, the catalog was
        reached again while the menu was open. It is created again, the
        ignore is only remembered on the issue.
        """
        # An entry added again can have created an issue with the same ID
        if self.hass.config_entries.async_get_entry(self.entry_id) is None:
            return self.async_abort(reason="entry_removed")
        if ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id) is None:
            async_create_profile_suggestion(self.hass, self.entry_id, self.profile)
        ir.async_ignore_issue(self.hass, DOMAIN, self.issue_id, ignore=True)
        return self.async_abort(reason="issue_ignored")


class MovedIntegrationFixFlow(RepairsFlow):
    """Replace a built-in integration with its custom integration."""

    def __init__(self, domain: str) -> None:
        """Initialize the fix flow."""
        self.domain = domain
        self.moved = MOVED_INTEGRATIONS[domain]

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Install the custom integration once the user confirms.

        The restart is left to the restart issue the install creates.
        """
        # The last entry can be removed while the dialog is open
        if not self.hass.config_entries.async_has_entries(
            self.domain, include_ignore=False
        ):
            return self.async_abort(
                reason="no_config_entries",
                description_placeholders={"domain": self.domain},
            )
        try:
            marketplace = async_get_marketplace(self.hass)
        except HomeAssistantError:
            return self.async_abort(reason="not_loaded")
        if marketplace.system.disabled:
            return self.async_abort(reason="not_loaded")

        if not marketplace.warning_acceptances:
            return self.async_abort(reason="warning_not_accepted")

        placeholders = {
            "domain": self.domain,
            "repository": self.moved.repository,
            "version": self.moved.version,
        }
        # Only a repository the catalog lists, not any repository on GitHub
        repository = marketplace.repositories.get_by_full_name(self.moved.repository)
        if (
            repository is None
            or repository.data.category != RepositoryCategory.INTEGRATION
            or not marketplace.repositories.is_default(repository.data.id)
            or marketplace.repositories.is_removed(repository.data.full_name)
        ):
            return self.async_abort(
                reason="repository_not_found", description_placeholders=placeholders
            )
        if repository.data.domain != self.domain:
            return self.async_abort(
                reason="domain_mismatch", description_placeholders=placeholders
            )
        # Not loaded yet before a restart or in safe mode, a reinstall can downgrade it
        if repository.data.installed:
            return self.async_create_entry(title="", data={})

        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
                data_schema=probatio.Schema({}),
                description_placeholders=placeholders,
            )

        try:
            await repository.async_install_repository(
                ref=self.moved.version,
                confirm_replace_built_in=True,
            )
        except GitHubAnonymousRateLimitError:
            return self.async_abort(reason="rate_limited")
        except MarketplaceError:
            LOGGER.exception("%s Moving %s failed", repository.string, self.domain)
            await self._async_remove_partial_install(repository)
            return self.async_abort(
                reason="install_failed", description_placeholders=placeholders
            )

        # Adds the update and switch entities of the repository
        async_dispatcher_send(self.hass, SIGNAL_REPOSITORY_INSTALLED, repository)
        return self.async_create_entry(title="", data={})

    async def _async_remove_partial_install(self, repository: Repository) -> None:
        """Remove the files of a failed install, they would load after a restart.

        The built-in integration keeps running, so no restart is needed.
        """
        if not repository.data.installed:
            return
        try:
            await repository.uninstall()
        except MarketplaceError:
            LOGGER.exception("%s Removing the failed install failed", repository.string)
            return
        repository.pending_restart = False
        repository.async_dispatch_changed("uninstall")
        restart_prefix = f"{RESTART_ISSUE_PREFIX}{repository.data.id}_"
        for domain, issue_id in list(ir.async_get(self.hass).issues):
            if domain == DOMAIN and issue_id.startswith(restart_prefix):
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None = None,
    *args: Any,
    **kwargs: Any,
) -> RepairsFlow | None:
    """Create flow."""
    if issue_id.startswith("restart_required"):
        return RestartRequiredFixFlow()
    if issue_id.startswith(CRITICAL_ISSUE_PREFIX) and data:
        return CriticalRepositoryFixFlow(str(data["repository"]), str(data["reason"]))
    if (
        issue_id.startswith(MOVED_ISSUE_PREFIX)
        and (domain := issue_id.removeprefix(MOVED_ISSUE_PREFIX)) in MOVED_INTEGRATIONS
    ):
        return MovedIntegrationFixFlow(domain)
    if issue_id.startswith(PROFILE_ISSUE_PREFIX) and data:
        return DownloadProfileFixFlow(str(data["entry_id"]), str(data["profile"]))
    return None
