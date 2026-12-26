"""Config flow for Hikvision integration."""

from collections.abc import Mapping
import logging
from typing import Any, override
import uuid

import probatio
from pyhik.hikvision import HikCamera
import requests

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow, UnknownFlow
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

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
    CONF_RANDOM_ID,
    CONF_RECORDER,
    CONF_RECORDER_ID,
    CONF_STABLE_ID,
    CONNECTION_KEYS,
    DEFAULT_PORT,
    DOMAIN,
)
from .coordinator import async_end_reauth_wait
from .identity import (
    async_record_random_id,
    confirmed_id,
    current_own_ids,
    held_or_registered_ids,
    is_made_up_id,
    is_random_id_made_up,
    origin_unknown,
    recorded_ids_of,
    unconfirmed_id_issue_id,
)

_LOGGER = logging.getLogger(__name__)

PORT = probatio.All(int, probatio.Range(min=1, max=65535))
PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)

# The password is not shown again: left empty, the stored one is kept.
RECONFIGURE_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT): PORT,
        probatio.Required(CONF_SSL): bool,
        probatio.Required(CONF_VERIFY_SSL): bool,
        probatio.Required(CONF_USERNAME): str,
        probatio.Optional(probatio.Secret(CONF_PASSWORD)): PASSWORD,
    }
)


def _connection(entry: HikvisionConfigEntry) -> dict[str, Any]:
    """Return the settings of an entry that a check of the device relies on."""
    return {key: entry.data.get(key) for key in CONNECTION_KEYS}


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


def _ids_of(entry: HikvisionConfigEntry) -> tuple[str, ...]:
    """Return the IDs that show a device is an entry's: its own, and those recorded."""
    return (str(entry.unique_id), *recorded_ids_of(entry))


def _taken_ids(hass: HomeAssistant, entry: HikvisionConfigEntry) -> set[str | None]:
    """Return the IDs that make a device the entry's, for another entry to refuse.

    Also those its setup holds or its devices were registered with: a legacy entry
    without an ID records none of the ID it loads with, and the setup of another
    entry with that device would stop.
    """
    return {
        *_ids_of(entry),
        *current_own_ids(hass, entry),
        *held_or_registered_ids(hass, entry),
    }


def _is_stable_id(entry: HikvisionConfigEntry, device_id: str | uuid.UUID) -> bool:
    """Return whether a device answers with a stable ID recorded for the entry.

    The one learned for its ID, or the one its recorder was recorded with.
    """
    return not is_random_id_made_up(device_id) and str(device_id) in {
        entry.data.get(CONF_STABLE_ID),
        entry.data.get(CONF_RECORDER_ID),
    } - {None}


class _CheckError(Exception):
    """The device could not be used, with the error to show."""

    def __init__(self, error: str) -> None:
        """Initialize the error."""
        super().__init__(error)
        self.error = error


async def _async_check_device(
    hass: HomeAssistant,
    host: str,
    port: int,
    username: str,
    password: str,
    ssl: bool,
    verify_ssl: bool,
) -> str | uuid.UUID:
    """Connect to a device, and return its ID once it has shown it.

    pyHik gives a UUID object for a device whose own ID it made up.
    """
    try:
        camera = await _async_connect(
            hass, host, port, username, password, ssl, verify_ssl
        )
    except requests.exceptions.RequestException as err:
        raise _CheckError("cannot_connect") from err
    except Exception as err:
        _LOGGER.exception("Unexpected exception")
        raise _CheckError("unknown") from err
    if (device_id := camera.get_id) is None:
        raise _CheckError("invalid_auth" if camera.auth_failed else "cannot_connect")
    return device_id


def _with_stable_id(
    entry: HikvisionConfigEntry, data_updates: dict[str, Any], device_id: object
) -> dict[str, Any]:
    """Add the stable ID the device gave to the data of an entry with a made-up ID.

    As its setup records it, if none is yet: saved with the settings, the device is
    known as the entry's before the reload sets it up, and the user step refuses
    it meanwhile.
    """
    data = {**entry.data, **data_updates}
    if (
        CONF_STABLE_ID in data
        or data.get(CONF_RANDOM_ID) is not True
        or is_random_id_made_up(device_id)
    ):
        return data_updates
    return {**data_updates, CONF_STABLE_ID: str(device_id)}


class HikvisionConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Hikvision."""

    VERSION = 1
    MINOR_VERSION = 1

    # What the reauthentication or the reconfiguration checked, the new data, and
    # the ID the device gave, while it asks about the device.
    _confirmed: tuple[dict[str, Any], dict[str, Any], str | uuid.UUID]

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
                    # A unique ID must be a string.
                    await self.async_set_unique_id(str(device_id))
                    self._abort_if_unique_id_configured()
                    # Entries keeping a made-up ID know the device by these too.
                    if any(
                        str(device_id) in _taken_ids(self.hass, entry)
                        for entry in self._async_current_entries(include_ignore=False)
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
                    probatio.Required(CONF_PORT, default=DEFAULT_PORT): PORT,
                    probatio.Required(CONF_USERNAME): str,
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): PASSWORD,
                    probatio.Required(CONF_SSL, default=False): bool,
                    probatio.Required(CONF_VERIFY_SSL, default=True): bool,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle the device rejecting the stored credentials.

        A wait to ask for them ends: Home Assistant can start this flow itself, as
        after a setup that failed with them, and a prompt dismissed would come back.
        """
        async_end_reauth_wait(self.hass, self._get_reauth_entry())
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for new credentials."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None:
            checked = _connection(reauth_entry)
            try:
                device_id = await _async_check_device(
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
            except _CheckError as err:
                errors["base"] = err.error
            else:
                # Not even what the device showed is recorded if the flow was
                # overtaken meanwhile: it may be another than the newer settings
                # reach.
                self._abort_if_overtaken(reauth_entry, checked)
                # As the setup does, which a rejection may have stopped first.
                # Not the stable ID: recorded once the device is checked, by the
                # setup that applies what is saved.
                async_record_random_id(
                    self.hass, reauth_entry, device_id, learn_derived=False
                )
                await self._async_check_same_device(
                    reauth_entry, device_id, "wrong_device"
                )
                if origin_unknown(reauth_entry) and isinstance(device_id, uuid.UUID):
                    # Made up for it, or another device's at its address.
                    self._confirmed = (checked, user_input, device_id)
                    return await self.async_step_reauth_confirm_device()
                return await self._async_update_and_reload(
                    reauth_entry,
                    checked,
                    user_input,
                    "reauth_restart_required",
                    device=(device_id, "wrong_device"),
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_USERNAME, default=reauth_entry.data[CONF_USERNAME]
                    ): str,
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): PASSWORD,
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
        reauth_entry = self.hass.config_entries.async_get_entry(self._reauth_entry_id)
        if reauth_entry is None:
            # Removed while the device was checked, or while this was asked.
            return self.async_abort(reason="entry_removed")
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm_device",
                description_placeholders={"name": reauth_entry.title},
            )
        checked, credentials, device_id = self._confirmed
        return await self._async_update_and_reload(
            reauth_entry,
            checked,
            {
                **credentials,
                CONF_RANDOM_ID: True,
                CONF_CONFIRMED_ID: confirmed_id(device_id),
            },
            "reauth_restart_required",
            confirmed_device=True,
            # Another entry can have taken the device while this was asked.
            device=(device_id, "wrong_device"),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a change of where and how the device is reached."""
        errors: dict[str, str] = {}
        reconfigure_entry = self.hass.config_entries.async_get_entry(
            self._reconfigure_entry_id
        )
        if reconfigure_entry is None:
            # Removed while the form was open: removing an entry only ends its
            # reauthentication flows.
            return self.async_abort(reason="entry_removed")

        if (
            user_input is not None
            and not user_input.get(CONF_PASSWORD)
            and (user_input[CONF_USERNAME] != reconfigure_entry.data[CONF_USERNAME])
        ):
            # The stored password is another user's.
            errors[CONF_PASSWORD] = "password_required"
        elif user_input is not None:
            checked = _connection(reconfigure_entry)
            # An empty password keeps the stored one.
            password = (
                user_input.get(CONF_PASSWORD) or reconfigure_entry.data[CONF_PASSWORD]
            )
            try:
                device_id = await _async_check_device(
                    self.hass,
                    user_input[CONF_HOST],
                    user_input[CONF_PORT],
                    user_input[CONF_USERNAME],
                    password,
                    user_input[CONF_SSL],
                    user_input[CONF_VERIFY_SSL],
                )
            except _CheckError as err:
                errors["base"] = err.error
            else:
                self._abort_if_overtaken(reconfigure_entry, checked)
                # As the setup does: an older entry may not have recorded it yet.
                # Not the stable ID: recorded once the device is checked, by the
                # setup that applies what is saved.
                async_record_random_id(
                    self.hass, reconfigure_entry, device_id, learn_derived=False
                )
                await self._async_check_same_device(
                    reconfigure_entry, device_id, "different_device"
                )
                data = {**user_input, CONF_PASSWORD: password}
                if origin_unknown(reconfigure_entry) and isinstance(
                    device_id, uuid.UUID
                ):
                    # Made up for it, or another device's at the address: the
                    # setup would ask, with the entry unavailable meanwhile.
                    self._confirmed = (checked, data, device_id)
                    return await self.async_step_reconfigure_confirm_device()
                return await self._async_update_and_reload(
                    reconfigure_entry,
                    checked,
                    data,
                    "reconfigure_restart_required",
                    device=(device_id, "different_device"),
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_SCHEMA,
                # Entries created before the option existed verified the
                # certificate whenever they used SSL: shown on, which is how they
                # connect with SSL, changes nothing without it, and keeps the
                # certificate verified if SSL is turned on here.
                user_input
                or {
                    CONF_VERIFY_SSL: True,
                    **{
                        key: value
                        for key, value in reconfigure_entry.data.items()
                        if key != CONF_PASSWORD
                    },
                },
            ),
            description_placeholders={"name": reconfigure_entry.title},
            errors=errors,
        )

    async def async_step_reconfigure_confirm_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask whether the device that answers is the entry's, and save if it is.

        As the reauthentication asks: the entry's ID looks made up, but nothing
        shows it was, and the device answers with a made-up ID.
        """
        entry = self.hass.config_entries.async_get_entry(self._reconfigure_entry_id)
        if entry is None:
            # Removed while the device was checked, or while this was asked.
            return self.async_abort(reason="entry_removed")
        if user_input is None:
            return self.async_show_form(
                step_id="reconfigure_confirm_device",
                description_placeholders={"name": entry.title},
            )
        checked, data, device_id = self._confirmed
        return await self._async_update_and_reload(
            entry,
            checked,
            {
                **data,
                CONF_RANDOM_ID: True,
                CONF_CONFIRMED_ID: confirmed_id(device_id),
            },
            "reconfigure_restart_required",
            confirmed_device=True,
            device=(device_id, "different_device"),
        )

    @callback
    def _abort_if_overtaken(
        self, entry: HikvisionConfigEntry, checked: dict[str, Any]
    ) -> None:
        """Abort if the flow was overtaken while it checked the device.

        The entry was removed: nothing to save to. Or the flow ended, as a setup
        that worked ends it, or another flow saved newer settings.
        """
        if self.hass.config_entries.async_get_entry(entry.entry_id) is not entry:
            raise AbortFlow("entry_removed")
        try:
            self.hass.config_entries.flow.async_get(self.flow_id)
        except UnknownFlow:
            ended = True
        else:
            ended = False
        if ended or _connection(entry) != checked:
            raise AbortFlow(
                "settings_changed", description_placeholders={"name": entry.title}
            )

    async def _async_check_same_device(
        self, entry: HikvisionConfigEntry, device_id: str | uuid.UUID, reason: str
    ) -> None:
        """Abort if the device is not the one the entry was set up for.

        An entry whose ID pyHik made up at random (see is_made_up_id) keeps it, and
        is checked against the stable ID a setup recorded for it, if any: the one
        pyHik 0.5.1 derives, or the device's own. A device that answers with a random
        one is not that device: pyHik derives one from any serial number or MAC
        address. An entry with no stable ID yet is not checked: its setup takes the
        device. The stable ID pyHik 0.5.1 derives is otherwise checked like any
        other. Not an entry without an ID, from before entries stored one.

        A device another entry has is refused first, as the user step refuses it:
        also by an ID the device gave as its own that the other entry still has.
        """
        if any(
            str(device_id) in _taken_ids(self.hass, other)
            for other in self._async_current_entries(include_ignore=False)
            if other.entry_id != entry.entry_id
        ):
            raise AbortFlow("already_configured")
        if entry.unique_id is None:
            return
        # Nothing shows an ID that looks made up was, or only the user: a device's
        # own is checked.
        if is_made_up_id(entry) and (
            # Recorded once a setup loaded with it, also a device's own: checked.
            CONF_STABLE_ID in entry.data
            or not (
                (origin_unknown(entry) or entry.data.get(CONF_CONFIRMED_ID))
                and not isinstance(device_id, uuid.UUID)
            )
        ):
            # The stable one, or until then the derived one the user confirmed.
            stable_id = next(iter(recorded_ids_of(entry)), None)
            if stable_id is not None and str(device_id) != stable_id:
                raise AbortFlow(reason)
            return
        await self.async_set_unique_id(str(device_id))
        # As text: an entry from before the user flow stored its ID may have kept
        # pyHik's UUID object.
        if str(entry.unique_id) != self.unique_id and (
            # Nor one a setup loaded with, as a camera that replaced the entry's
            # at its address gave: the user keeps it set up.
            self.unique_id not in current_own_ids(self.hass, entry)
        ):
            raise AbortFlow(reason)

    async def _async_update_and_reload(
        self,
        entry: HikvisionConfigEntry,
        checked: dict[str, Any],
        data_updates: dict[str, Any],
        restart_reason: str,
        *,
        confirmed_device: bool = False,
        device: tuple[str | uuid.UUID, str] | None = None,
    ) -> ConfigFlowResult:
        """Save the new data, and reload the entry with it.

        The device, with the reason to abort if it is not the entry's, is checked
        again: a setup can have recorded meanwhile the stable ID it is checked
        against. A device the user confirmed is checked again if a setup found out
        meanwhile where the entry's ID comes from: the confirmation would overwrite
        that.

        Not if another form saved other settings while the device was checked, or
        this one was ended meanwhile, as the reload after a reconfiguration ends the
        reauthentication: what was checked, with the address and the password the
        entry had then, would replace what was saved since.

        Home Assistant does not reload an entry whose unload failed: only a restart
        sets it up again, with the new data, so the flow says so instead. A repair
        issue asks for the restart too, as the message can be dismissed, and
        nothing connects with the old data meanwhile.
        """
        # Under the entry's setup lock: an unload under way ends first, and if it
        # fails, only a restart applies the new data.
        async with entry.setup_lock:
            self._abort_if_overtaken(entry, checked)
            verified = False
            if device is not None:
                await self._async_check_same_device(entry, *device)
                verified = _is_stable_id(entry, device[0])
                data_updates = _with_stable_id(entry, data_updates, device[0])
            settled = confirmed_device and not origin_unknown(entry)
            if not settled:
                return await self._async_save_locked(
                    entry, data_updates, restart_reason, verified=verified
                )
        # Checked again, as the device ID it now is: once the lock is released.
        unconfirmed = {
            key: value
            for key, value in data_updates.items()
            if key not in (CONF_RANDOM_ID, CONF_CONFIRMED_ID)
        }
        if self.source == SOURCE_RECONFIGURE:
            return await self.async_step_reconfigure(unconfirmed)
        return await self.async_step_reauth_confirm(unconfirmed)

    async def _async_save_locked(
        self,
        entry: HikvisionConfigEntry,
        data_updates: dict[str, Any],
        restart_reason: str,
        *,
        verified: bool = False,
    ) -> ConfigFlowResult:
        """Save the new data; the caller holds the entry's setup lock.

        Verified: the device answered with the stable ID recorded for the entry.
        """
        if CONF_CONFIRMED_ID in data_updates:
            # A repair still open for another device would confirm that one.
            ir.async_delete_issue(
                self.hass, DOMAIN, unconfirmed_id_issue_id(entry.entry_id)
            )
        data = {**entry.data, **data_updates}
        if (data.get(CONF_RANDOM_ID) or entry.unique_id is None) and not verified:
            # Nothing shows the device that answers is the one set up before:
            # whether it is a recorder is found out again.
            data.pop(CONF_RECORDER, None)
            data.pop(CONF_RECORDER_ID, None)
            data.pop(CONF_CAMERA_ENDPOINTS, None)
        self.hass.config_entries.async_update_entry(entry, data=data)
        # The device took these, also if they are the refused ones: none is asked
        # for once a form is closed, nor by a refusal still being dealt with.
        async_end_reauth_wait(self.hass, entry)
        if (checked := getattr(entry, "runtime_data", None)) is not None:
            checked.refusals_checked = checked.refusals
        if async_needs_a_restart(self.hass, entry):
            # Only a restart sets up an entry whose unload failed, also with the same
            # settings: a repair issue asks for it, and nothing connects meanwhile.
            if not await async_retire_replaced_connection(self.hass, entry):
                async_ask_for_a_restart(self.hass, entry)
            # A reload ends the entry's other prompts for new credentials, and
            # their repair issue. Not reloaded, they are ended here: the settings
            # saved were checked with the device.
            for flow in entry.async_get_active_flows(self.hass, {SOURCE_REAUTH}):
                if flow["flow_id"] != self.flow_id:
                    self.hass.config_entries.flow.async_abort(flow["flow_id"])
            return self.async_abort(reason=restart_reason)
        if entry.state is ConfigEntryState.LOADED:
            # Nothing sends the old ones while the reload waits: the device may
            # reject them now, also when the user started this flow.
            async_mark_replaced_connection(self.hass, entry)
        # The reload is only scheduled: it waits for the lock.
        return self.async_update_reload_and_abort(entry, data_updates=data_updates)
