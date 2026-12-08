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


def _entry_title(hass: HomeAssistant, entry_id: str) -> str:
    entry = hass.config_entries.async_get_entry(entry_id)
    return entry.title if entry else entry_id


def _entity_names(hass: HomeAssistant, entity_ids: Iterable[str]) -> list[str]:
    return [
        state.name if (state := hass.states.get(entity_id)) else entity_id
        for entity_id in sorted(entity_ids)
    ]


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
                        f"- {name} ({entity_id})"
                        for name, entity_id in zip(
                            _entity_names(hass, entities), sorted(entities), strict=True
                        )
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
        state = hass.states.get(entity_id)
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{ISSUE_NEW_ACCESSORY}_{entity_id}",
            data={CONF_ENTITY_ID: entity_id},
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_NEW_ACCESSORY,
            translation_placeholders={"name": state.name if state else entity_id},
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


@callback
def async_delete_new_bridge_issue(hass: HomeAssistant, entry_id: str) -> None:
    """Drop the reminder to pair a bridge."""
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_NEW_BRIDGE}_{entry_id}")


@callback
def async_delete_bridge_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Drop every repair about a bridge."""
    for issue in (ISSUE_NO_LONGER_MATCHES, ISSUE_NEW_BRIDGE, ISSUE_BRIDGE_FULL):
        ir.async_delete_issue(hass, DOMAIN, f"{issue}_{entry_id}")
