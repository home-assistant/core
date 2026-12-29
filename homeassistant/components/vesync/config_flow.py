"""Config flow utilities."""

from collections.abc import Mapping
from typing import Any, override

import probatio
from pyvesync import VeSync
from pyvesync.const import TwoFactorAuthMethod
from pyvesync.utils.errors import (
    TwoFactorErrorReason,
    VeSyncError,
    VeSyncTwoFactorError,
    VeSyncTwoFactorRequiredError,
)

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_CODE, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_SESSION, DOMAIN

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

    _pending: tuple[VeSync, dict[str, Any]] | None = None

    async def _async_login(self, user_input: dict[str, Any]) -> ConfigFlowResult | None:
        """Authenticate once and keep the resulting session for setup."""
        manager = VeSync(
            user_input[CONF_USERNAME],
            user_input[CONF_PASSWORD],
            time_zone=str(self.hass.config.time_zone),
            session=async_get_clientsession(self.hass),
        )
        try:
            await manager.login()
        except VeSyncTwoFactorRequiredError as err:
            if TwoFactorAuthMethod.OTP not in err.methods:
                return self.async_abort(reason="unsupported_mfa")
            self._pending = (manager, user_input)
            return await self.async_step_mfa()
        except VeSyncError:
            return None
        return await self._async_finish_login(manager, user_input)

    async def async_step_mfa(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Complete the pending challenge without storing the one-time code."""
        if not self._pending:
            return self.async_abort(reason="challenge_expired")
        errors: dict[str, str] = {}
        if user_input is not None:
            manager, credentials = self._pending
            code = "".join(user_input[CONF_CODE].split())
            if not (code.isascii() and code.isdigit() and len(code) == 6):
                errors[CONF_CODE] = "invalid_code"
            else:
                try:
                    await manager.complete_2fa_login(
                        code, method=TwoFactorAuthMethod.OTP
                    )
                except VeSyncTwoFactorError as err:
                    if err.reason not in (
                        TwoFactorErrorReason.INVALID_CODE,
                        TwoFactorErrorReason.CODE_EXPIRED,
                    ):
                        self._pending = None
                        if err.reason == TwoFactorErrorReason.CHALLENGE_EXPIRED:
                            return self.async_abort(reason="challenge_expired")
                        return self.async_abort(reason="verification_failed")
                    errors[CONF_CODE] = "invalid_code"
                except VeSyncError:
                    self._pending = None
                    return self.async_abort(reason="verification_failed")
                else:
                    self._pending = None
                    return await self._async_finish_login(manager, credentials)
        return self.async_show_form(
            step_id="mfa",
            data_schema=probatio.Schema(
                {probatio.Required(probatio.Secret(CONF_CODE)): str}
            ),
            errors=errors,
        )

    async def _async_finish_login(
        self, manager: VeSync, user_input: dict[str, Any]
    ) -> ConfigFlowResult:
        """Check account identity before replacing any credentials."""
        account_id = manager.account_id
        await self.async_set_unique_id(account_id)
        data = {**user_input, CONF_SESSION: manager.output_credentials_dict()}
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), unique_id=account_id, data_updates=data
            )
        if self.source == SOURCE_RECONFIGURE:
            entry = self._get_reconfigure_entry()
            if entry.unique_id:
                self._abort_if_unique_id_mismatch()
            else:
                self._abort_if_unique_id_configured()
            return self.async_update_reload_and_abort(
                entry, unique_id=account_id, data_updates=data
            )
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=user_input[CONF_USERNAME], data=data)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow start."""
        if user_input and (result := await self._async_login(user_input)):
            return result
        return self.async_show_form(
            step_id="user",
            data_schema=DATA_SCHEMA,
            errors={"base": "invalid_auth"} if user_input else {},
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

        if user_input and (result := await self._async_login(user_input)):
            return result
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=DATA_SCHEMA,
            description_placeholders={"name": "VeSync"},
            errors={"base": "invalid_auth"} if user_input else {},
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
            if result := await self._async_login(user_input):
                return result
            errors["base"] = "invalid_auth"

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                DATA_SCHEMA,
                {CONF_USERNAME: reconfigure_entry.data[CONF_USERNAME]},
            ),
            errors=errors,
        )
