"""Repairs for the Slide Local integration."""

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import SlideConfigEntry

ISSUE_ID = "device_mismatch"


def create_device_mismatch_issue(
    hass: HomeAssistant,
    config_entry: SlideConfigEntry,
    host: str,
    expected_mac: str,
    actual_mac: str,
) -> None:
    """Create an issue when the configured host responds as another device."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{ISSUE_ID}_{config_entry.entry_id}",
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_ID,
        translation_placeholders={
            "actual_mac": actual_mac,
            "expected_mac": expected_mac,
            "host": host,
        },
        config_entry_id=config_entry.entry_id,
    )


def delete_device_mismatch_issue(
    hass: HomeAssistant, config_entry: SlideConfigEntry
) -> None:
    """Delete the device mismatch issue after the expected device responds."""
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_ID}_{config_entry.entry_id}")
