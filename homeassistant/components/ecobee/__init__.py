"""Support for ecobee."""

from datetime import timedelta

from pyecobee import (
    ECOBEE_API_KEY,
    ECOBEE_PASSWORD,
    ECOBEE_REFRESH_TOKEN,
    ECOBEE_USERNAME,
    Ecobee,
    EcobeeApiError,
    EcobeeAuthFailedError,
    EcobeeAuthMfaRequiredError,
    EcobeeAuthUnknownError,
    EcobeeConnectionError,
    ExpiredTokenError,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import Throttle

from .const import CONF_REFRESH_TOKEN, DOMAIN, LOGGER, PLATFORMS
from .services import async_setup_services

MIN_TIME_BETWEEN_UPDATES = timedelta(seconds=180)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type EcobeeConfigEntry = ConfigEntry[EcobeeData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the ecobee integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EcobeeConfigEntry) -> None:
    """Set up ecobee via a config entry."""
    api_key = entry.data.get(CONF_API_KEY)
    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    refresh_token = entry.data[CONF_REFRESH_TOKEN]

    runtime_data = EcobeeData(
        hass,
        entry,
        api_key=api_key,
        username=username,
        password=password,
        refresh_token=refresh_token,
    )

    if not await runtime_data.refresh():
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="failed_to_refresh_tokens",
        )

    try:
        await runtime_data.update()
    except (EcobeeConnectionError, EcobeeApiError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="update_failed",
        ) from err

    if runtime_data.ecobee.thermostats is None:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="no_devices_found",
        )

    entry.runtime_data = runtime_data

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


class EcobeeData:
    """Handle getting the latest data from ecobee.com so platforms can use it.

    Also handle refreshing tokens and updating config entry with refreshed tokens.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: EcobeeConfigEntry,
        api_key: str | None = None,
        username: str | None = None,
        password: str | None = None,
        refresh_token: str | None = None,
    ) -> None:
        """Initialize the Ecobee data object."""
        self._hass = hass
        self.entry = entry

        if api_key:
            self.ecobee = Ecobee(
                config={ECOBEE_API_KEY: api_key, ECOBEE_REFRESH_TOKEN: refresh_token}
            )
        elif username and password:
            self.ecobee = Ecobee(
                config={
                    ECOBEE_USERNAME: username,
                    ECOBEE_PASSWORD: password,
                    ECOBEE_REFRESH_TOKEN: refresh_token,
                }
            )
        else:
            raise ValueError("No ecobee credentials provided")

    @Throttle(MIN_TIME_BETWEEN_UPDATES)
    async def update(self):
        """Get the latest data from ecobee.com."""
        try:
            await self._hass.async_add_executor_job(self.ecobee.update)
            LOGGER.debug("Updating ecobee")
        except ExpiredTokenError:
            LOGGER.debug("Refreshing expired ecobee tokens")
            await self.refresh()

    async def refresh(self) -> bool:
        """Refresh ecobee tokens and update config entry."""
        LOGGER.debug("Refreshing ecobee tokens and updating config entry")
        try:
            success = await self._hass.async_add_executor_job(
                self.ecobee.refresh_tokens
            )
        except EcobeeAuthMfaRequiredError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="mfa_reauthentication_needed",
            ) from err
        except EcobeeAuthFailedError as err:
            if self.ecobee.config and self.ecobee.config.get(ECOBEE_USERNAME):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="credentials_rejected",
                ) from err
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="credentials_rejected",
            ) from err
        except EcobeeAuthUnknownError:
            LOGGER.exception("Unexpected error refreshing ecobee tokens")
            return False

        if success and self.ecobee.config:
            data = {}
            if self.ecobee.config.get(ECOBEE_API_KEY):
                data = {
                    CONF_API_KEY: self.ecobee.config[ECOBEE_API_KEY],
                    CONF_REFRESH_TOKEN: self.ecobee.config[ECOBEE_REFRESH_TOKEN],
                }
            elif self.ecobee.config.get(ECOBEE_USERNAME) and self.ecobee.config.get(
                ECOBEE_PASSWORD
            ):
                data = {
                    CONF_USERNAME: self.ecobee.config[ECOBEE_USERNAME],
                    CONF_PASSWORD: self.ecobee.config[ECOBEE_PASSWORD],
                    CONF_REFRESH_TOKEN: self.ecobee.config[ECOBEE_REFRESH_TOKEN],
                }
            self._hass.config_entries.async_update_entry(
                self.entry,
                data=data,
            )
            return True
        LOGGER.error("Error refreshing ecobee tokens")
        return False


async def async_unload_entry(hass: HomeAssistant, entry: EcobeeConfigEntry) -> None:
    """Unload the config entry and platforms."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
