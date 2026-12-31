"""Integrate with NO-IP Dynamic DNS service."""

from datetime import datetime, timedelta
import logging

from aiohttp import ClientError
import probatio

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import CONF_DOMAIN, CONF_PASSWORD, CONF_TIMEOUT, CONF_USERNAME
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.typing import ConfigType

from .const import DEFAULT_TIMEOUT, DOMAIN
from .helpers import NoIpError, NoIpRejectedError, update_no_ip

_LOGGER = logging.getLogger(__name__)

INTERVAL = timedelta(minutes=5)

YAML_BREAKS_IN_HA_VERSION = "2027.8.0"

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {
                probatio.Required(CONF_DOMAIN): cv.string,
                probatio.Required(CONF_USERNAME): cv.string,
                probatio.Required(probatio.Secret(CONF_PASSWORD)): cv.string,
                probatio.Optional(CONF_TIMEOUT): cv.positive_int,
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)

type NoIpConfigEntry = ConfigEntry[None]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Initialize the NO-IP component."""
    if DOMAIN in config:
        hass.async_create_task(_async_import_yaml(hass, config[DOMAIN]))

    return True


async def _async_import_yaml(hass: HomeAssistant, config: ConfigType) -> None:
    """Import the YAML configuration and raise the matching issue."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=config
    )

    if (
        result["type"] is FlowResultType.ABORT
        and (reason := result["reason"]) != "already_configured"
    ):
        async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_import_issue_{reason}",
            breaks_in_ha_version=YAML_BREAKS_IN_HA_VERSION,
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=IssueSeverity.WARNING,
            translation_key=f"deprecated_yaml_import_issue_{reason}",
            translation_placeholders={
                "url": f"/config/integrations/dashboard/add?domain={DOMAIN}"
            },
        )
        return

    async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version=YAML_BREAKS_IN_HA_VERSION,
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": "No-IP.com",
        },
    )


async def async_setup_entry(hass: HomeAssistant, entry: NoIpConfigEntry) -> None:
    """Set up No-IP.com from a config entry."""
    domain = entry.data[CONF_DOMAIN]
    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    # Only entries imported from YAML can have a custom timeout
    timeout = entry.data.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)
    session = async_get_clientsession(hass)

    try:
        await update_no_ip(session, domain, username, password, timeout)
    except NoIpRejectedError as err:
        # No-IP blocks clients that keep sending rejected updates
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="update_rejected",
            translation_placeholders={"domain": domain},
        ) from err
    except NoIpError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="update_failed",
            translation_placeholders={"domain": domain},
        ) from err
    except (ClientError, TimeoutError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="connection_error",
            translation_placeholders={"domain": domain},
        ) from err

    async def update_domain_interval(now: datetime) -> None:
        """Update the NO-IP entry."""
        try:
            await update_no_ip(session, domain, username, password, timeout)
        except NoIpError as err:
            _LOGGER.warning("Updating NO-IP failed: %s => %s", domain, err)
        except ClientError:
            _LOGGER.warning("Can't connect to NO-IP API")
        except TimeoutError:
            _LOGGER.warning("Timeout from NO-IP API for domain: %s", domain)

    entry.async_on_unload(
        async_track_time_interval(hass, update_domain_interval, INTERVAL)
    )


async def async_unload_entry(hass: HomeAssistant, entry: NoIpConfigEntry) -> None:
    """Unload a config entry."""
