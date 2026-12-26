"""Config flow for Hikvision integration."""

from collections.abc import Mapping
import logging
from typing import Any, override
import uuid

import probatio
from pyhik.hikvision import HikCamera
import requests

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_CONFIRMED_ID,
    CONF_DERIVED_ID,
    CONF_RANDOM_ID,
    DEFAULT_PORT,
    DOMAIN,
)
from .identity import (
    async_record_random_id,
    confirmed_id,
    current_own_ids,
    is_random_id_made_up,
    needs_device_confirmation,
    unconfirmed_id_issue_id,
)

_LOGGER = logging.getLogger(__name__)


async def _async_connect(
    hass: HomeAssistant,
    host: str,
    port: int,
    username: str,
    password: str,
    ssl: bool,
    verify_ssl: bool,
) -> HikCamera:
    """Connect to a device and read its identity."""
    protocol = "https" if ssl else "http"
    return await hass.async_add_executor_job(
        HikCamera, f"{protocol}://{host}", port, username, password, verify_ssl
    )


class HikvisionConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Hikvision."""

    VERSION = 1
    MINOR_VERSION = 1

    # The new credentials, while the reauthentication asks about the device.
    _confirmed_input: dict[str, Any]
    # What records the confirmation of the device that answered (see confirmed_id).
    _confirmed_id: str | bool = True

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host = user_input[CONF_HOST]
            port = user_input[CONF_PORT]
            username = user_input[CONF_USERNAME]
            password = user_input[CONF_PASSWORD]
            ssl = user_input[CONF_SSL]
            verify_ssl = user_input[CONF_VERIFY_SSL]

            try:
                camera = await _async_connect(
                    self.hass, host, port, username, password, ssl, verify_ssl
                )
            except requests.exceptions.RequestException:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                device_id = camera.get_id
                device_name = camera.get_name
                if device_id is None:
                    errors["base"] = (
                        "invalid_auth" if camera.auth_failed else "cannot_connect"
                    )
                else:
                    # pyHik gives a UUID object for a device whose own ID it made up;
                    # a unique ID must be a string.
                    await self.async_set_unique_id(str(device_id))
                    self._abort_if_unique_id_configured()
                    # Entries keeping a made-up ID know the device by these too.
                    if any(
                        self.unique_id
                        in (
                            str(entry.unique_id),
                            entry.data.get(CONF_CONFIRMED_ID),
                            entry.data.get(CONF_DERIVED_ID),
                            *current_own_ids(self.hass, entry),
                        )
                        for entry in self._async_current_entries()
                    ):
                        return self.async_abort(reason="already_configured")

                    return self.async_create_entry(
                        title=device_name or host,
                        data={
                            CONF_HOST: host,
                            CONF_PORT: port,
                            CONF_USERNAME: username,
                            CONF_PASSWORD: password,
                            CONF_SSL: ssl,
                            CONF_VERIFY_SSL: verify_ssl,
                            # Known only now: the ID is stored as a string.
                            CONF_RANDOM_ID: is_random_id_made_up(device_id),
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_HOST): str,
                    probatio.Required(CONF_PORT, default=DEFAULT_PORT): int,
                    probatio.Required(CONF_USERNAME): str,
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
                    probatio.Required(CONF_SSL, default=False): bool,
                    probatio.Required(CONF_VERIFY_SSL, default=True): bool,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle the device rejecting the stored credentials."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for new credentials."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None:
            try:
                camera = await _async_connect(
                    self.hass,
                    reauth_entry.data[CONF_HOST],
                    reauth_entry.data[CONF_PORT],
                    user_input[CONF_USERNAME],
                    user_input[CONF_PASSWORD],
                    reauth_entry.data[CONF_SSL],
                    # Entries created before the option existed only verified when
                    # using SSL.
                    reauth_entry.data.get(CONF_VERIFY_SSL, reauth_entry.data[CONF_SSL]),
                )
            except requests.exceptions.RequestException:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                if (device_id := camera.get_id) is None:
                    errors["base"] = (
                        "invalid_auth" if camera.auth_failed else "cannot_connect"
                    )
                else:
                    # As the setup does, which a rejection may have stopped first.
                    async_record_random_id(
                        self.hass, reauth_entry, device_id, learn_derived=False
                    )
                    if needs_device_confirmation(reauth_entry, device_id):
                        # Made up for it, or another device's at its address.
                        self._confirmed_input = user_input
                        self._confirmed_id = confirmed_id(device_id)
                        return await self.async_step_reauth_confirm_device()
                    # Only an ID the device gave can be checked against it: not
                    # one recorded as made up, unless the device gives its own and
                    # only the user confirmed that.
                    if reauth_entry.unique_id is not None and (
                        not reauth_entry.data.get(CONF_RANDOM_ID)
                        or (
                            reauth_entry.data.get(CONF_CONFIRMED_ID)
                            and not isinstance(device_id, uuid.UUID)
                        )
                    ):
                        await self.async_set_unique_id(str(device_id))
                        # As text: an entry from before the user flow stored its ID
                        # may have kept pyHik's UUID object.
                        if str(reauth_entry.unique_id) != self.unique_id:
                            return self.async_abort(reason="wrong_device")
                    return self.async_update_reload_and_abort(
                        reauth_entry, data_updates=user_input
                    )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_USERNAME, default=reauth_entry.data[CONF_USERNAME]
                    ): str,
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
                }
            ),
            description_placeholders={"name": reauth_entry.title},
            errors=errors,
        )

    async def async_step_reauth_confirm_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask whether the device that answers is the entry's, and save if it is.

        The entry's ID looks made up, but nothing shows it was: the device answers
        with a made-up ID, which another device at its address could give too.
        """
        reauth_entry = self._get_reauth_entry()
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm_device",
                description_placeholders={"name": reauth_entry.title},
            )
        data = {
            **reauth_entry.data,
            **self._confirmed_input,
            CONF_RANDOM_ID: True,
            CONF_CONFIRMED_ID: self._confirmed_id,
        }
        # Confirmed by the user now: what a setup learned is replaced.
        data.pop(CONF_DERIVED_ID, None)
        # A repair still open for another device would confirm that one instead.
        ir.async_delete_issue(
            self.hass, DOMAIN, unconfirmed_id_issue_id(reauth_entry.entry_id)
        )
        return self.async_update_reload_and_abort(reauth_entry, data=data)
