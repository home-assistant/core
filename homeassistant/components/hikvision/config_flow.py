"""Config flow for Hikvision integration."""

from collections.abc import Mapping
import logging
from typing import Any, override
import uuid

import probatio
from pyhik.hikvision import HikCamera
import requests

from homeassistant.config_entries import ConfigEntryState, ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import UnknownFlow
from homeassistant.helpers import issue_registry as ir

from . import (
    HikvisionConfigEntry,
    async_ask_for_a_restart,
    async_mark_replaced_connection,
    async_needs_a_restart,
    async_retire_replaced_connection,
)
from .const import (
    CONF_CAMERA_ENDPOINTS,
    CONF_CONFIRMED_ID,
    CONF_DERIVED_ID,
    CONF_RANDOM_ID,
    CONF_RECORDER,
    CONF_RECORDER_ID,
    CONNECTION_KEYS,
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


def _connection_settings(entry: HikvisionConfigEntry) -> tuple[object, ...]:
    """Return the settings of the entry that a setup connects with."""
    return tuple(entry.data.get(key) for key in CONNECTION_KEYS)


def _recorded_id(entry: HikvisionConfigEntry) -> tuple[object, object, object]:
    """Return what the entry recorded of where its ID comes from.

    With the derived ID a setup learned: one learned while the flow waited can
    make the device that answered need a confirmation.
    """
    return (
        entry.data.get(CONF_RANDOM_ID),
        entry.data.get(CONF_CONFIRMED_ID),
        entry.data.get(CONF_DERIVED_ID),
    )


class HikvisionConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Hikvision."""

    VERSION = 1
    MINOR_VERSION = 1

    # The new credentials, while the reauthentication asks about the device.
    _confirmed_input: dict[str, Any]
    _confirmed_replaced: tuple[object, ...]
    # What records the confirmation of the device that answered (see confirmed_id).
    _confirmed_id: str | bool = True
    # The ID the device gave when the user was asked to confirm it.
    _confirmed_device_id: object = None
    # What the entry recorded of its ID when the device was to be confirmed.
    _asked_with: tuple[object, object, object] | None = None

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
            result = await self._async_check_reauth(
                reauth_entry, user_input, _connection_settings(reauth_entry)
            )
            if isinstance(result, str):
                errors["base"] = result
            else:
                return result

        return self._reauth_form(reauth_entry, errors)

    @callback
    def _reauth_form(
        self, reauth_entry: HikvisionConfigEntry, errors: dict[str, str]
    ) -> ConfigFlowResult:
        """Return the form that asks for new credentials."""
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

    async def _async_check_reauth(
        self,
        reauth_entry: HikvisionConfigEntry,
        user_input: dict[str, Any],
        replaced: tuple[object, ...],
    ) -> ConfigFlowResult | str:
        """Check the credentials with the device, then save them; or an error.

        ``replaced``: the settings they replace, as this submission found them. Its
        own: settings saved meanwhile, also by another submission, are newer.
        """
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
            return "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return "unknown"
        if (device_id := camera.get_id) is None:
            return "invalid_auth" if camera.auth_failed else "cannot_connect"
        if reason := self._overtaken(reauth_entry, replaced):
            # Not even what the device showed is recorded: it may be another than
            # the newer settings reach.
            return self.async_abort(reason=reason)
        # As the setup does, which a rejection may have stopped first.
        async_record_random_id(self.hass, reauth_entry, device_id, learn_derived=False)
        if needs_device_confirmation(reauth_entry, device_id):
            # Made up for it, or another device's at its address.
            self._asked_with = _recorded_id(reauth_entry)
            self._confirmed_input = user_input
            self._confirmed_replaced = replaced
            self._confirmed_id = confirmed_id(device_id)
            self._confirmed_device_id = device_id
            return await self.async_step_reauth_confirm_device()
        # Only an ID the device gave can be checked against it: not one recorded as
        # made up, unless the device gives its own and only the user confirmed that.
        if reauth_entry.unique_id is not None and (
            not reauth_entry.data.get(CONF_RANDOM_ID)
            or (
                reauth_entry.data.get(CONF_CONFIRMED_ID)
                and not isinstance(device_id, uuid.UUID)
            )
        ):
            await self.async_set_unique_id(str(device_id))
            # As text: an entry from before the user flow stored its ID may have
            # kept pyHik's UUID object.
            if str(reauth_entry.unique_id) != self.unique_id and (
                # Nor one a setup loaded with, as a camera that replaced the
                # entry's at its address gave: the user keeps it set up.
                self.unique_id not in current_own_ids(self.hass, reauth_entry)
            ):
                return self.async_abort(reason="wrong_device")
        return await self._async_save_reauth(
            reauth_entry,
            user_input,
            replaced,
            asked_with=_recorded_id(reauth_entry),
            checked_input=user_input,
            device_id=device_id,
        )

    async def async_step_reauth_confirm_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask whether the device that answers is the entry's, and save if it is.

        The entry's ID looks made up, but nothing shows it was: the device answers
        with a made-up ID, which another device at its address could give too.
        """
        reauth_entry = self.hass.config_entries.async_get_entry(self._reauth_entry_id)
        if reauth_entry is None:
            # Removed while the device was checked, or while this was asked.
            return self.async_abort(reason="entry_removed")
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm_device",
                description_placeholders={"name": reauth_entry.title},
            )
        return await self._async_save_reauth(
            reauth_entry,
            {
                **self._confirmed_input,
                CONF_RANDOM_ID: True,
                CONF_CONFIRMED_ID: self._confirmed_id,
            },
            self._confirmed_replaced,
            asked_with=self._asked_with,
            checked_input=self._confirmed_input,
            device_id=self._confirmed_device_id,
        )

    @callback
    def _overtaken(
        self, entry: HikvisionConfigEntry, replaced: tuple[object, ...]
    ) -> str | None:
        """Return why the flow ends if overtaken while it checked the device.

        The entry was removed: nothing to save the credentials to. Or the flow
        ended, as a setup that worked ends it, or another flow saved newer
        settings.
        """
        if self.hass.config_entries.async_get_entry(entry.entry_id) is not entry:
            return "entry_removed"
        try:
            self.hass.config_entries.flow.async_get(self.flow_id)
        except UnknownFlow:
            return "credentials_changed"
        if _connection_settings(entry) != replaced:
            return "credentials_changed"
        return None

    async def _async_save_reauth(
        self,
        entry: HikvisionConfigEntry,
        data_updates: dict[str, Any],
        replaced: tuple[object, ...],
        *,
        asked_with: tuple[object, object, object] | None = None,
        checked_input: dict[str, Any],
        device_id: object,
    ) -> ConfigFlowResult:
        """Save the new credentials, and set the entry up again with them.

        Under the entry's setup lock: an unload under way ends first, and if it
        fails, only a restart applies them. A device the user confirmed is checked
        again if a setup recorded something else of the entry's ID meanwhile: the
        confirmation would overwrite that, and the check made before it waited may
        no longer pass.
        """
        async with entry.setup_lock:
            if reason := self._overtaken(entry, replaced):
                return self.async_abort(reason=reason)
            settled = asked_with is not None and _recorded_id(entry) != asked_with
            if not settled:
                return await self._async_save_reauth_locked(
                    entry, data_updates, device_id
                )
        # Checked again, against the same settings it replaces.
        result = await self._async_check_reauth(entry, checked_input, replaced)
        if isinstance(result, str):
            return self._reauth_form(entry, {"base": result})
        return result

    async def _async_save_reauth_locked(
        self,
        entry: HikvisionConfigEntry,
        data_updates: dict[str, Any],
        device_id: object,
    ) -> ConfigFlowResult:
        """Save the new credentials; the caller holds the entry's setup lock.

        ``device_id``: the ID the device gave when it was checked.
        """
        data = {**entry.data, **data_updates}
        if CONF_CONFIRMED_ID in data_updates:
            # Confirmed by the user now: what a setup learned is replaced.
            data.pop(CONF_DERIVED_ID, None)
            # A repair still open for another device would confirm that one.
            ir.async_delete_issue(
                self.hass, DOMAIN, unconfirmed_id_issue_id(entry.entry_id)
            )
        if (data.get(CONF_RANDOM_ID) or entry.unique_id is None) and not (
            # Unless it gave the stable ID the recorder was recorded with.
            not is_random_id_made_up(device_id)
            and data.get(CONF_RECORDER_ID) == str(device_id)
        ):
            # Nothing shows the device that answers is the one set up before:
            # whether it is a recorder is found out again.
            data.pop(CONF_RECORDER, None)
            data.pop(CONF_RECORDER_ID, None)
            data.pop(CONF_CAMERA_ENDPOINTS, None)
        self.hass.config_entries.async_update_entry(entry, data=data)
        if async_needs_a_restart(self.hass, entry):
            # Only a restart sets up an entry whose unload failed: a repair issue
            # asks for it, and nothing connects with the old credentials meanwhile.
            if not await async_retire_replaced_connection(self.hass, entry):
                async_ask_for_a_restart(self.hass, entry)
            return self.async_abort(reason="reauth_restart_required")
        if entry.state is ConfigEntryState.LOADED:
            # Nothing sends the old ones while the reload waits: the device may
            # reject them now, also when the user started this flow.
            async_mark_replaced_connection(self.hass, entry)
        # The reload is only scheduled: it waits for the lock.
        return self.async_update_reload_and_abort(entry, data_updates=data_updates)
