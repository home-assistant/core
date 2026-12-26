"""Nintendo parental controls data coordinator."""

from datetime import timedelta
from http import HTTPStatus
import logging
from typing import override

from aiohttp import ClientError
from pynintendoauth.exceptions import (
    HttpException,
    InvalidOAuthConfigurationException,
    InvalidSessionTokenException,
)
from pynintendoparental import Authenticator, NintendoParental
from pynintendoparental.device import Device
from pynintendoparental.exceptions import NoDevicesFoundException

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.typing import UNDEFINED
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

type NintendoParentalControlsConfigEntry = ConfigEntry[NintendoUpdateCoordinator]

_LOGGER = logging.getLogger(__name__)
UPDATE_INTERVAL = timedelta(seconds=60)


def nintendo_device_info(device: Device) -> DeviceInfo:
    """Return the device info of a console."""
    # Until a console's first update succeeds, the library still holds
    # its entry from the device list, which nests these under "device".
    extra = device.extra.get("device", device.extra)
    return DeviceInfo(
        identifiers={(DOMAIN, device.device_id)},
        manufacturer="Nintendo",
        name=device.name,
        sw_version=extra.get("firmwareVersion", {}).get("displayedVersion"),
        model=device.model,
        model_id=device.generation,
        serial_number=extra.get("serialNumber"),
    )


class NintendoUpdateCoordinator(DataUpdateCoordinator[None]):
    """Nintendo data update coordinator."""

    config_entry: NintendoParentalControlsConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        authenticator: Authenticator,
        config_entry: NintendoParentalControlsConfigEntry,
    ) -> None:
        """Initialize update coordinator."""
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
            config_entry=config_entry,
        )
        self.api = NintendoParental(
            authenticator, hass.config.time_zone, hass.config.language
        )
        self._authenticator = authenticator
        self._unavailable_devices: set[str] = set()

    async def _async_check_session_token(self) -> None:
        """Start reauth if Nintendo no longer accepts the session token."""
        # Nintendo sometimes rejects a valid access token, so a rejection alone
        # is retried; only a refused login with the stored session token means
        # the session itself is gone.
        try:
            await self._authenticator.async_complete_login(use_session_token=True)
        except (
            InvalidSessionTokenException,
            InvalidOAuthConfigurationException,
        ) as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_expired",
            ) from err
        except (HttpException, ClientError, TimeoutError) as err:
            _LOGGER.debug("Could not check the session token: %s", err)

    def device_available(self, device_id: str) -> bool:
        """Return if the device was updated in the last poll."""
        return device_id not in self._unavailable_devices

    @override
    async def _async_update_data(self) -> None:
        """Update data from Nintendo's API."""
        try:
            await self.api.discover_devices()
        except InvalidOAuthConfigurationException as err:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except NoDevicesFoundException as err:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="no_devices_found",
            ) from err
        except InvalidSessionTokenException as err:
            await self._async_check_session_token()
            _LOGGER.debug("Session token invalid, will renew on next update")
            raise UpdateFailed from err
        except HttpException as err:
            if err.error_code == "update_required":
                raise ConfigEntryError(
                    translation_domain=DOMAIN,
                    translation_key="update_required",
                ) from err
            if err.status_code == HTTPStatus.UNAUTHORIZED:
                await self._async_check_session_token()
            raise UpdateFailed(retry_after=900) from err
        # Forget consoles that are no longer on the account.
        self._unavailable_devices &= set(self.api.devices)
        for device in self.api.devices.values():
            # Record each result as it comes, so a later device that aborts the
            # poll can't undo it (and repeat its log message next poll).
            was_unavailable = device.device_id in self._unavailable_devices
            try:
                await device.update()
            except InvalidSessionTokenException as err:
                await self._async_check_session_token()
                _LOGGER.debug("Session token invalid, will renew on next update")
                raise UpdateFailed from err
            except (HttpException, ClientError, TimeoutError) as err:
                if (
                    isinstance(err, HttpException)
                    and err.status_code == HTTPStatus.UNAUTHORIZED
                ):
                    await self._async_check_session_token()
                self._unavailable_devices.add(device.device_id)
                if not was_unavailable:
                    _LOGGER.info(
                        "Updating Nintendo device %s failed, marking it unavailable: %s",
                        device.name,
                        err,
                    )
            else:
                self._async_update_device_registry(device)
                if was_unavailable:
                    self._unavailable_devices.discard(device.device_id)
                    _LOGGER.info("Nintendo device %s is available again", device.name)

    def _async_update_device_registry(self, device: Device) -> None:
        """Write a console's updated details, like its firmware, to the registry."""
        device_registry = dr.async_get(self.hass)
        device_entry = device_registry.async_get_device_by_identifier(
            (DOMAIN, device.device_id), self.config_entry.entry_id
        )
        if device_entry is None:
            # Not set up yet: the entities will register the current details.
            return
        info = nintendo_device_info(device)
        # The registry only writes values that changed. Keep a known value
        # rather than clearing it if an update leaves it out.
        device_registry.async_update_device(
            device_entry.id,
            name=info.get("name") or UNDEFINED,
            sw_version=info.get("sw_version") or UNDEFINED,
            model=info.get("model") or UNDEFINED,
            model_id=info.get("model_id") or UNDEFINED,
            serial_number=info.get("serial_number") or UNDEFINED,
        )
