"""DataUpdateCoordinator for the ecobee integration."""

from datetime import timedelta
from typing import TYPE_CHECKING, override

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
    InvalidTokenError,
)

from homeassistant.const import CONF_API_KEY, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import CONF_REFRESH_TOKEN, DOMAIN, LOGGER

if TYPE_CHECKING:
    from . import EcobeeConfigEntry

MIN_TIME_BETWEEN_UPDATES = timedelta(seconds=180)


class EcobeeDataUpdateCoordinator(DataUpdateCoordinator[None]):
    """Coordinator for fetching data from ecobee.com and refreshing tokens."""

    config_entry: EcobeeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: EcobeeConfigEntry,
        ecobee: Ecobee,
    ) -> None:
        """Initialize the ecobee data update coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=MIN_TIME_BETWEEN_UPDATES,
        )
        self.ecobee = ecobee
        self._last_refresh = dt_util.utcnow()

    @override
    async def _async_update_data(self) -> None:
        """Fetch the latest data from ecobee.com."""
        self._last_refresh = dt_util.utcnow()
        refreshed = False
        while True:
            try:
                updated = await self.hass.async_add_executor_job(self.ecobee.update)
                LOGGER.debug("Updating ecobee")
            except ExpiredTokenError as err:
                if refreshed:
                    raise UpdateFailed(
                        translation_domain=DOMAIN,
                        translation_key="failed_to_refresh_tokens",
                    ) from err
                LOGGER.debug("Refreshing expired ecobee tokens")
                if not await self.async_refresh_tokens():
                    raise UpdateFailed(
                        translation_domain=DOMAIN,
                        translation_key="failed_to_refresh_tokens",
                    ) from err
                refreshed = True
                continue
            except InvalidTokenError as err:
                if self.ecobee.config and self.ecobee.config.get(ECOBEE_USERNAME):
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN,
                        translation_key="credentials_rejected",
                    ) from err
                raise ConfigEntryError(
                    translation_domain=DOMAIN,
                    translation_key="credentials_rejected",
                ) from err
            except (EcobeeConnectionError, EcobeeApiError) as err:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="update_failed",
                ) from err

            if updated is False:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="update_failed",
                )
            return

    async def update(self, no_throttle: bool = False) -> None:
        """Request a data refresh when explicitly requested or throttle elapsed."""
        if not no_throttle and isinstance(self.last_exception, ConfigEntryAuthFailed):
            return
        if (
            no_throttle
            or dt_util.utcnow() - self._last_refresh >= MIN_TIME_BETWEEN_UPDATES
        ):
            await self.async_refresh()

    async def async_refresh_tokens(self) -> bool:
        """Refresh ecobee tokens and persist rotated credentials to the config entry."""
        LOGGER.debug("Refreshing ecobee tokens and updating config entry")
        try:
            success = await self.hass.async_add_executor_job(self.ecobee.refresh_tokens)
        except EcobeeAuthMfaRequiredError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="mfa_reauthentication_needed",
            ) from err
        except (EcobeeAuthFailedError, InvalidTokenError) as err:
            if self.ecobee.config and self.ecobee.config.get(ECOBEE_USERNAME):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="credentials_rejected",
                ) from err
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="credentials_rejected",
            ) from err
        except EcobeeAuthUnknownError, EcobeeConnectionError, EcobeeApiError:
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
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data=data,
            )
            return True
        LOGGER.error("Error refreshing ecobee tokens")
        return False
