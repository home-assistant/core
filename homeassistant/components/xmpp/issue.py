"""Issues for XMPP integration."""

from typing import Any

from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN
from homeassistant.const import CONF_NAME, CONF_PASSWORD, CONF_SENDER
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.redact import async_redact_data
from homeassistant.util import yaml as yaml_util

from .const import DOMAIN


@callback
def async_deprecate_yaml_issue(
    hass: HomeAssistant, config: dict[str, Any], *, import_success: bool = True
) -> None:
    """Deprecate yaml issue."""
    if import_success:
        async_create_issue(
            hass,
            HOMEASSISTANT_DOMAIN,
            f"deprecated_yaml_{DOMAIN}",
            is_fixable=False,
            issue_domain=DOMAIN,
            breaks_in_ha_version="2027.7.0",
            severity=IssueSeverity.WARNING,
            translation_key="deprecated_yaml",
            translation_placeholders={
                "domain": DOMAIN,
                "integration_title": "XMPP",
            },
        )
    else:
        async_create_issue(
            hass,
            DOMAIN,
            (
                f"deprecated_yaml_import_issue_error_"
                f"{config.get(CONF_NAME, 'unknown')}_{config[CONF_SENDER]}"
            ),
            breaks_in_ha_version="2027.7.0",
            is_fixable=False,
            severity=IssueSeverity.WARNING,
            translation_key="deprecated_yaml_import_issue_error",
            translation_placeholders={
                "url": f"/config/integrations/dashboard/add?domain={DOMAIN}",
                "config": yaml_util.dump(
                    async_redact_data({NOTIFY_DOMAIN: config}, {CONF_PASSWORD})
                ),
            },
        )
