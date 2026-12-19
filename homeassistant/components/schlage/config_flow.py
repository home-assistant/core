"""Config flow for Schlage integration."""

from collections.abc import Mapping
from functools import partial
import re
from typing import Any, override

import probatio
import pyschlage
from pyschlage.exceptions import NotAuthorizedError
from schlage_ble.recovery import commission
from schlage_ble.session import Declined

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_ADDRESS, CONF_CODE, CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import UnknownFlow
from homeassistant.util.file import WriteError

from .const import DOMAIN, LOGGER
from .coordinator import CONNECTION_ERRORS, connect, owner_store, sense_lock

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
    }
)
STEP_REAUTH_DATA_SCHEMA = probatio.Schema(
    {probatio.Required(probatio.Secret(CONF_PASSWORD)): str}
)


_CLOUD_DISCOVERY = "schlage_cloud"
_ADDRESS = probatio.Schema({probatio.Required(CONF_ADDRESS): str})
_CODE = probatio.Schema({probatio.Required(probatio.Secret(CONF_CODE)): str})


class SchlageConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Schlage."""

    VERSION = 1

    _address: str
    _reset = False
    _paired = False

    async def async_step_sense(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select a lock by its Bluetooth address."""
        errors = {}
        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip().upper()
            if re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address):
                await self.async_set_unique_id(address)
                self._abort_if_unique_id_configured()
                self._address = address
                return await self.async_step_pair()
            errors[CONF_ADDRESS] = "invalid_address"
        return self.async_show_form(
            step_id="sense", data_schema=_ADDRESS, errors=errors
        )

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pair or resume a saved pairing."""
        async with sense_lock(self.hass, self._address):
            # Creating the entry can yield before HA removes the flow.
            if self._paired:
                raise UnknownFlow
            self.hass.config_entries.flow.async_get(self.flow_id)
            return await self._async_pair(user_input)

    async def _async_pair(self, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        address = self._address
        store = owner_store(self.hass, address)
        previous = await store.async_load()
        record = None if self._reset else previous
        code = None
        if record is None:
            if user_input is None or not re.fullmatch(
                "[0-9]{6}", user_input[CONF_CODE]
            ):
                return self.async_show_form(
                    step_id="pair",
                    data_schema=_CODE,
                    errors={CONF_CODE: "invalid_code"}
                    if user_input is not None
                    else {},
                )
            code = user_input[CONF_CODE]
        elif not isinstance(record, dict) or record.get("stage") not in (
            "paired",
            "ready",
        ):
            return await self.async_step_reset()

        async def restore() -> None:
            if previous is None:
                await store.async_remove()
            else:
                await store.async_save(previous)

        async def save(data: dict[str, Any]) -> None:
            nonlocal previous
            await store.async_save(data)
            if data["stage"] in ("pairing", "claiming"):
                # The lock has not received the request yet.
                try:
                    self.hass.config_entries.flow.async_get(self.flow_id)
                except UnknownFlow:
                    await restore()
                    raise
            else:
                previous = data

        try:
            await commission(partial(connect, self.hass, address), save, record, code)
        except Declined as err:
            if record is not None:
                return await self.async_step_reset()
            if await store.async_load() == {"stage": "pairing"}:
                await restore()
            if err.code == 145:
                return self.async_abort(reason="already_paired")
            return self.async_abort(reason="declined")
        except WriteError:
            return self.async_abort(reason="storage_failed")
        except CONNECTION_ERRORS:
            if record is not None:
                return await self.async_step_reset()
            return self.async_abort(reason="cannot_connect")
        self._paired = True
        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(self._get_reauth_entry())
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_reload_and_abort(self._get_reconfigure_entry())
        return self.async_create_entry(
            title=f"Schlage Sense {address[-5:].replace(':', '')}",
            data={CONF_ADDRESS: address},
        )

    async def async_step_reset(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm that the lock has been factory reset."""
        if user_input is None:
            return self.async_show_form(
                step_id="reset", data_schema=probatio.Schema({})
            )
        self._reset = True
        return await self.async_step_pair()

    @override
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Discover the Schlage Home account independently of Sense locks."""
        if any(
            CONF_ADDRESS not in entry.data for entry in self._async_current_entries()
        ):
            return self.async_abort(reason="already_configured")
        await self.async_set_unique_id(_CLOUD_DISCOVERY)
        self._abort_if_unique_id_configured()
        return await self.async_step_cloud()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a Schlage connection."""
        return self.async_show_menu(step_id="user", menu_options=["cloud", "sense"])

    async def async_step_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in to Schlage Home."""
        if user_input is None:
            return self._show_user_form({})
        username = user_input[CONF_USERNAME].lower()
        password = user_input[CONF_PASSWORD]
        user_id, errors = await self.hass.async_add_executor_job(
            _authenticate, username, password
        )
        if user_id is None:
            return self._show_user_form(errors)

        await self.async_set_unique_id(user_id)
        self._abort_if_unique_id_configured()
        for flow in self._async_in_progress(
            match_context={"unique_id": _CLOUD_DISCOVERY}
        ):
            self.hass.config_entries.flow.async_abort(flow["flow_id"])
        return self.async_create_entry(
            title=username,
            data={
                CONF_USERNAME: username,
                CONF_PASSWORD: password,
            },
        )

    def _show_user_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        """Show the user form."""
        return self.async_show_form(
            step_id="cloud", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Recover a rejected pairing or account login."""
        if CONF_ADDRESS in entry_data:
            self._address = entry_data[CONF_ADDRESS]
            await self.async_set_unique_id(self._address)
            return await self.async_step_reset()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        if user_input is None:
            return self._show_reauth_form({})

        reauth_entry = self._get_reauth_entry()
        username = reauth_entry.data[CONF_USERNAME]
        password = user_input[CONF_PASSWORD]
        user_id, errors = await self.hass.async_add_executor_job(
            _authenticate, username, password
        )
        if user_id is None:
            return self._show_reauth_form(errors)

        await self.async_set_unique_id(user_id)
        self._abort_if_unique_id_mismatch(reason="wrong_account")

        data = {
            CONF_USERNAME: username,
            CONF_PASSWORD: user_input[CONF_PASSWORD],
        }
        return self.async_update_reload_and_abort(reauth_entry, data=data)

    def _show_reauth_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        """Show the reauth form."""
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reconfigure the lock or account."""
        reconfigure_entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if CONF_ADDRESS in reconfigure_entry.data:
            self._address = reconfigure_entry.data[CONF_ADDRESS]
            await self.async_set_unique_id(self._address)
            return await self.async_step_reset()
        username = reconfigure_entry.data[CONF_USERNAME]
        if user_input is not None:
            username = user_input[CONF_USERNAME].lower()
            password = user_input[CONF_PASSWORD]
            user_id, errors = await self.hass.async_add_executor_job(
                _authenticate, username, password
            )
            if user_id is not None:
                await self.async_set_unique_id(user_id)
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    data={CONF_USERNAME: username, CONF_PASSWORD: password},
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, {CONF_USERNAME: username}
            ),
            errors=errors,
        )


def _authenticate(username: str, password: str) -> tuple[str | None, dict[str, str]]:
    """Authenticate with the Schlage API."""
    user_id = None
    errors: dict[str, str] = {}
    try:
        auth = pyschlage.Auth(username, password)
        auth.authenticate()
    except NotAuthorizedError:
        errors["base"] = "invalid_auth"
    except Exception:  # noqa: BLE001
        LOGGER.exception("Unknown error")
        errors["base"] = "unknown"
    else:
        # The user_id property will make a blocking call if it's not already
        # cached. To avoid blocking the event loop, we read it here.
        user_id = auth.user_id
    return user_id, errors
