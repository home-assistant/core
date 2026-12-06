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

# The sub status codes with which a camera refuses a setting that another one excludes
# Highlight compensation cannot be on together with WDR or defog. Each code says
# which side was being turned on, and its message only fits a write that turns
# that side on, as in pyHik's own handling: for anything else, turning one off
# or another setting, the camera's code is shown.
_CONFLICT_KEYS = {
    # WDR or defog is on: highlight compensation cannot be turned on.
    "WDROrDehazeMutexHLC": (
        "image_setting_conflict_wdr",
        frozenset({"hlc/enabled", "hlc/hlcmode"}),
    ),
    # Highlight compensation is on: WDR or defog cannot be turned on.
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
        # A write reads the whole document, edits it and sends it back, so it must
        # not overlap with another request on the same client.
        self.lock = asyncio.Lock()
        # Set under the lock by the first 401, and kept for the life of this client:
        # a request queued behind it must not send the rejected password again, as
        # repeated attempts can lock the account. A reload makes a new client.
        self.credentials_rejected = False
        # Set under the lock when the client is closed: a request that was queued,
        # such as an action waiting for its turn, must not use it.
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

    async def _async_send[_T](self, job: Callable[..., _T], *args: Any) -> _T:
        """Send a request to the camera. The caller holds the lock.

        A 401 is recorded before the lock is released: what waits for the lock must
        not send the rejected password again.
        """
        try:
            return await self.hass.async_add_executor_job(job, *args)
        except ISAPIAuthError as err:
            if err.status_code == 401:
                self.credentials_rejected = True
                async_mark_login_rejected(self.hass, self.config_entry)
            raise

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
                    self.client.set_image_setting, path, value
                )
        except ISAPIError as err:
            self._async_store_changed_before(err)
            raise await self._async_write_error(err) from err
        if error := self._apply_write_result(path, value, result):
            raise error
        if not self.hass.is_stopping:
            await self.async_request_refresh()

    @callback
    def _async_store_changed_before(self, err: ISAPIError) -> None:
        """Show what a failed write changed first.

        The camera may have switched other settings off to make room, before the
        request that failed: it is in that state, whether the write worked or not.
        """
        if not err.also_changed:
            return
        # Only these are known: not async_set_updated_data, which would count the
        # write as a successful refresh.
        self.data = {**self.data, **self._as_settings_spell(err.also_changed)}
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
                # Only these are known, and no poll follows a refused write: not
                # async_set_updated_data, which would also count the write as a
                # successful refresh, making the entities available again with
                # stale values after a failed poll, and reschedule the polling.
                self.data = {**self.data, **others}
                self.async_update_listeners()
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
        # Not async_set_updated_data either: only what the write changed is known,
        # and after a failed poll the other values are stale. The refresh that
        # follows a write makes the entities available again, once it works.
        self.data = {**self.data, **others, path: value}
        self.async_update_listeners()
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
