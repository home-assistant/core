"""Coordinator for the image settings of a Hikvision camera."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any, override

from pyhik.image import PRIVILEGE_SUB_STATUSES, ImageSetting, ImageWriteResult
from pyhik.isapi import ISAPIAuthError, ISAPIClient, ISAPIConnectionError, ISAPIError

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, SIGNAL_CREDENTIALS_REJECTED

if TYPE_CHECKING:
    from . import HikvisionConfigEntry, HikvisionData

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=30)

# The codes of a refusal because highlight compensation cannot be on together with
# WDR or defog, and for each message the settings whose turning on it explains
# (see _conflict_key).
_CONFLICT_KEYS = {
    "WDROrDehazeMutexHLC": (
        "image_setting_conflict_wdr",
        frozenset({"hlc/enabled", "hlc/hlcmode"}),
    ),
    "HLCMutexWDROrDehaze": (
        "image_setting_conflict_hlc",
        frozenset({"wdr/mode", "dehaze/dehazemode"}),
    ),
}
# What the camera writes to turn one of them off: the flag, or the mode.
_OFF_VALUES = frozenset({"false", "close", "off"})


def _conflict_key(sub_status: str | None, writes: dict[str, str]) -> str | None:
    """Return the message for a conflict the writes ran into, if one fits.

    Firmware does not agree on which of the two codes it sends: the message is
    chosen from the setting that was turned on, whichever code came with it.
    """
    if sub_status not in _CONFLICT_KEYS:
        return None
    for key, paths in _CONFLICT_KEYS.values():
        if any(
            path.lower() in paths and value.lower() not in _OFF_VALUES
            for path, value in writes.items()
        ):
            return key
    return None


async def async_stop_stream(hass: HomeAssistant, data: HikvisionData) -> None:
    """Stop the event stream of a setup, once.

    Several paths stop it (a rejected password, the unload, Home Assistant
    stopping), and they can overlap: they all wait for the same stop. Only a stop
    that failed is tried again.
    """
    stop = data.stream_stop
    if stop is None or (stop.done() and (stop.cancelled() or stop.exception())):
        stop = data.stream_stop = hass.async_add_executor_job(data.camera.disconnect)
    # Not cancelled with one of the callers: the others wait for it too.
    await asyncio.shield(stop)


def run_marking_rejection[_T](
    data: HikvisionData, job: Callable[..., _T], *args: Any
) -> _T:
    """Run a request in a worker; a 401 is marked before the worker is released."""
    try:
        return job(*args)
    except ISAPIAuthError as err:
        if err.status_code == 401:
            data.rejected_in_a_worker = True
        raise


@callback
def async_mark_login_rejected(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """Record that the device rejected the credentials of the entry's setup.

    Before anything is awaited: what runs meanwhile, such as a snapshot, must not
    send them again. The cameras are told, to stop their video.
    """
    data = entry.runtime_data
    if data.login_rejected:
        return
    data.login_rejected = True
    async_dispatcher_send(hass, SIGNAL_CREDENTIALS_REJECTED.format(entry.entry_id))


def log_credentials_rejected(entry: HikvisionConfigEntry) -> None:
    """Say that nothing is retried: the next request is the user's to make."""
    _LOGGER.warning(
        "%s rejected the username or password: nothing more is sent to it until "
        "it is reauthenticated",
        entry.title,
    )


class HikvisionImageCoordinator(DataUpdateCoordinator[dict[str, str]]):
    """Poll the current image settings and write changes to the camera."""

    config_entry: HikvisionConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: HikvisionConfigEntry,
        client: ISAPIClient,
        settings: list[ImageSetting],
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} image settings",
            update_interval=SCAN_INTERVAL,
        )
        self.client = client
        self.settings = settings
        # The camera may spell a path in its values otherwise than in its
        # capabilities, which the entities and the writes use: the values are
        # stored under that spelling, so that each setting has one value.
        self._spellings: dict[str, str] = {}
        for setting in settings:
            for path in (setting.path, setting.linked_enabled_path):
                if path is not None:
                    self._spellings.setdefault(path.lower(), path)
        # A write sends back the whole document it read: no other request between.
        self.lock = asyncio.Lock()
        # Set under the lock, for the life of this client.
        self.credentials_rejected = False
        self.closed = False

    @override
    async def _async_update_data(self) -> dict[str, str]:
        """Fetch the current values."""
        try:
            async with self.lock:
                # A poll that was queued must not run once the client is closed.
                if self.closed or self.hass.is_stopping:
                    raise UpdateFailed(
                        translation_domain=DOMAIN,
                        translation_key="image_settings_closed",
                    )
                if self.credentials_rejected:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN, translation_key="invalid_auth"
                    )
                return self._as_settings_spell(
                    await self._async_send(self.client.get_image_values)
                )
        except ISAPIError as err:
            if (
                isinstance(err, ISAPIAuthError)
                and err.status_code == 401
                # Nor a reauthentication once Home Assistant is stopping: it would
                # only reach a user, and a camera, it is leaving.
                and not self.hass.is_stopping
            ):
                # The event stream would keep sending the rejected password.
                await self._async_stop_stream()
                log_credentials_rejected(self.config_entry)
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from err
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="image_settings_update_failed",
            ) from err

    def _as_settings_spell(self, values: dict[str, str]) -> dict[str, str]:
        """Return the values with each path spelled as its setting spells it.

        A path no setting has is kept as the camera sends it. If the camera sends a
        path both ways, the setting's own spelling wins.
        """
        spelled: dict[str, str] = {}
        for path, value in values.items():
            key = self._spellings.get(path.lower(), path)
            if path == key or key not in spelled:
                spelled[key] = value
        return spelled

    async def _async_send[_T](
        self,
        job: Callable[..., _T],
        *args: Any,
        when_cancelled: Callable[[_T], object] | None = None,
        when_cancelled_failed: Callable[[ISAPIError], object] | None = None,
    ) -> _T:
        """Send a request to the camera. The caller holds the lock.

        Waited for even if the caller is cancelled, as it runs on in its worker:
        the lock is held until it ends, and a 401 is recorded before it is released.
        What waits for the lock must not overlap it, nor send the rejected password
        again. What it did, or the error, is given to when_cancelled(_failed), as no
        caller is left to.
        """
        request = self.hass.async_add_executor_job(
            run_marking_rejection, self.config_entry.runtime_data, job, *args
        )
        cancelled = False
        while not request.done():
            try:
                # Not shield(): it would log the error of a request whose caller is
                # gone, which this still handles.
                await asyncio.wait((request,))
            except asyncio.CancelledError:
                cancelled = True
        try:
            result = request.result()
        except Exception as err:
            if isinstance(err, ISAPIAuthError) and err.status_code == 401:
                self.credentials_rejected = True
                async_mark_login_rejected(self.hass, self.config_entry)
                if cancelled:
                    # No caller is left to recover: the stream would go on with the
                    # rejected password, and nothing would ask for one.
                    self.config_entry.async_create_background_task(
                        self.hass,
                        self._async_reject_credentials(),
                        f"{DOMAIN} rejected credentials",
                    )
            if not cancelled:
                raise
            if isinstance(err, ISAPIError) and when_cancelled_failed is not None:
                when_cancelled_failed(err)
            raise asyncio.CancelledError from err
        if cancelled:
            if when_cancelled is not None:
                when_cancelled(result)
            raise asyncio.CancelledError
        return result

    async def _async_reject_credentials(self) -> None:
        """Stop everything that would send the rejected password, and ask for one.

        Do not wait for the next poll, it would send the rejected password again,
        and a debounced refresh may not run at all.
        """
        self.credentials_rejected = True
        async_mark_login_rejected(self.hass, self.config_entry)
        if self.hass.is_stopping:
            return
        await self._async_stop_stream()
        await self.async_shutdown()
        self.async_set_update_error(
            ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            )
        )
        log_credentials_rejected(self.config_entry)
        self.config_entry.async_start_reauth(self.hass)

    async def async_close(self) -> None:
        """Stop the polling and close the client, once no request is using it."""
        await self.async_shutdown()
        async with self.lock:
            if not self.closed:
                await self.hass.async_add_executor_job(self.client.close)
                self.closed = True

    async def _async_stop_stream(self) -> None:
        """Stop the event stream, which would keep using the rejected password.

        Repeated attempts with a wrong password can lock the account. An error here
        does not stop the rest of the recovery: without new credentials the entry
        would stay stuck. The stop is tried again by the next one, such as the reload
        that applies them.
        """
        try:
            await async_stop_stream(self.hass, self.config_entry.runtime_data)
        except Exception:
            _LOGGER.exception(
                "Error stopping the event stream after rejected credentials"
            )

    @property
    def _device_name(self) -> str:
        """Return the name of the camera, as the logs give it."""
        return self.config_entry.title

    async def async_set_setting(self, path: str, value: str) -> None:
        """Write one setting and update the stored values."""
        try:
            async with self.lock:
                # Nor start a request once Home Assistant is stopping; one already
                # sent ends.
                if self.closed or self.hass.is_stopping:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="image_settings_closed",
                    )
                if self.credentials_rejected:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="invalid_auth"
                    )
                _LOGGER.debug("%s: setting %s to %s", self._device_name, path, value)
                result = await self._async_send(
                    self.client.set_image_setting,
                    path,
                    value,
                    when_cancelled=lambda result: self._async_apply_unawaited_write(
                        path, value, result
                    ),
                    when_cancelled_failed=self._async_store_changed_before,
                )
        except ISAPIError as err:
            self._async_store_changed_before(err)
            raise await self._async_write_error(err) from err
        if error := self._apply_write_result(path, value, result):
            raise error
        if not self.hass.is_stopping:
            await self.async_request_refresh()

    @callback
    def _async_apply_unawaited_write(
        self, path: str, value: str, result: ImageWriteResult
    ) -> None:
        """Show what a write did whose caller was cancelled, and read the rest again.

        The camera made the change: its entity would show the old value until the
        next poll.
        """
        self._apply_write_result(path, value, result)
        if not self.hass.is_stopping:
            self.config_entry.async_create_background_task(
                self.hass,
                self.async_request_refresh(),
                f"{DOMAIN} refresh after a cancelled write",
            )

    @callback
    def _async_store_changed_before(self, err: ISAPIError) -> None:
        """Show what a failed write changed first.

        The camera may have switched other settings off to make room, before the
        request that failed: it is in that state, whether the write worked or not.
        """
        if err.also_changed:
            self._async_store_known(self._as_settings_spell(err.also_changed))

    @callback
    def _async_store_known(self, values: dict[str, str]) -> None:
        """Store the values a write is known to have set, and show them.

        Not async_set_updated_data: the other values are not read again, and after
        a failed poll they are stale. It would count as a successful refresh, make
        the entities available again, and reschedule the polling. The refresh that
        follows a write does that, once it works.
        """
        self.data = {**self.data, **values}
        self.async_update_listeners()

    def _apply_write_result(
        self, path: str, value: str, result: ImageWriteResult
    ) -> HomeAssistantError | None:
        """Store what a write changed, and return the error to raise if refused."""
        _LOGGER.debug(
            "%s: %s %s to %s (status %s, %s)%s",
            self._device_name,
            "set" if result.success else "not set",
            path,
            value,
            result.status_code,
            result.sub_status,
            f", also changed {result.also_changed}" if result.also_changed else "",
        )
        # The camera may have had to switch other settings off first, even when it
        # then refused the change itself: show them as they are on the camera.
        others = self._as_settings_spell(result.also_changed)
        if not result.success:
            if others:
                self._async_store_known(others)
            # The English description from the library is not part of the message,
            # only the code of the device is.
            placeholders = {"code": result.sub_status}
            if not others and (
                conflict := _conflict_key(result.sub_status, {path: value})
            ):
                # If the camera switched the blocker off first, and still refused,
                # the blocker is no longer the reason.
                key = conflict
            elif (
                result.status_code == 403
                and result.sub_status in PRIVILEGE_SUB_STATUSES
            ):
                key = "image_setting_not_allowed"
            else:
                key = "image_setting_refused"
            return HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=key,
                translation_placeholders=placeholders,
            )
        self._async_store_known({**others, path: value})
        return None

    async def _async_write_error(self, err: ISAPIError) -> HomeAssistantError:
        """Return the translated error for a write the device did not take."""
        if isinstance(err, ISAPIAuthError) and err.status_code == 401:
            await self._async_reject_credentials()
            key = "invalid_auth"
        elif isinstance(err, ISAPIAuthError):
            key = "image_setting_not_allowed"
        elif isinstance(err, ISAPIConnectionError):
            key = "cannot_connect"
        else:
            key = "image_setting_error"
        return HomeAssistantError(translation_domain=DOMAIN, translation_key=key)
