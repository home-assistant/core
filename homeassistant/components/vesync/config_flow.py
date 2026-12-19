"""Config flow utilities."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio
from pyvesync import VeSync
from pyvesync.mfa import (
    MFAAccountLockedError,
    MFAError,
    MFAInvalidCodeError,
    MFARateLimitError,
)
from pyvesync.utils.errors import VeSyncError, VeSyncMFARequiredError

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_COUNTRY_CODE, CONF_OTP_CODE, DOMAIN
from .session import SESSION_KEYS, session_data

_LOGGER = logging.getLogger(__name__)

DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): cv.string,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): cv.string,
    }
)


class VeSyncFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1
    MINOR_VERSION = 3

    def __init__(self) -> None:
        """Initialize pending authentication data."""
        super().__init__()
        self._mfa_input: dict[str, Any] = {}
        self._mfa_mode = ""

    @callback
    def _show_form(self, errors: dict[str, str] | None = None) -> ConfigFlowResult:
        """Show form to the user."""
        return self.async_show_form(
            step_id="user",
            data_schema=DATA_SCHEMA,
            errors=errors or {},
        )

    async def _async_try_login(self, username: str, password: str) -> str | None:
        """Log in to VeSync and return the account ID, or None on failure."""
        manager = VeSync(
            username,
            password,
            time_zone=str(self.hass.config.time_zone),
            session=async_get_clientsession(self.hass),
        )
        try:
            await manager.login()
        except VeSyncMFARequiredError:
            raise
        except VeSyncError as e:
            _LOGGER.error("VeSync login failed: %s", str(e))
            return None
        return manager.account_id

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow start."""

        if not user_input:
            return self._show_form()

        username = user_input[CONF_USERNAME]
        password = user_input[CONF_PASSWORD]

        try:
            account_id = await self._async_try_login(username, password)
        except VeSyncMFARequiredError:
            return await self._start_mfa(user_input, "user")
        if account_id is None:
            return self._show_form(errors={"base": "invalid_auth"})

        await self.async_set_unique_id(account_id)
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=username,
            data={CONF_USERNAME: username, CONF_PASSWORD: password},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle re-authentication with vesync."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm re-authentication with vesync."""

        if user_input:
            username = user_input[CONF_USERNAME]
            password = user_input[CONF_PASSWORD]

            time_zone = str(self.hass.config.time_zone)

            manager = VeSync(
                username,
                password,
                time_zone=time_zone,
                session=async_get_clientsession(self.hass),
            )
            try:
                await manager.login()
            except VeSyncMFARequiredError:
                return await self._start_mfa(user_input, "reauth")
            except VeSyncError as e:
                _LOGGER.error("VeSync login failed: %s", str(e))
                return self.async_show_form(
                    step_id="reauth_confirm",
                    data_schema=DATA_SCHEMA,
                    description_placeholders={"name": "VeSync"},
                    errors={"base": "invalid_auth"},
                )

            await self.async_set_unique_id(manager.account_id)
            self._abort_if_unique_id_mismatch(reason="wrong_account")

            return self.async_update_reload_and_abort(
                self._get_reauth_entry(),
                unique_id=manager.account_id,
                data={
                    **{
                        k: v
                        for k, v in self._get_reauth_entry().data.items()
                        if k not in SESSION_KEYS
                    },
                    CONF_USERNAME: username,
                    CONF_PASSWORD: password,
                },
            )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=DATA_SCHEMA,
            description_placeholders={"name": "VeSync"},
            errors={"base": "invalid_auth"},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the VeSync account credentials."""
        errors: dict[str, str] = {}
        reconfigure_entry = self._get_reconfigure_entry()

        if user_input is not None:
            # Without an account ID, the stored username identifies the account
            if (
                not reconfigure_entry.unique_id
                and user_input[CONF_USERNAME] != reconfigure_entry.data[CONF_USERNAME]
            ):
                return self.async_abort(reason="unique_id_mismatch")
            try:
                account_id = await self._async_try_login(
                    user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                )
            except VeSyncMFARequiredError:
                return await self._start_mfa(user_input, "reconfigure")
            if account_id is None:
                errors["base"] = "invalid_auth"
            else:
                await self.async_set_unique_id(account_id)
                if reconfigure_entry.unique_id:
                    self._abort_if_unique_id_mismatch()
                else:
                    self._abort_if_unique_id_configured()
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    unique_id=account_id,
                    data={
                        **{
                            k: v
                            for k, v in reconfigure_entry.data.items()
                            if k not in SESSION_KEYS
                        },
                        **user_input,
                    },
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                DATA_SCHEMA,
                {CONF_USERNAME: reconfigure_entry.data[CONF_USERNAME]},
            ),
            errors=errors,
        )

    async def _start_mfa(
        self, user_input: dict[str, Any], mode: str
    ) -> ConfigFlowResult:
        """Keep credentials in memory while prompting for the code."""
        self._mfa_input = user_input
        self._mfa_mode = mode
        return await self.async_step_mfa()

    async def async_step_mfa(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Complete authenticator-code login."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input[CONF_OTP_CODE].isdigit():
                errors[CONF_OTP_CODE] = "invalid_otp"
            elif (
                len(user_input[CONF_COUNTRY_CODE]) != 2
                or not user_input[CONF_COUNTRY_CODE].isascii()
                or not user_input[CONF_COUNTRY_CODE].isalpha()
            ):
                errors[CONF_COUNTRY_CODE] = "invalid_country"
            else:
                manager = VeSync(
                    self._mfa_input[CONF_USERNAME],
                    self._mfa_input[CONF_PASSWORD],
                    country_code=user_input[CONF_COUNTRY_CODE].upper(),
                    time_zone=str(self.hass.config.time_zone),
                    session=async_get_clientsession(self.hass),
                )
                try:
                    await manager.login_with_otp(user_input[CONF_OTP_CODE])
                except MFAInvalidCodeError:
                    errors[CONF_OTP_CODE] = "invalid_otp"
                except MFARateLimitError:
                    errors["base"] = "rate_limited"
                except MFAAccountLockedError:
                    errors["base"] = "account_locked"
                except MFAError:
                    errors["base"] = "mfa_failed"
                else:
                    return await self._finish_mfa(manager)

        default_country = self.hass.config.country or "US"
        schema = probatio.Schema(
            {
                probatio.Required(probatio.Secret(CONF_OTP_CODE)): cv.string,
                probatio.Required(
                    CONF_COUNTRY_CODE, default=default_country
                ): cv.string,
            }
        )
        return self.async_show_form(step_id="mfa", data_schema=schema, errors=errors)

    async def _finish_mfa(self, manager: VeSync) -> ConfigFlowResult:
        """Save the session and finish the original setup flow."""
        account_id = manager.account_id
        await self.async_set_unique_id(account_id)
        data = {**self._mfa_input, **session_data(manager)}
        self._mfa_input = {}
        if self._mfa_mode == "reauth":
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            entry = self._get_reauth_entry()
            return self.async_update_reload_and_abort(
                entry, unique_id=account_id, data={**entry.data, **data}
            )
        if self._mfa_mode == "reconfigure":
            entry = self._get_reconfigure_entry()
            if entry.unique_id:
                self._abort_if_unique_id_mismatch()
            else:
                self._abort_if_unique_id_configured()
            return self.async_update_reload_and_abort(
                entry, unique_id=account_id, data={**entry.data, **data}
            )
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=data[CONF_USERNAME], data=data)
