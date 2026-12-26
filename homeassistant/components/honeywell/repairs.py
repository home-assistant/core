"""Repairs for the Honeywell integration."""

from typing import TYPE_CHECKING, Any

from homeassistant.components.repairs import FlowType, RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

if TYPE_CHECKING:
    from . import HoneywellConfigEntry

ISSUE_NULL_COOKIE = "null_cookie_login"
TCC_PORTAL_URL = "https://mytotalconnectcomfort.com"


def _null_cookie_issue_id(entry_id: str) -> str:
    """Return the repair issue ID for persistent null-cookie login failures."""
    return f"{ISSUE_NULL_COOKIE}_{entry_id}"


@callback
def async_create_null_cookie_issue(
    hass: HomeAssistant, config_entry: HoneywellConfigEntry
) -> None:
    """Create a fixable repair issue for persistent null-cookie login failures."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        _null_cookie_issue_id(config_entry.entry_id),
        config_entry_id=config_entry.entry_id,
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_NULL_COOKIE,
        translation_placeholders={"name": config_entry.title},
    )


@callback
def async_delete_null_cookie_issue(
    hass: HomeAssistant, config_entry: HoneywellConfigEntry
) -> None:
    """Delete the null-cookie repair issue if present."""
    ir.async_delete_issue(hass, DOMAIN, _null_cookie_issue_id(config_entry.entry_id))


class NullCookieRepairFlow(RepairsFlow):
    """Handle the repair flow for persistent null-cookie login failures."""

    def __init__(self, entry: HoneywellConfigEntry) -> None:
        """Initialize the repair flow."""
        self._entry = entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of the repair flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Confirm and start re-authentication."""
        if user_input is not None:
            if ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id) is None:
                return self.async_create_entry(data={})
            # Aborting keeps the issue until a successful setup clears it.
            return self.async_abort(
                reason="reauth_started",
                next_flow=(FlowType.CONFIG_FLOW, await self._async_reauth()),
            )

        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                "name": self._entry.title,
                "portal_url": TCC_PORTAL_URL,
            },
        )

    async def _async_reauth(self) -> str:
        """Return the ID of the reauth flow of the entry, starting one if needed."""
        for flow in self._entry.async_get_active_flows(self.hass, {SOURCE_REAUTH}):
            return flow["flow_id"]

        result = await self.hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": SOURCE_REAUTH,
                "entry_id": self._entry.entry_id,
                "title_placeholders": {"name": self._entry.title},
                "unique_id": self._entry.unique_id,
            },
            data=self._entry.data,
        )
        return result["flow_id"]


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create flow to fix a Honeywell repair issue."""
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    if TYPE_CHECKING:
        assert issue is not None
        assert issue.config_entry_id is not None
    return NullCookieRepairFlow(
        hass.config_entries.async_get_known_entry(issue.config_entry_id)
    )
