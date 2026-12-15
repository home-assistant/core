"""Issues for the deprecated Emby YAML configuration."""

from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

BREAKS_IN_HA_VERSION = "2027.7.0"


@callback
def async_create_deprecated_yaml_issue(hass: HomeAssistant) -> None:
    """Create an issue asking to remove the imported YAML configuration."""
    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={"domain": DOMAIN, "integration_title": "Emby"},
    )


@callback
def async_create_import_failed_issue(hass: HomeAssistant, reason: str) -> None:
    """Create an issue for a YAML configuration that failed to import."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"deprecated_yaml_import_issue_{reason}",
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key=f"deprecated_yaml_import_issue_{reason}",
        translation_placeholders={"domain": DOMAIN, "integration_title": "Emby"},
    )
