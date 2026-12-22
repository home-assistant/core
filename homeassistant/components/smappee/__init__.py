"""The Smappee integration."""
# pylint: disable=home-assistant-use-runtime-data  # Uses legacy hass.data[DOMAIN] pattern

import logging

import probatio
from pysmappee import Smappee, helper, mqtt
from pysmappee.api import SmappeeLocalApi
from requests.exceptions import RequestException

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_IP_ADDRESS,
    CONF_PLATFORM,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, OAuth2TokenRequestBaseError
from homeassistant.helpers import config_entry_oauth2_flow, config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import Throttle

from . import api, config_flow
from .const import (
    AUTHORIZE_URL,
    CONF_SERIALNUMBER,
    DOMAIN,
    MIN_TIME_BETWEEN_UPDATES,
    PLATFORMS,
    TOKEN_URL,
)

_LOGGER = logging.getLogger(__name__)

type SmappeeConfigEntry = ConfigEntry[SmappeeBase]

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {
                probatio.Required(CONF_CLIENT_ID): cv.string,
                probatio.Required(probatio.Secret(CONF_CLIENT_SECRET)): cv.string,
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Smappee component."""
    hass.data[DOMAIN] = {}

    if DOMAIN not in config:
        return True

    client_id = config[DOMAIN][CONF_CLIENT_ID]
    hass.data[DOMAIN][client_id] = {}

    # decide platform
    platform = "PRODUCTION"
    if client_id == "homeassistant_f2":
        platform = "ACCEPTANCE"
    elif client_id == "homeassistant_f3":
        platform = "DEVELOPMENT"

    hass.data[DOMAIN][CONF_PLATFORM] = platform

    config_flow.SmappeeFlowHandler.async_register_implementation(
        hass,
        config_entry_oauth2_flow.LocalOAuth2Implementation(
            hass,
            DOMAIN,
            config[DOMAIN][CONF_CLIENT_ID],
            config[DOMAIN][CONF_CLIENT_SECRET],
            AUTHORIZE_URL[platform],
            TOKEN_URL[platform],
        ),
    )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: SmappeeConfigEntry) -> None:
    """Set up Smappee from a zeroconf or config entry."""
    if CONF_IP_ADDRESS in entry.data:
        if helper.is_smappee_genius(entry.data[CONF_SERIALNUMBER]):
            # next generation: local mqtt broker
            smappee_mqtt = mqtt.SmappeeLocalMqtt(
                serial_number=entry.data[CONF_SERIALNUMBER]
            )
            await hass.async_add_executor_job(smappee_mqtt.start_and_wait_for_config)
            smappee = Smappee(
                api=smappee_mqtt, serialnumber=entry.data[CONF_SERIALNUMBER]
            )
        else:
            # legacy devices through local api
            smappee_api = SmappeeLocalApi(ip=entry.data[CONF_IP_ADDRESS])
            smappee = Smappee(
                api=smappee_api, serialnumber=entry.data[CONF_SERIALNUMBER]
            )
        await hass.async_add_executor_job(smappee.load_local_service_location)
    else:
        implementation = (
            await config_entry_oauth2_flow.async_get_config_entry_implementation(
                hass, entry
            )
        )

        session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)
        # Token request errors map to ConfigEntryAuthFailed/ConfigEntryNotReady
        await session.async_ensure_token_valid()

        smappee_api = api.ConfigEntrySmappeeApi(hass, entry, session)

        smappee = Smappee(api=smappee_api)
        try:
            await hass.async_add_executor_job(smappee.load_service_locations)
        except OAuth2TokenRequestBaseError:
            # Already maps to a setup retry or a reauth.
            await hass.async_add_executor_job(smappee.close)
            raise
        except OSError as err:
            # Request errors, a token refresh timeout and MQTT connection errors.
            # Don't leave MQTT connections of a partly loaded instance behind.
            await hass.async_add_executor_job(smappee.close)
            raise ConfigEntryNotReady(
                "Error while loading the Smappee service locations"
            ) from err

    entry.runtime_data = SmappeeBase(hass, smappee)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: SmappeeConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await hass.async_add_executor_job(entry.runtime_data.smappee.close)


class SmappeeBase:
    """An object to hold the PySmappee instance."""

    def __init__(self, hass: HomeAssistant, smappee: Smappee) -> None:
        """Initialize the Smappee API wrapper class."""
        self.hass = hass
        self.smappee = smappee

    @Throttle(MIN_TIME_BETWEEN_UPDATES)
    async def async_update(self) -> None:
        """Update all Smappee trends and appliance states."""
        try:
            await self.hass.async_add_executor_job(
                self.smappee.update_trends_and_appliance_states
            )
        except (RequestException, TimeoutError) as err:
            _LOGGER.warning(
                "Error while updating Smappee data, retrying on next update: %s", err
            )
