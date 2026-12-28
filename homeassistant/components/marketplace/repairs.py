"""Repairs platform for the Marketplace."""

from typing import TYPE_CHECKING, Any

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import CONF_PROFILE, DOMAIN, RECOVERY_ISSUE_PREFIX
from .critical import CRITICAL_ISSUE_PREFIX, async_acknowledge_critical_repository
from .enums import RecoveryResult
from .profiles import PROFILE_ISSUE_PREFIX, async_create_profile_suggestion, get_profile

if TYPE_CHECKING:
    from .base import MarketplaceConfigEntry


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


class RecoverInstallFixFlow(RepairsFlow):
    """Confirm that Marketplace should manage a local integration."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Identify the files and the repository that would manage them."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Check the package again before allowing updates and uninstalls."""
        assert self.data
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
                data_schema=probatio.Schema({}),
                description_placeholders={
                    key: str(self.data[key])
                    for key in ("repository", "domain", "version")
                },
            )

        entry: MarketplaceConfigEntry | None = self.hass.config_entries.async_get_entry(
            str(self.data["entry_id"])
        )
        if entry is not None:
            async with entry.setup_lock:
                if entry.state is not ConfigEntryState.LOADED:
                    return self.async_abort(reason="retry_later")
                result = await entry.runtime_data.data.async_confirm_install_recovery(
                    self.issue_id.removeprefix(RECOVERY_ISSUE_PREFIX),
                    str(self.data["repository"]),
                    str(self.data["domain"]),
                    str(self.data["version"]),
                )
                if result is RecoveryResult.RECOVERED:
                    return self.async_create_entry(title="", data={})
                if result is RecoveryResult.DEFERRED:
                    return self.async_abort(reason="retry_later")

        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id)
        if issue and issue.data == self.data:
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        return self.async_abort(reason="no_longer_available")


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
    if issue_id.startswith(RECOVERY_ISSUE_PREFIX) and data:
        return RecoverInstallFixFlow()
    if issue_id.startswith(PROFILE_ISSUE_PREFIX) and data:
        return DownloadProfileFixFlow(str(data["entry_id"]), str(data["profile"]))
    return None
