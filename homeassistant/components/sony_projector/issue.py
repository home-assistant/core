"""Issues for the deprecated Sony Projector YAML configuration."""

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PLATFORM
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import yaml as yaml_util

from .const import DEFAULT_NAME, DOMAIN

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
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": DEFAULT_NAME,
        },
    )


@callback
def async_create_import_failed_issue(hass: HomeAssistant, config: ConfigType) -> None:
    """Create an issue for a YAML configuration that failed to import."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"deprecated_yaml_import_issue_cannot_connect_{config[CONF_HOST]}",
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.ERROR,
        translation_key="deprecated_yaml_import_issue_cannot_connect",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": DEFAULT_NAME,
            # Other options, such as scan_interval, may not be YAML serializable.
            "config": yaml_util.dump(
                {
                    SWITCH_DOMAIN: {
                        CONF_PLATFORM: DOMAIN,
                        CONF_HOST: config[CONF_HOST],
                        CONF_NAME: config[CONF_NAME],
                    }
                }
            ),
        },
    )
