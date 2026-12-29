"""Repairs for HomeKit: the issues Apple Home raises."""

from collections.abc import Iterable
from typing import TYPE_CHECKING

from homeassistant.const import CONF_ENTITY_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, MANAGEMENT_MANUAL
from .models import HomeKitConfigEntry

if TYPE_CHECKING:
    from .manager import AppleHomeManager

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
                    "entities": "\n".join(
                        f"- {_entity_name(hass, entity_id)} ({entity_id})"
                        for entity_id in sorted(entities)
                    ),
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
