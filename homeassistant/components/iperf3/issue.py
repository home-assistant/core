"""Issues for Iperf3 integration."""

from typing import Any

from homeassistant.const import CONF_HOST, CONF_HOSTS
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.util import yaml as yaml_util

from .const import DOMAIN
from .services import Iperf3Service


@callback
def async_deprecate_yaml_issue(
    hass: HomeAssistant, config: dict[str, Any], *, import_success: bool = True
) -> None:
    """Deprecate yaml issue."""
    if import_success:
        async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_{DOMAIN}",
            is_fixable=False,
            breaks_in_ha_version="2027.7.0",
            severity=IssueSeverity.WARNING,
            translation_key="deprecated_yaml",
            translation_placeholders={
                "domain": DOMAIN,
                "integration_title": "Iperf3",
                "action": f"{DOMAIN}.{Iperf3Service.SPEEDTEST}",
            },
        )

    else:
        async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_import_issue_error_{config[CONF_HOST]}",
            is_fixable=False,
            breaks_in_ha_version="2027.7.0",
            severity=IssueSeverity.WARNING,
            translation_key="deprecated_yaml_import_issue_error",
            translation_placeholders={
                "domain": DOMAIN,
                "integration_title": "Iperf3",
                "url": f"/config/integrations/dashboard/add?domain={DOMAIN}",
                "config": yaml_util.dump({DOMAIN: {CONF_HOSTS: [config]}}),
            },
        )
