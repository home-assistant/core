"""Issues for the deprecated Emby YAML configuration."""

from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.redact import async_redact_data
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import yaml as yaml_util

from .const import DEFAULT_PORT, DEFAULT_SSL_PORT, DOMAIN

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
def async_create_import_failed_issue(
    hass: HomeAssistant, reason: str, config: ConfigType
) -> None:
    """Create an issue for a YAML configuration that failed to import."""
    port = config.get(CONF_PORT) or (
        DEFAULT_SSL_PORT if config[CONF_SSL] else DEFAULT_PORT
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"deprecated_yaml_import_issue_{reason}_{config[CONF_HOST]}_{port}",
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key=f"deprecated_yaml_import_issue_{reason}",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": "Emby",
            "config": yaml_util.dump(
                async_redact_data({MEDIA_PLAYER_DOMAIN: config}, {CONF_API_KEY})
            ),
        },
    )
