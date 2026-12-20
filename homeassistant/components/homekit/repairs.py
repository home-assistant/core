"""Repairs for HomeKit: the issues Apple Home raises, and their fix flows."""

import asyncio
from collections.abc import Iterable
import logging
from typing import TYPE_CHECKING, Any

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.const import CONF_ENTITY_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir, selector

from .const import (
    DATA_MANAGER,
    DOMAIN,
    ERR_OPTION_CONFLICT,
    ERR_PAUSED,
    MANAGEMENT_MANUAL,
    SECRETS,
    Unmatched,
)
from .models import (
    EntryNotCreated,
    HomeKitConfigEntry,
    entry_is_paired,
    running_entry_data,
)

if TYPE_CHECKING:
    from .manager import AppleHomeManager

_LOGGER = logging.getLogger(__name__)

ISSUE_NO_LONGER_MATCHES = "no_longer_matches"
ISSUE_NEW_BRIDGE = "new_bridge_to_pair"
ISSUE_BRIDGE_FULL = "bridge_full"
ISSUE_NEW_ACCESSORY = "new_accessory"
ISSUE_OPTION_CONFLICT = "option_conflict"
ISSUE_NOT_CONVERTED = "not_converted"


def _entry_title(hass: HomeAssistant, entry_id: str) -> str:
    entry = hass.config_entries.async_get_entry(entry_id)
    return entry.title if entry else entry_id


def _entity_name(hass: HomeAssistant, entity_id: str) -> str:
    return state.name if (state := hass.states.get(entity_id)) else entity_id


def _entity_list(hass: HomeAssistant, entity_ids: Iterable[str]) -> str:
    """Return entities as a list, which tells apart ones with the same name."""
    return "\n".join(
        f"- {_entity_name(hass, entity_id)} ({entity_id})"
        for entity_id in sorted(entity_ids)
    )


@callback
def async_update_bridge_issues(hass: HomeAssistant, manager: AppleHomeManager) -> None:
    """Raise and clear the repairs about what each bridge shares."""
    for entry_id in manager.data.bridges:
        title = _entry_title(hass, entry_id)
        issue_id = f"{ISSUE_NO_LONGER_MATCHES}_{entry_id}"
        if entities := manager.no_longer_matching.get(entry_id):
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                config_entry_id=entry_id,
                data={"entry_id": entry_id},
                is_fixable=True,
                is_persistent=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_NO_LONGER_MATCHES,
                translation_placeholders={
                    "bridge": title,
                    "entities": _entity_list(hass, entities),
                },
            )
        else:
            ir.async_delete_issue(hass, DOMAIN, issue_id)

        issue_id = f"{ISSUE_BRIDGE_FULL}_{entry_id}"
        if manager.data.management == MANAGEMENT_MANUAL and (
            waiting := manager.waiting.get(entry_id)
        ):
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                config_entry_id=entry_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_BRIDGE_FULL,
                translation_placeholders={
                    "bridge": title,
                    "count": str(len(waiting)),
                    "limit": str(manager.capacity(entry_id)),
                },
            )
        else:
            ir.async_delete_issue(hass, DOMAIN, issue_id)


@callback
def async_update_new_accessory_issues(
    hass: HomeAssistant, pending: Iterable[str], cleared: Iterable[str]
) -> None:
    """Raise a repair for each new TV, camera or lock, instead of pairing it."""
    for entity_id in cleared:
        ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_NEW_ACCESSORY}_{entity_id}")
    for entity_id in pending:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{ISSUE_NEW_ACCESSORY}_{entity_id}",
            data={CONF_ENTITY_ID: entity_id},
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_NEW_ACCESSORY,
            translation_placeholders={"name": _entity_name(hass, entity_id)},
        )


@callback
def async_create_new_bridge_issue(
    hass: HomeAssistant, entry: HomeKitConfigEntry
) -> None:
    """Ask the user to pair a bridge Home Assistant added."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{ISSUE_NEW_BRIDGE}_{entry.entry_id}",
        # Removing the entry also removes the reminder
        config_entry_id=entry.entry_id,
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        # Nothing raises it again after a restart
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_NEW_BRIDGE,
        translation_placeholders={"bridge": entry.title},
    )


def new_bridge_issue_exists(hass: HomeAssistant, entry_id: str) -> bool:
    """Return if a bridge has a reminder to pair it."""
    return (
        ir.async_get(hass).async_get_issue(DOMAIN, f"{ISSUE_NEW_BRIDGE}_{entry_id}")
        is not None
    )


@callback
def async_rename_new_bridge_issue(
    hass: HomeAssistant, entry: HomeKitConfigEntry
) -> None:
    """Name a renamed bridge as it is now in its reminder to pair, if it has one."""
    if new_bridge_issue_exists(hass, entry.entry_id):
        async_create_new_bridge_issue(hass, entry)


@callback
def async_create_not_converted_issue(
    hass: HomeAssistant, entry: HomeKitConfigEntry
) -> None:
    """Tell that a bridge from before could not move to Apple Home, so it is off."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{ISSUE_NOT_CONVERTED}_{entry.entry_id}",
        config_entry_id=entry.entry_id,
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_NOT_CONVERTED,
        translation_placeholders={"bridge": entry.title},
    )


@callback
def async_delete_new_bridge_issue(hass: HomeAssistant, entry_id: str) -> None:
    """Drop the reminder to pair a bridge."""
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_NEW_BRIDGE}_{entry_id}")


@callback
def async_delete_not_converted_issue(hass: HomeAssistant, entry_id: str) -> None:
    """Drop the repair once a bridge from before moved to Apple Home."""
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_NOT_CONVERTED}_{entry_id}")


@callback
def async_delete_bridge_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Drop every repair about a bridge."""
    for issue in (
        ISSUE_NO_LONGER_MATCHES,
        ISSUE_NEW_BRIDGE,
        ISSUE_BRIDGE_FULL,
        ISSUE_NOT_CONVERTED,
    ):
        ir.async_delete_issue(hass, DOMAIN, f"{issue}_{entry_id}")


@callback
def async_update_option_conflict_issues(
    hass: HomeAssistant, manager: AppleHomeManager
) -> None:
    """Ask about entities whose bridges and accessory use different options."""
    conflicts = manager.option_conflicts
    prefix = f"{ISSUE_OPTION_CONFLICT}_"
    for domain, issue_id in list(ir.async_get(hass).issues):
        if (
            domain == DOMAIN
            and issue_id.startswith(prefix)
            and issue_id.removeprefix(prefix) not in conflicts
        ):
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    for entity_id, entry_ids in conflicts.items():
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{prefix}{entity_id}",
            data={"entity_id": entity_id},
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_OPTION_CONFLICT,
            translation_placeholders={
                "name": _entity_name(hass, entity_id),
                "entries": "\n".join(
                    f"- {_entry_title(hass, entry_id)}" for entry_id in entry_ids
                ),
            },
        )


def _pairing_placeholders(hass: HomeAssistant, entry_id: str) -> dict[str, str] | None:
    """Return the pairing code and QR code of a bridge or accessory.

    None while it does not run, as it has no code to pair with then.
    """
    if (entry_data := running_entry_data(hass, entry_id)) is None or (
        code := entry_data.setup_code()
    ) is None:
        return None
    url = entry_data.pairing_qr_url(entry_id)
    return {"code": code, "qr_code": f"![QR code]({url})" if url else ""}


class NoLongerMatchesRepairFlow(RepairsFlow):
    """Keep or remove paired entities a bridge's rules no longer share."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the flow."""
        self._entry_id = entry_id
        self._entity_ids: set[str] = set()

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Let the user choose."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["keep", "remove"],
            description_placeholders=self._placeholders(),
        )

    def _placeholders(self) -> dict[str, str]:
        manager = self.hass.data[DATA_MANAGER]
        # The choice is about these, also when more stop matching meanwhile
        self._entity_ids = entity_ids = set(
            manager.no_longer_matching.get(self._entry_id, set())
        )
        return {
            "bridge": _entry_title(self.hass, self._entry_id),
            "entities": _entity_list(self.hass, entity_ids),
        }

    async def async_step_keep(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Keep them shared, as exceptions."""
        return await self._async_resolve(Unmatched.KEEP)

    async def async_step_remove(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Remove them from Apple Home."""
        return await self._async_resolve(Unmatched.REMOVE)

    async def _async_resolve(self, unmatched: Unmatched) -> RepairsFlowResult:
        manager = self.hass.data[DATA_MANAGER]
        await manager.async_resolve_no_longer_matching(
            self._entry_id, unmatched, self._entity_ids
        )
        # Finishing would delete the repair, which also asks about the
        # entities that stopped matching while it was open
        if manager.no_longer_matching.get(self._entry_id):
            return await self.async_step_init()
        return self.async_create_entry(data={})


class NewBridgeRepairFlow(RepairsFlow):
    """Show the code of a bridge Home Assistant added."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the flow."""
        self._entry_id = entry_id

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Start the flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Show how to pair the new bridge."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # Finishing deletes the repair, and nothing raises it again
            if entry_is_paired(self.hass, self._entry_id):
                return self.async_create_entry(data={})
            errors["base"] = "not_paired"
        bridge = _entry_title(self.hass, self._entry_id)
        # The repair stays, so it can be opened again once the bridge runs
        if (pairing := _pairing_placeholders(self.hass, self._entry_id)) is None:
            return self.async_abort(
                reason="not_running", description_placeholders={"bridge": bridge}
            )
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"bridge": bridge, **pairing},
            errors=errors,
        )


class NewAccessoryRepairFlow(RepairsFlow):
    """Add a new TV, camera or lock to Apple Home, or ignore it."""

    def __init__(self, entity_id: str) -> None:
        """Initialize the flow."""
        self._entity_id = entity_id
        self._entry_id: str | None = None
        self._add_task: asyncio.Task[str | None] | None = None
        self._not_added_reason = "not_found"

    @property
    def _name(self) -> str:
        return _entity_name(self.hass, self._entity_id)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Let the user choose."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["add", "ignore"],
            description_placeholders={"name": self._name},
        )

    async def async_step_add(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Pair it on its own, waiting while it starts and gets its code."""
        if self._add_task is None:
            if self.hass.data[DATA_MANAGER].paused:
                return self.async_abort(
                    reason="paused", description_placeholders={"name": self._name}
                )
            self._add_task = self.hass.async_create_task(self._async_add())
        if not self._add_task.done():
            return self.async_show_progress(
                step_id="add",
                progress_action="adding",
                progress_task=self._add_task,
                description_placeholders={"name": self._name},
            )
        add_task, self._add_task = self._add_task, None
        if (entry_id := add_task.result()) is None:
            return self.async_show_progress_done(next_step_id="cannot_add")
        self._entry_id = entry_id
        return self.async_show_progress_done(next_step_id="added")

    async def _async_add(self) -> str | None:
        """Add the accessory and wait until it runs, returning its entry."""
        manager = self.hass.data[DATA_MANAGER]
        # Gone or renamed while the repair was open
        if self.hass.states.get(self._entity_id) is None:
            _LOGGER.warning(
                "Could not add %s to Apple Home: it no longer exists", self._entity_id
            )
            return None
        try:
            entry = await manager.async_create_accessory_entry(self._entity_id)
        except EntryNotCreated as err:
            _LOGGER.warning(
                "Could not add %s to Apple Home: %s", self._entity_id, err.reason
            )
            self._not_added_reason = err.reason
            return None
        if not await manager.async_wait_running(entry.entry_id):
            # The repair asks to check the logs
            _LOGGER.warning(
                "%s was added to Apple Home, but did not start in time",
                self._entity_id,
            )
        return entry.entry_id

    async def async_step_added(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Show the code, without taking the input that led here as an answer."""
        return await self.async_step_pair()

    async def async_step_cannot_add(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Tell that it could not be added, and why if the user can change it."""
        reason = self._not_added_reason
        return self.async_abort(
            reason=reason
            if reason in (ERR_PAUSED, ERR_OPTION_CONFLICT)
            else "cannot_add",
            description_placeholders={"name": self._name},
        )

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Show how to pair it."""
        if user_input is not None or self._entry_id is None:
            return self.async_create_entry(data={})
        # Something else added and paired it meanwhile
        if entry_is_paired(self.hass, self._entry_id):
            return self.async_abort(
                reason="already_paired", description_placeholders={"name": self._name}
            )
        # It did not start in time, or failed to
        if (pairing := _pairing_placeholders(self.hass, self._entry_id)) is None:
            return self.async_abort(
                reason="not_running", description_placeholders={"name": self._name}
            )
        return self.async_show_form(
            step_id="pair",
            description_placeholders={"name": self._name, **pairing},
        )

    async def async_step_ignore(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Stop suggesting it."""
        # A rename meanwhile raised the repair again under the new name
        if (
            self.hass.states.get(self._entity_id) is not None
            or er.async_get(self.hass).async_get(self._entity_id) is not None
        ):
            self.hass.data[DATA_MANAGER].async_dismiss_suggestion(self._entity_id)
        return self.async_create_entry(data={})


class OptionConflictRepairFlow(RepairsFlow):
    """Pick the options an entity uses everywhere, of the ones its entries had."""

    def __init__(self, entity_id: str) -> None:
        """Initialize the flow."""
        self._entity_id = entity_id

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Start the flow."""
        return await self.async_step_choose()

    async def async_step_choose(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Show each entry's options and let the user choose."""
        manager = self.hass.data[DATA_MANAGER]
        name = _entity_name(self.hass, self._entity_id)
        if (entry_ids := manager.option_conflicts.get(self._entity_id)) is None:
            return self.async_abort(
                reason="resolved", description_placeholders={"name": name}
            )
        # One removed while the form was open is no choice any more
        entry_ids = [
            entry_id
            for entry_id in entry_ids
            if self.hass.config_entries.async_get_entry(entry_id)
        ]
        # Only one left uses its options, as the next reconcile settles
        if len(entry_ids) < 2:
            return self.async_abort(
                reason="resolved", description_placeholders={"name": name}
            )
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input["entry_id"] in entry_ids:
                await manager.async_resolve_option_conflict(
                    self._entity_id, user_input["entry_id"]
                )
                return self.async_create_entry(data={})
            errors["base"] = "entry_removed"
        entries = []
        for entry_id in entry_ids:
            options = manager.entity_config_for(entry_id).get(self._entity_id, {})
            settings = ", ".join(
                f"{key}: {'••••' if key in SECRETS else value}"
                for key, value in sorted(options.items())
            )
            entries.append(f"- {_entry_title(self.hass, entry_id)}: {settings or '-'}")
        return self.async_show_form(
            step_id="choose",
            data_schema=probatio.Schema(
                {
                    probatio.Required("entry_id"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=entry_id,
                                    label=_entry_title(self.hass, entry_id),
                                )
                                for entry_id in entry_ids
                            ]
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={"name": name, "entries": "\n".join(entries)},
        )


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the flow that fixes an issue."""
    if TYPE_CHECKING:
        assert data is not None
    if issue_id.startswith(ISSUE_NO_LONGER_MATCHES):
        return NoLongerMatchesRepairFlow(data["entry_id"])
    if issue_id.startswith(ISSUE_NEW_BRIDGE):
        return NewBridgeRepairFlow(data["entry_id"])
    if issue_id.startswith(ISSUE_NEW_ACCESSORY):
        return NewAccessoryRepairFlow(data[CONF_ENTITY_ID])
    if issue_id.startswith(ISSUE_OPTION_CONFLICT):
        return OptionConflictRepairFlow(data[CONF_ENTITY_ID])
    raise ValueError(f"Unknown issue {issue_id}")
